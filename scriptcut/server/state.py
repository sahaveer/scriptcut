"""Project state: one active project, edits with revisions, undo / redo, atomic saves.

Layout (all inside config folders, never paths from the browser):
  projects/<id>.scriptcut   the project (scriptcut/project_format.py, written atomically with a .bak)
  projects/<id>.drift + <id>.json   the previous format; migrated on list and open, never changed
  media/<media_id>/<sanitised file name>

Every read and write of project files happens under `Studio.lock`.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from scriptcut import project_format
from scriptcut.config import Paths
from scriptcut.engine import framing

ID_RE = re.compile(r"^[a-f0-9]{32}$")
UNDO_LIMIT = 100

# Fields an edit may change. Undo / redo restore only these. An added clip is an edit: the joined preview
# (video_path), the length and the clip list go back together. Attaching a video is not (replace_media).
MODEL_EDIT_FIELDS = (
    "words", "silences", "timeline_order", "cut_edges", "caption_style", "caption_cues",
    "caption_emphasis_groups", "tail_padding_sec", "lead_in_sec", "sentence_gap_sec",
    "intra_sentence_clamp_sec", "active_pacing_profile",
    "caption_transcript_words", "caption_seam_word_ids", "caption_word_entries", "caption_style_fields",
    "width", "height", "raw_duration", "video_path",
)
META_EDIT_FIELDS = ("suggestions", "captions_enabled", "pacing", "frame_shape", "frame_position", "clips", "duration")
PACING_LEVELS = ("tight", "natural", "relaxed")
FRAME_SHAPES = {"9:16": (9, 16), "16:9": (16, 9), "1:1": (1, 1)}
CAPTION_PRESETS = ("bold_pop", "clean", "neon", "bilingual")

log = logging.getLogger("scriptcut.state")


class Conflict(Exception):
    """The edit was made against an old revision (another tab, or a stale page)."""


class NotFound(Exception):
    pass


class NothingToDo(Exception):
    pass


def valid_id(value: str) -> bool:
    return bool(ID_RE.match(value or ""))


class Studio:
    def __init__(self, paths: Paths):
        self.paths = paths
        self.lock = threading.RLock()
        self.active = None            # DriftProjectModel
        self.active_id: Optional[str] = None
        self.meta: Dict[str, Any] = {}
        self.revision: str = ""
        self._undo: List[Dict[str, Any]] = []
        self._redo: List[Dict[str, Any]] = []
        self.sections: Dict[str, Any] = {}       # `extensions` of the open project, as loaded
        self.layout: Optional[Dict[str, Any]] = None
        self._section_handlers: Dict[str, tuple] = {}
        self._handler_failed: set = set()
        self._skipped: set = set()               # files already logged as unreadable
        self._unknown: Dict[str, Any] = {}       # keys of the open file this version does not write itself
        self.assets: List[Dict[str, Any]] = []   # `media.assets` of the open project
        self._failed_migrations: Dict[str, tuple] = {}  # pid -> (drift mtime_ns, json mtime_ns) that failed

    # ---------- ids and files ----------
    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex

    def project_path(self, pid: str) -> Path:
        return self.paths.projects / f"{pid}{project_format.SUFFIX}"

    def drift_path(self, pid: str) -> Path:
        """Previous format, read only for migration."""
        return self.paths.projects / f"{pid}.drift"

    def meta_path(self, pid: str) -> Path:
        """Previous format, read only for migration."""
        return self.paths.projects / f"{pid}.json"

    def asset_file(self, media_id: str) -> Optional[Path]:
        """The file of an asset of the open project; None for any other id."""
        with self.lock:
            if self.active is None or not any(isinstance(a, dict) and a.get("media_id") == media_id
                                              for a in self.assets):
                return None
            return self.media_file(media_id)

    def media_file(self, media_id: str) -> Optional[Path]:
        if not valid_id(media_id):
            return None
        folder = self.paths.media / media_id
        if not folder.is_dir():
            return None
        files = [p for p in folder.iterdir() if p.is_file() and not p.name.endswith((".part", ".tmp"))]
        return files[0] if files else None

    def _skip_once(self, key: str, message: str, *args) -> None:
        if key not in self._skipped:
            self._skipped.add(key)
            log.warning(message, *args)

    def _read_doc(self, pid: str) -> Optional[Dict[str, Any]]:
        with self.lock:
            path = self.project_path(pid)
            if not valid_id(pid) or not path.is_file():
                return None
            try:
                return project_format.read_document(path)
            except (OSError, ValueError) as exc:
                self._skip_once(f"read:{pid}", "project %s left out: %s", pid, exc)
                return None

    def _read_legacy_meta(self, pid: str) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(self.meta_path(pid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _read_meta(self, pid: str) -> Optional[Dict[str, Any]]:
        """Flat metadata of any project (the previous format's .json when not migrated yet)."""
        with self.lock:
            doc = self._read_doc(pid)
            if doc is not None:
                return project_format.flat_meta(doc)
            if self.project_path(pid).exists():
                return None
            return self._read_legacy_meta(pid)

    def _migrate(self, pid: str) -> bool:
        """Convert a previous-format pair once. True when the project file exists afterwards."""
        with self.lock:
            if self.project_path(pid).exists():
                return True
            drift, meta_file = self.drift_path(pid), self.meta_path(pid)
            if not (valid_id(pid) and drift.is_file() and meta_file.is_file()):
                return False
            try:
                stamp = (drift.stat().st_mtime_ns, meta_file.stat().st_mtime_ns)
            except OSError:
                return False
            if self._failed_migrations.get(pid) == stamp:
                return False  # failed before and neither file changed since
            meta = self._read_legacy_meta(pid) or {}
            media = self.media_file(str(meta.get("media_id") or ""))
            try:
                project_format.migrate_drift_pair(drift, meta_file, self.project_path(pid), media_path=media)
            except project_format.MigrationError as exc:
                self._failed_migrations[pid] = stamp
                log.warning("project %s not migrated: %s", pid, exc)
                return False
            self._failed_migrations.pop(pid, None)
            log.info("project %s migrated to the ScriptCut project format", pid)
            return True

    # ---------- listing ----------
    def list_projects(self) -> List[Dict[str, Any]]:
        out = []
        with self.lock:
            for drift in self.paths.projects.glob("*.drift"):
                if valid_id(drift.stem):
                    self._migrate(drift.stem)
            for path in self.paths.projects.glob("*" + project_format.SUFFIX):
                pid = path.stem
                doc = self._read_doc(pid)
                if doc is None:
                    continue  # unreadable or half-written projects are never shown
                meta, media = doc["meta"], doc["media"]
                out.append({
                    "id": pid,
                    "name": meta.get("name") or "Untitled",
                    "modified": meta.get("modified") or path.stat().st_mtime,
                    "duration": float(meta.get("duration") or 0.0),
                    "has_video": media.get("kind") == "video",
                })
        out.sort(key=lambda p: p["modified"], reverse=True)
        return out

    # ---------- create / open / delete ----------
    def create_project(self, *, name: str, media_id: str, media_path: Path, kind: str, aspect: str,
                       words: List[Dict[str, Any]], silences: List[Dict[str, Any]],
                       metadata: Optional[Dict[str, Any]] = None,
                       suggestions: Optional[List[Dict[str, Any]]] = None,
                       prepare: Optional[Callable[[Any], Optional[List[Dict[str, Any]]]]] = None) -> str:
        """prepare(model) may edit the new model (first cut) and return suggestions."""
        from scriptcut.engine.drift_schema import DriftProjectModel

        pid = self.new_id()
        model = DriftProjectModel(str(media_path), project_name=name, aspect_ratio=aspect, metadata=metadata)
        model.set_transcript(words, silences)
        model.caption_style = "bold_pop"
        model.active_pacing_profile = "natural"
        if prepare:
            suggestions = prepare(model) or suggestions
        model.repack_caption_cues()
        now = time.time()
        meta = {
            "id": pid, "name": name, "created": now, "modified": now, "kind": kind,
            "media_id": media_id, "proxy_id": None, "aspect": aspect,
            "duration": round(float(model.raw_duration), 3),
            "suggestions": suggestions or [], "captions_enabled": False, "pacing": "natural",
            "export_count": 0,
        }
        with self.lock:
            doc = project_format.to_document(model, meta, {}, None, uuid.uuid4().hex)
            project_format.write_atomic(self.project_path(pid), doc)  # one file: valid once written
        return pid

    def _load(self, pid: str):
        """(model, meta, sections, layout, revision, unknown) of a project file; migrates a previous pair first."""
        with self.lock:
            if not valid_id(pid):
                raise ValueError("bad id")
            self._migrate(pid)
            doc = self._read_doc(pid)
            if doc is None:
                raise NotFound(pid)
            clips = doc["meta"].get("clips") or {}
            media = self.media_file(str(clips.get("preview") or doc["media"].get("media_id") or ""))
            try:
                model, meta, sections, layout = project_format.from_document(doc, media)
            except (KeyError, TypeError, ValueError) as exc:
                log.warning("project %s could not be read: %s", pid, exc)
                raise NotFound(pid) from exc
            model._saved_path = str(self.project_path(pid))  # audio cache sits next to the project
            return model, meta, sections, layout, doc.get("revision"), project_format.unknown_parts(doc)

    def read_model(self, pid: str):
        """(model, meta) of any project; the open project is returned as it is in memory."""
        with self.lock:
            if pid == self.active_id and self.active is not None:
                return self.active, self.meta
            model, meta = self._load(pid)[:2]
            return model, meta

    def open(self, pid: str) -> Dict[str, Any]:
        with self.lock:
            model, meta, sections, layout, revision, unknown = self._load(pid)
            self.active, self.active_id, self.meta, self._unknown = model, pid, meta, unknown
            held = (unknown.get("media") or {}).get("assets")
            self.assets = [a for a in held if isinstance(a, dict)] if isinstance(held, list) else []
            self.sections, self.layout = self._sections_loaded(dict(sections)), layout
            self._undo, self._redo = [], []
            self.revision = revision if valid_id(str(revision or "")) else uuid.uuid4().hex
            return self.response()

    def close(self) -> None:
        with self.lock:
            self.active, self.active_id, self.meta = None, None, {}
            self.sections, self.layout, self._handler_failed, self._unknown = {}, None, set(), {}
            self.assets = []
            self._undo, self._redo = [], []
            self.revision = uuid.uuid4().hex

    # ---------- extension sections ----------
    def register_section_handler(self, name: str, on_load: Callable[[dict], dict],
                                 on_save: Callable[[dict], dict]) -> None:
        with self.lock:
            self._section_handlers[name] = (on_load, on_save)

    def _sections_loaded(self, sections: Dict[str, Any]) -> Dict[str, Any]:
        self._handler_failed = set()
        for name, (on_load, _) in self._section_handlers.items():
            if name not in sections:
                continue
            try:
                result = on_load(copy.deepcopy(sections[name]))
                if not isinstance(result, dict):
                    raise TypeError("on_load must return a dict")
                sections[name] = result
            except Exception:
                log.exception("section %s: on_load failed; the section is kept as stored", name)
                self._handler_failed.add(name)
        return sections

    def _sections_for_save(self) -> Dict[str, Any]:
        out = {}
        for name, data in self.sections.items():
            handler = self._section_handlers.get(name)
            if handler and name not in self._handler_failed:
                try:
                    result = handler[1](copy.deepcopy(data))
                    if not isinstance(result, dict):
                        raise TypeError("on_save must return a dict")
                    out[name] = result
                    continue
                except Exception:
                    log.exception("section %s: on_save failed; the section is saved as held", name)
            out[name] = data
        return out

    def section(self, ext_id: str) -> Dict[str, Any]:
        with self.lock:
            self.require_active()
            return copy.deepcopy(self.sections.get(ext_id, {}))

    def set_section(self, revision: str, ext_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """Replace an extension's section. Bumps the project revision; never an undo entry."""
        from scriptcut.extensions import ID_PATTERN  # here: extensions.py imports this module

        if not isinstance(ext_id, str) or not ID_PATTERN.match(ext_id) or not isinstance(data, dict):
            raise ValueError("a section needs a valid extension id and an object")
        with self.lock:
            self._check(revision)
            had, old = ext_id in self.sections, self.sections.get(ext_id)
            failed = ext_id in self._handler_failed
            self.sections[ext_id] = copy.deepcopy(data)
            self._handler_failed.discard(ext_id)
            new_revision = uuid.uuid4().hex
            try:
                self._save(new_revision)
            except Exception:
                if had:
                    self.sections[ext_id] = old
                else:
                    self.sections.pop(ext_id, None)
                if failed:
                    self._handler_failed.add(ext_id)
                raise
            self.revision = new_revision
            return self.response()

    # ---------- assets ----------
    def add_asset(self, revision: str, media_id: str, kind: str, name: str) -> Dict[str, Any]:
        """Record an extra media file (B-roll, sound effect) of the open project. Bumps the project
        revision; never an undo entry, so undo cannot remove an asset."""
        with self.lock:
            self._check(revision)
            record = {"media_id": media_id, "kind": kind, "name": name,
                      "added": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            self.assets.append(record)
            new_revision = uuid.uuid4().hex
            try:
                self._save(new_revision)
            except Exception:
                self.assets.pop()
                raise
            self.revision = new_revision
            return self.response()

    # ---------- shared caption state ----------
    @property
    def caption_revision(self) -> str:
        with self.lock:
            return project_format.caption_revision(self.require_active())

    def set_caption_layout(self, caption_revision: str, layout: Dict[str, Any]) -> None:
        """Save a measured layout for the current captions. No revision bump."""
        if not isinstance(layout, dict):
            raise ValueError("a layout must be an object")
        with self.lock:
            if caption_revision != self.caption_revision:
                raise Conflict("The captions changed since this layout was measured.")
            old = self.layout
            self.layout = {**copy.deepcopy(layout), "caption_revision": caption_revision}
            try:
                self._write(self.revision)
            except Exception:
                self.layout = old
                raise

    def caption_layout(self) -> Optional[Dict[str, Any]]:
        """The saved layout, only while it matches the current captions."""
        with self.lock:
            if self.active is None or not self.layout:
                return None
            if self.layout.get("caption_revision") != self.caption_revision:
                return None
            return copy.deepcopy(self.layout)

    def delete(self, pid: str) -> None:
        with self.lock:
            if not valid_id(pid):
                raise NotFound(pid)
            meta = self._read_meta(pid)
            if meta is None and not any(self.paths.projects.glob(f"{pid}.*")):
                raise NotFound(pid)
            trash = self.paths.temp / "trash" / pid
            trash.mkdir(parents=True, exist_ok=True)
            # Plain renames (same drive), media first: if a file is in use, nothing has moved yet,
            # and every rename already done is put back.
            moves = []
            doc = self._read_doc(pid)
            assets = set(project_format.asset_media_ids(doc)) if doc else set()
            for mid in assets | {(meta or {}).get("media_id"), (meta or {}).get("proxy_id"), *((meta or {}).get("old_media") or [])}:
                if mid and valid_id(mid) and (self.paths.media / mid).is_dir():
                    moves.append((self.paths.media / mid, trash / f"media-{mid}"))
            moves += [(f, trash / f.name) for f in self.paths.projects.glob(f"{pid}.*")]
            done = []
            try:
                for src, dst in moves:
                    if dst.exists():
                        shutil.rmtree(dst) if dst.is_dir() else dst.unlink()
                    os.rename(src, dst)
                    done.append((src, dst))
            except OSError as exc:
                for src, dst in reversed(done):
                    try:
                        os.rename(dst, src)
                    except OSError:
                        pass
                raise ValueError("This project's video is still in use. Close other windows that play it, "
                                 "then try again.") from exc
            if self.active_id == pid:
                self.close()

    # ---------- editing ----------
    def require_active(self):
        if self.active is None:
            raise NotFound("no project open")
        return self.active

    def _snapshot(self) -> Dict[str, Any]:
        model = self.active
        snap = {f: copy.deepcopy(getattr(model, f, None)) for f in MODEL_EDIT_FIELDS}
        snap.update({f"meta:{f}": copy.deepcopy(self.meta.get(f)) for f in META_EDIT_FIELDS})
        return snap

    def _restore(self, snap: Dict[str, Any]) -> None:
        if snap["video_path"] != self.active.video_path:
            self.active.audio_envelope, self.active._envelope_tried = None, False
        for f in MODEL_EDIT_FIELDS:
            setattr(self.active, f, copy.deepcopy(snap[f]))
        for f in META_EDIT_FIELDS:
            self.meta[f] = copy.deepcopy(snap[f"meta:{f}"])

    def _write(self, revision: str) -> None:
        unknown = {**self._unknown, "media": {**(self._unknown.get("media") or {}), "assets": self.assets}}
        doc = project_format.to_document(self.active, self.meta, self._sections_for_save(), self.layout, revision,
                                         unknown=unknown)
        project_format.write_atomic(self.project_path(self.active_id), doc)

    def _save(self, revision: str) -> None:
        self.meta["modified"] = time.time()
        self._write(revision)

    def _check(self, revision: str) -> None:
        self.require_active()
        if not revision or revision != self.revision:
            raise Conflict("This project was changed in another tab.")

    def commit(self, revision: str, op: Callable[[Any], Any]) -> Dict[str, Any]:
        with self.lock:
            self._check(revision)
            before = self._snapshot()
            try:
                op(self.active)
                if hasattr(self.active, "prune_cut_edges"):
                    self.active.prune_cut_edges()
                if hasattr(self.active, "sync_caption_cues"):
                    self.active.sync_caption_cues()
                new_revision = uuid.uuid4().hex
                self._save(new_revision)
            except Exception:
                self._restore(before)
                raise
            self._undo.append(before)
            del self._undo[:-UNDO_LIMIT]
            self._redo.clear()
            self.revision = new_revision
            return self.response()

    def _step(self, revision: str, source: List, target: List) -> Dict[str, Any]:
        with self.lock:
            self._check(revision)
            if not source:
                raise NothingToDo()
            current = self._snapshot()
            snap = source.pop()
            self._restore(snap)
            new_revision = uuid.uuid4().hex
            try:
                self._save(new_revision)
            except Exception:
                self._restore(current)
                source.append(snap)
                raise
            target.append(current)
            self.revision = new_revision
            return self.response()

    def undo(self, revision: str) -> Dict[str, Any]:
        return self._step(revision, self._undo, self._redo)

    def redo(self, revision: str) -> Dict[str, Any]:
        return self._step(revision, self._redo, self._undo)

    def replace_media(self, revision: str, media_id: str, path: Path, kind: str,
                      metadata: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Swap the project's media (attach video). Not an edit: undo never reverts it."""
        with self.lock:
            self._check(revision)
            model = self.active
            old = {k: getattr(model, k) for k in ("video_path", "width", "height", "fps", "raw_duration", "orig_width",
                                               "orig_height")}
            old_meta = dict(self.meta)
            try:
                if metadata:
                    model.video_path = str(path)
                    model.width, model.height = int(metadata["width"]), int(metadata["height"])
                    model.fps = float(metadata["fps"])
                    model.raw_duration = float(metadata["duration"])
                    model.orig_width, model.orig_height = model.width, model.height
                    model.audio_envelope = None
                else:
                    model.relink_media(str(path))
                model.audio_enhanced = False
                model.proxy_path = None
                model.sources = [str(path)]
                self.meta.setdefault("old_media", []).append(self.meta.get("media_id"))
                self.meta.update(media_id=media_id, kind=kind, proxy_id=None,
                                 duration=round(float(model.raw_duration), 3))
                new_revision = uuid.uuid4().hex
                self._save(new_revision)
                for snap in self._undo + self._redo:  # undo goes back to earlier edits of the new media
                    snap.update({k: getattr(model, k) for k in ("video_path", "width", "height", "raw_duration")})
                    snap["meta:duration"] = self.meta["duration"]
            except Exception:
                for k, v in old.items():
                    setattr(model, k, v)
                self.meta.clear()
                self.meta.update(old_meta)
                raise
            self.revision = new_revision
            return self.response()

    def set_meta(self, **values) -> None:
        """Non-edit metadata (proxy id, export count). Saved, revision unchanged."""
        with self.lock:
            self.meta.update(values)
            if self.active_id:
                self._write(self.revision)

    def set_project_meta(self, pid: str, **values) -> None:
        """Update metadata of any project (e.g. its preview proxy once ready)."""
        with self.lock:
            if pid == self.active_id:
                return self.set_meta(**values)
            doc = self._read_doc(pid)
            if doc is not None:  # every other section is written back exactly as read
                project_format.write_atomic(self.project_path(pid), project_format.update_meta(doc, values))

    # ---------- clips and frame ----------
    def clip_list(self) -> List[Dict[str, Any]]:
        """The recordings of the open project in timeline order, each with its upright picture size."""
        model = self.require_active()
        clips = self.meta.get("clips")
        if clips:
            return clips["items"]
        return [{"media_id": self.meta.get("media_id"), "name": self.meta.get("name") or model.project_name,
                 "start": 0.0, "duration": float(model.raw_duration),
                 "width": int(model.orig_width or 0), "height": int(model.orig_height or 0)}]

    def frame(self) -> Dict[str, Any]:
        """Frame shape, position and the part of the preview file that each clip shows."""
        clips, shape = self.clip_list(), self.meta.get("frame_shape") or "original"
        canvas = self.frame_canvas()
        position = self.frame_position
        size = (self.meta.get("clips") or {}).get("size") or (clips[0]["width"], clips[0]["height"])
        parts = []
        for c in clips:
            part = {"start": c["start"], "crop": framing.preview_crop(c, size, canvas, position)}
            if framing.crop_rect(c["width"], c["height"], *canvas):  # both ends, so the page can show a drag
                part["range"] = [framing.preview_crop(c, size, canvas, end) for end in (0, 1)]
            parts.append(part)
        return {"shape": shape, "position": position, "clips": parts, "movable": any("range" in p for p in parts)}

    @property
    def frame_position(self) -> float:
        held = self.meta.get("frame_position")
        return 0.5 if held is None else float(held)

    def frame_canvas(self) -> tuple:
        """The size every clip is cropped to: the chosen shape, else the first clip as recorded."""
        first, shape = self.clip_list()[0], self.meta.get("frame_shape")
        size = (first["width"], first["height"])
        return framing.output_size(*size, *FRAME_SHAPES[shape]) if shape in FRAME_SHAPES else size

    # ---------- response ----------
    def response(self) -> Dict[str, Any]:
        model = self.require_active()
        meta = self.meta
        kind = meta.get("kind", "video")
        media_id = (meta.get("clips") or {}).get("preview") or meta.get("proxy_id") or meta.get("media_id")
        keeps = model.compute_keep_segments()
        summary = model.get_summary()
        captions_doc = project_format.captions_document(model, keeps)
        return {
            "project_id": self.active_id,
            "name": meta.get("name") or model.project_name,
            "revision": self.revision,
            "caption_revision": captions_doc["revision"],
            "section_revisions": {k: project_format.section_revision(v) for k, v in self.sections.items()},
            "summary": summary,
            "words": [{k: w.get(k) for k in ("id", "word", "start", "end", "is_deleted")} for w in model.words],
            "pauses": [{"index": i, "start": s.get("start"), "end": s.get("end"),
                        "is_deleted": bool(s.get("is_deleted")), "kind": s.get("kind", "silence")}
                       for i, s in enumerate(model.silences)],
            "keep_segments": keeps,
            "suggestions": meta.get("suggestions") or [],
            "captions": {
                "enabled": bool(meta.get("captions_enabled")),
                "preset": model.caption_style if model.caption_style in CAPTION_PRESETS else "bold_pop",
                "cues": [{"start": c.get("start"), "end": c.get("end"), "text": c.get("text")}
                         for c in (model.caption_cues or [])],
                "doc": captions_doc,
            },
            "pacing": meta.get("pacing") or "natural",
            "canvas": {"width": model.width, "height": model.height, "fps": model.fps},
            "frame": self.frame() if kind == "video" else None,
            "clips": [{k: c[k] for k in ("name", "start", "duration")} for c in self.clip_list()],
            "media": {
                "kind": kind,
                "url": f"/api/media/{media_id}" if media_id else None,
                "can_attach": kind == "audio",
                "preview_ready": kind == "audio" or bool(meta.get("proxy_id")) or bool(meta.get("media_id")),
            },
            "can_undo": bool(self._undo),
            "can_redo": bool(self._redo),
        }
