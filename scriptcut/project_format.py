"""ScriptCut project file, version 1: `projects/<id>.scriptcut` (JSON, UTF-8).

Top level: format, version, revision, meta, media, edit, captions, extensions.
The field table (which model attribute lands where) is in docs/specs/notes-project-format.md.

- `meta`: project metadata (name, dates, suggestions, captions switch, pacing, exports, ...).
- `media`: the project's media by id, never by path.
- `edit`: edit fields plus the other model fields a full round trip needs.
- `captions`: shared caption state, with a content-hash `revision` and an optional measured `layout`.
- `extensions`: one opaque object per extension id, written back exactly as loaded.

Older projects (`<id>.drift` version 11 + `<id>.json`) are migrated one way by `migrate_drift_pair`;
the old files are never changed.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

FORMAT = "scriptcut-project"
VERSION = 1
SUFFIX = ".scriptcut"

# Keys of the flat in-memory metadata that live under `media` in the file.
MEDIA_META_KEYS = ("media_id", "proxy_id", "kind", "aspect")
# Model edit fields stored under `edit` (caption edit fields live under `captions`).
EDIT_FIELDS = ("words", "silences", "timeline_order", "cut_edges", "tail_padding_sec", "lead_in_sec",
               "sentence_gap_sec", "intra_sentence_clamp_sec", "active_pacing_profile")
# Other model fields the round trip needs, stored under `edit` with their model names.
MODEL_FIELDS = ("project_name", "project_id", "created_at", "asset_id", "asset_duration_us", "audio_enhanced",
                "caption_position_x", "caption_position_y", "caption_custom_styles", "timeline_parts",
                "broll_clips", "story_plan", "input_project_dir", "sources", "clip_offsets", "proxy_path")
# captions key -> (model attribute, empty value)
CAPTION_FIELDS = (
    ("cues", "caption_cues", []),
    ("emphasis_groups", "caption_emphasis_groups", []),
    ("word_entries", "caption_word_entries", {}),
    ("caption_words", "caption_transcript_words", None),
    ("seam_word_ids", "caption_seam_word_ids", []),
)
FPS_MODES = ("match_camera", "preserve_screen")
TOP_KEYS = ("format", "version", "revision", "meta", "media", "edit", "captions", "extensions")
MEDIA_KEYS = ("media_id", "proxy_id", "kind", "aspect", "width", "height", "fps", "raw_duration", "assets")


class MigrationError(Exception):
    """A previous-format project could not be converted; its files were left as they are."""


def _canonical_hash(value: Any) -> str:
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- captions
def _captions_body(model) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "default_style": {"preset": getattr(model, "caption_style", None),
                          "fields": copy.deepcopy(getattr(model, "caption_style_fields", None) or {})},
    }
    for key, attr, empty in CAPTION_FIELDS:
        value = getattr(model, attr, None)
        body[key] = copy.deepcopy(value if value is not None else empty)
    return body


def caption_inputs(model, keeps: Optional[list] = None) -> Dict[str, Any]:
    """Everything that decides how the captions look, read and sit in output time.

    `keeps` are the model's kept segments when the caller already has them (they map cue times to output time).
    """
    inputs = _captions_body(model)
    inputs["position"] = {"x": getattr(model, "caption_position_x", None),
                          "y": getattr(model, "caption_position_y", None)}
    inputs["custom_styles"] = copy.deepcopy(getattr(model, "caption_custom_styles", None) or {})
    if keeps is None:
        keeps = model.compute_keep_segments()
    inputs["keep_segments"] = [(round(float(k["start"]), 3), round(float(k["end"]), 3)) for k in keeps]
    return inputs


def caption_revision(model, keeps: Optional[list] = None) -> str:
    """Content hash of the caption inputs (16 hex characters). The same content gives the same revision."""
    return _canonical_hash(caption_inputs(model, keeps))


def captions_document(model, keeps: Optional[list] = None) -> Dict[str, Any]:
    """The `captions` object of the file, without `layout`."""
    return {"revision": caption_revision(model, keeps), **_captions_body(model)}


def unknown_parts(doc: dict) -> Dict[str, Any]:
    """Keys of a loaded document this version does not write itself, kept so a save writes them back:
    unknown top-level keys, unknown `media` keys and `media.assets`."""
    media = doc.get("media") or {}
    return {
        "top": {k: copy.deepcopy(v) for k, v in doc.items() if k not in TOP_KEYS},
        "media": {k: copy.deepcopy(v) for k, v in media.items() if k not in MEDIA_KEYS or k == "assets"},
    }


def asset_media_ids(doc: dict) -> list:
    """Media ids of the extra assets a document lists under `media.assets`."""
    assets = (doc.get("media") or {}).get("assets") or []
    return [a["media_id"] for a in assets if isinstance(a, dict) and isinstance(a.get("media_id"), str)]


def section_revision(section: Any) -> str:
    return _canonical_hash(section)


# ---------------------------------------------------------------- document
def to_document(model, meta: dict, sections: dict, layout: Optional[dict], revision: str,
                unknown: Optional[dict] = None) -> dict:
    """`unknown` is `unknown_parts()` of the loaded document; those keys are written back unchanged."""
    flat = dict(meta or {})
    unknown = unknown or {}
    media = {
        "media_id": flat.get("media_id"), "proxy_id": flat.get("proxy_id"), "kind": flat.get("kind"),
        "aspect": flat.get("aspect"), "width": model.orig_width, "height": model.orig_height, "fps": model.fps,
        "raw_duration": model.raw_duration, "assets": [],
    }
    media.update(copy.deepcopy(unknown.get("media") or {}))
    edit: Dict[str, Any] = {f: copy.deepcopy(getattr(model, f, None)) for f in EDIT_FIELDS}
    edit["canvas_width"], edit["canvas_height"] = model.width, model.height
    edit.update({f: copy.deepcopy(getattr(model, f, None)) for f in MODEL_FIELDS})
    path = getattr(model, "companion_video_path", None)
    edit["companion_video"] = {
        "path": path,
        "sync_offset_sec": float(getattr(model, "companion_sync_offset_sec", 0.0) or 0.0),
        "mute_audio": bool(getattr(model, "companion_mute_audio", True)),
        "fps_mode": str(getattr(model, "companion_fps_mode", "match_camera") or "match_camera"),
    } if path else None
    captions = captions_document(model)
    captions["layout"] = copy.deepcopy(layout)
    doc = {
        "format": FORMAT,
        "version": VERSION,
        "revision": revision,
        "meta": {k: copy.deepcopy(v) for k, v in flat.items() if k not in MEDIA_META_KEYS},
        "media": media,
        "edit": edit,
        "captions": captions,
        "extensions": dict(sections or {}),
    }
    for key, value in (unknown.get("top") or {}).items():
        doc.setdefault(key, copy.deepcopy(value))
    return doc


def check_document(doc: Any) -> dict:
    """Raise ValueError unless `doc` is a version 1 project document."""
    if not isinstance(doc, dict) or doc.get("format") != FORMAT:
        raise ValueError("not a ScriptCut project")
    if doc.get("version") != VERSION:
        raise ValueError(f"unsupported project version: {doc.get('version')!r}")
    for key in ("meta", "media", "edit", "captions", "extensions"):
        if not isinstance(doc.get(key), dict):
            raise ValueError(f"project section missing: {key}")
    return doc


def read_document(path: Path) -> dict:
    """Read and check a project file. Raises OSError or ValueError."""
    return check_document(json.loads(Path(path).read_text(encoding="utf-8")))


def flat_meta(doc: dict) -> dict:
    """The in-memory metadata: `meta` plus the media keys."""
    meta = copy.deepcopy(doc.get("meta") or {})
    media = doc.get("media") or {}
    for key in MEDIA_META_KEYS:
        meta[key] = copy.deepcopy(media.get(key))
    return meta


def update_meta(doc: dict, values: dict) -> dict:
    """Write metadata values into a document in place, each in its own section."""
    for key, value in values.items():
        doc["media" if key in MEDIA_META_KEYS else "meta"][key] = copy.deepcopy(value)
    return doc


def from_document(doc: dict, media_path: Optional[Path]) -> Tuple[Any, dict, dict, Optional[dict]]:
    """Build the model from a document. Returns (model, meta, sections, layout)."""
    from scriptcut.engine.drift_schema import DriftProjectModel

    check_document(doc)
    meta = flat_meta(doc)
    media, edit, captions = doc["media"], doc["edit"], doc["captions"]
    model = DriftProjectModel(
        str(media_path) if media_path else "",
        project_name=edit.get("project_name") or meta.get("name") or "Project",
        aspect_ratio=media.get("aspect") or "16:9",
        metadata={"duration": float(media.get("raw_duration") or 0.0), "fps": media.get("fps") or 30.0,
                  "width": media.get("width") or 0, "height": media.get("height") or 0},
    )
    if not media_path:
        model.video_path = ""
    if edit.get("canvas_width") and edit.get("canvas_height"):
        model.width, model.height = edit["canvas_width"], edit["canvas_height"]
    for f in EDIT_FIELDS + MODEL_FIELDS:
        if f in edit:
            setattr(model, f, copy.deepcopy(edit[f]))
    model.words = model.words or []
    model.silences = model.silences or []
    model.timeline_order = list(model.timeline_order or [])
    model._normalize_timeline_order()
    companion = edit.get("companion_video")
    if isinstance(companion, dict) and companion.get("path"):
        model.companion_video_path = str(companion["path"])
        try:
            model.companion_sync_offset_sec = float(companion.get("sync_offset_sec", 0.0) or 0.0)
        except (TypeError, ValueError):
            model.companion_sync_offset_sec = 0.0
        model.companion_mute_audio = bool(companion.get("mute_audio", True))
        mode = str(companion.get("fps_mode") or "match_camera")
        model.companion_fps_mode = mode if mode in FPS_MODES else "match_camera"

    style = captions.get("default_style") or {}
    model.caption_style = style.get("preset") or "bold_pop"
    model.caption_style_fields = copy.deepcopy(style.get("fields") or {})
    for key, attr, empty in CAPTION_FIELDS:
        value = captions.get(key)
        setattr(model, attr, copy.deepcopy(value if value is not None else empty))

    # The same load-time normalisation every project reader applies.
    model.cut_edges = model._sanitize_cut_edges(model.cut_edges or [])
    model._reconcile_loaded_duration()
    model._settle_loaded_pauses()

    layout = captions.get("layout")
    return model, meta, doc["extensions"], copy.deepcopy(layout) if isinstance(layout, dict) else None


# ---------------------------------------------------------------- files
def write_atomic(path: Path, doc: dict) -> None:
    """Write `doc` to `path` atomically; the previous file is kept as `<name>.bak`."""
    path = Path(path)
    data = json.dumps(doc, ensure_ascii=False, indent=2).encode("utf-8")
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with tmp.open("xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            shutil.copyfile(path, path.with_name(path.name + ".bak"))
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def migrate_drift_pair(drift: Path, meta_json: Path, out: Path, media_path: Optional[Path] = None) -> Path:
    """Convert `<id>.drift` (version 11) + `<id>.json` into `out`. The old files are only read.

    The media must resolve: `media_path` (the project's media folder) or else the path inside the `.drift`.
    Raises MigrationError when anything is missing or unreadable; nothing is written then.
    """
    from scriptcut.engine.drift_schema import DriftProjectModel

    drift, meta_json, out = Path(drift), Path(meta_json), Path(out)
    try:
        meta = json.loads(meta_json.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise MigrationError(f"metadata unreadable: {exc}") from exc
    if not isinstance(meta, dict):
        raise MigrationError("metadata is not an object")
    try:
        model = DriftProjectModel.load_from_drift_file(str(drift))
    except Exception as exc:
        raise MigrationError(f"project unreadable: {exc}") from exc
    if getattr(model, "read_only", False):
        raise MigrationError("project holds desktop edits")
    if media_path is not None and Path(media_path).is_file():
        media = Path(media_path)
    elif model.video_path and Path(model.video_path).is_file():
        media = Path(model.video_path)
    else:
        raise MigrationError("media not found")
    model.video_path = str(media)
    doc = to_document(model, meta, {}, None, uuid.uuid4().hex)
    write_atomic(out, doc)
    return out
