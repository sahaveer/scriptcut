"""Project state: one active project, edits with revisions, undo / redo, atomic saves.

Layout (all inside config folders, never paths from the browser):
  projects/<id>.drift   the project (.drift version 11, written atomically with a .bak)
  projects/<id>.json    ScriptCut metadata: name, media ids, suggestions, captions switch
  media/<media_id>/<sanitised file name>
"""
from __future__ import annotations

import copy
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from scriptcut.config import Paths

ID_RE = re.compile(r"^[a-f0-9]{32}$")
UNDO_LIMIT = 100

# Fields an edit may change. Undo / redo restore only these, never the media.
MODEL_EDIT_FIELDS = (
    "words", "silences", "timeline_order", "cut_edges", "caption_style", "caption_cues",
    "caption_emphasis_groups", "tail_padding_sec", "lead_in_sec", "sentence_gap_sec",
    "intra_sentence_clamp_sec", "active_pacing_profile",
)
META_EDIT_FIELDS = ("suggestions", "captions_enabled", "pacing")
PACING_LEVELS = ("tight", "natural", "relaxed")
CAPTION_PRESETS = ("bold_pop", "clean", "neon", "bilingual")


class Conflict(Exception):
    """The edit was made against an old revision (another tab, or a stale page)."""


class NotFound(Exception):
    pass


class NothingToDo(Exception):
    pass


def valid_id(value: str) -> bool:
    return bool(ID_RE.match(value or ""))


def _write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("x", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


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

    # ---------- ids and files ----------
    @staticmethod
    def new_id() -> str:
        return uuid.uuid4().hex

    def drift_path(self, pid: str) -> Path:
        return self.paths.projects / f"{pid}.drift"

    def meta_path(self, pid: str) -> Path:
        return self.paths.projects / f"{pid}.json"

    def media_file(self, media_id: str) -> Optional[Path]:
        if not valid_id(media_id):
            return None
        folder = self.paths.media / media_id
        if not folder.is_dir():
            return None
        files = [p for p in folder.iterdir() if p.is_file() and not p.name.endswith((".part", ".tmp"))]
        return files[0] if files else None

    def _read_meta(self, pid: str) -> Optional[Dict[str, Any]]:
        try:
            data = json.loads(self.meta_path(pid).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    # ---------- listing ----------
    def list_projects(self) -> List[Dict[str, Any]]:
        out = []
        for meta_file in self.paths.projects.glob("*.json"):
            pid = meta_file.stem
            if not valid_id(pid) or not self.drift_path(pid).is_file():
                continue  # half-written projects are never shown
            meta = self._read_meta(pid)
            if not meta:
                continue
            out.append({
                "id": pid,
                "name": meta.get("name") or "Untitled",
                "modified": meta.get("modified") or meta_file.stat().st_mtime,
                "duration": float(meta.get("duration") or 0.0),
                "has_video": meta.get("kind") == "video",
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
        model.save_to_drift_file(str(self.drift_path(pid)))
        now = time.time()
        meta = {
            "id": pid, "name": name, "created": now, "modified": now, "kind": kind,
            "media_id": media_id, "proxy_id": None, "aspect": aspect,
            "duration": round(float(model.raw_duration), 3),
            "suggestions": suggestions or [], "captions_enabled": False, "pacing": "natural",
            "export_count": 0,
        }
        _write_json_atomic(self.meta_path(pid), meta)  # written last: the project is valid only now
        return pid

    def open(self, pid: str) -> Dict[str, Any]:
        from scriptcut.engine.drift_schema import DriftProjectModel

        with self.lock:
            if not valid_id(pid):
                raise ValueError("bad id")
            meta = self._read_meta(pid)
            if not meta or not self.drift_path(pid).is_file():
                raise NotFound(pid)
            media = self.media_file(meta.get("media_id", ""))
            model = DriftProjectModel.load_from_drift_file(str(self.drift_path(pid)))
            if media is not None:
                model.video_path = str(media)
            self.active, self.active_id, self.meta = model, pid, meta
            self._undo, self._redo = [], []
            self.revision = uuid.uuid4().hex
            return self.response()

    def close(self) -> None:
        with self.lock:
            self.active, self.active_id, self.meta = None, None, {}
            self._undo, self._redo = [], []
            self.revision = uuid.uuid4().hex

    def delete(self, pid: str) -> None:
        with self.lock:
            meta = self._read_meta(pid)
            if meta is None and not self.drift_path(pid).exists():
                raise NotFound(pid)
            trash = self.paths.temp / "trash" / pid
            trash.mkdir(parents=True, exist_ok=True)
            # Plain renames (same drive), media first: if a file is in use, nothing has moved yet,
            # and every rename already done is put back.
            moves = []
            for mid in {(meta or {}).get("media_id"), (meta or {}).get("proxy_id"), *((meta or {}).get("old_media") or [])}:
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
        for f in MODEL_EDIT_FIELDS:
            setattr(self.active, f, copy.deepcopy(snap[f]))
        for f in META_EDIT_FIELDS:
            self.meta[f] = copy.deepcopy(snap[f"meta:{f}"])

    def _save(self) -> None:
        self.active.save_to_drift_file(str(self.drift_path(self.active_id)))
        self.meta["modified"] = time.time()
        _write_json_atomic(self.meta_path(self.active_id), self.meta)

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
                self._save()
            except Exception:
                self._restore(before)
                raise
            self._undo.append(before)
            del self._undo[:-UNDO_LIMIT]
            self._redo.clear()
            self.revision = uuid.uuid4().hex
            return self.response()

    def _step(self, revision: str, source: List, target: List) -> Dict[str, Any]:
        with self.lock:
            self._check(revision)
            if not source:
                raise NothingToDo()
            current = self._snapshot()
            snap = source.pop()
            self._restore(snap)
            try:
                self._save()
            except Exception:
                self._restore(current)
                source.append(snap)
                raise
            target.append(current)
            self.revision = uuid.uuid4().hex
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
            old = {k: getattr(model, k) for k in ("video_path", "width", "height", "fps", "raw_duration")}
            old_meta = dict(self.meta)
            try:
                if metadata:
                    model.video_path = str(path)
                    model.width, model.height = int(metadata["width"]), int(metadata["height"])
                    model.fps = float(metadata["fps"])
                    model.raw_duration = float(metadata["duration"])
                    model.audio_envelope = None
                else:
                    model.relink_media(str(path))
                model.audio_enhanced = False
                model.proxy_path = None
                model.sources = [str(path)]
                self.meta.setdefault("old_media", []).append(self.meta.get("media_id"))
                self.meta.update(media_id=media_id, kind=kind, proxy_id=None,
                                 duration=round(float(model.raw_duration), 3))
                self._save()
            except Exception:
                for k, v in old.items():
                    setattr(model, k, v)
                self.meta.clear()
                self.meta.update(old_meta)
                raise
            self.revision = uuid.uuid4().hex
            return self.response()

    def set_meta(self, **values) -> None:
        """Non-edit metadata (proxy id, export count). Saved, revision unchanged."""
        with self.lock:
            self.meta.update(values)
            if self.active_id:
                _write_json_atomic(self.meta_path(self.active_id), self.meta)

    def set_project_meta(self, pid: str, **values) -> None:
        """Update metadata of any project (e.g. its preview proxy once ready)."""
        with self.lock:
            if pid == self.active_id:
                return self.set_meta(**values)
            meta = self._read_meta(pid)
            if meta is not None:
                meta.update(values)
                _write_json_atomic(self.meta_path(pid), meta)

    # ---------- response ----------
    def response(self) -> Dict[str, Any]:
        model = self.require_active()
        meta = self.meta
        kind = meta.get("kind", "video")
        media_id = meta.get("proxy_id") or meta.get("media_id")
        keeps = model.compute_keep_segments()
        summary = model.get_summary()
        return {
            "project_id": self.active_id,
            "name": meta.get("name") or model.project_name,
            "revision": self.revision,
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
            },
            "pacing": meta.get("pacing") or "natural",
            "canvas": {"width": model.width, "height": model.height, "fps": model.fps},
            "media": {
                "kind": kind,
                "url": f"/api/media/{media_id}" if media_id else None,
                "can_attach": kind == "audio",
                "preview_ready": kind == "audio" or bool(meta.get("proxy_id")) or bool(meta.get("media_id")),
            },
            "can_undo": bool(self._undo),
            "can_redo": bool(self._redo),
        }
