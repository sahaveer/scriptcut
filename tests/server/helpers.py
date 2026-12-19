"""Helpers to build projects in tests without transcribing."""
import json
from typing import Optional

from scriptcut.server.state import Studio

META = {"duration": 10.0, "fps": 30.0, "width": 1080, "height": 1920}
WORDS = [
    {"id": 1, "word": "So", "start": 0.50, "end": 0.70, "confidence": 1.0, "is_deleted": False},
    {"id": 2, "word": "today", "start": 0.72, "end": 1.00, "confidence": 1.0, "is_deleted": False},
    {"id": 3, "word": "we", "start": 1.02, "end": 1.15, "confidence": 1.0, "is_deleted": False},
    {"id": 4, "word": "talk.", "start": 1.17, "end": 1.60, "confidence": 1.0, "is_deleted": False},
    {"id": 5, "word": "So", "start": 3.00, "end": 3.20, "confidence": 1.0, "is_deleted": False},
    {"id": 6, "word": "today", "start": 3.22, "end": 3.50, "confidence": 1.0, "is_deleted": False},
    {"id": 7, "word": "we", "start": 3.52, "end": 3.65, "confidence": 1.0, "is_deleted": False},
    {"id": 8, "word": "edit.", "start": 3.67, "end": 4.10, "confidence": 1.0, "is_deleted": False},
]
SILENCES = [{"start": 1.60, "end": 3.00, "is_deleted": False}]


def _media(studio: Studio, kind: str = "video"):
    media_id = studio.new_id()
    folder = studio.paths.media / media_id
    folder.mkdir(parents=True)
    media = folder / ("clip" + (".mp4" if kind == "video" else ".mp3"))
    media.write_bytes(b"")
    return media_id, media


def make_project(studio: Studio, name="Test clip", kind="video", suggestions=None,
                 sections: Optional[dict] = None):
    media_id, media = _media(studio, kind)
    pid = studio.create_project(
        name=name, media_id=media_id, media_path=media, kind=kind, aspect="9:16",
        words=[dict(w) for w in WORDS], silences=[dict(s) for s in SILENCES], metadata=dict(META),
        suggestions=suggestions if suggestions is not None else [
            {"id": "s1", "word_ids": [1, 2, 3, 4], "text": "So today we talk.", "kind": "repeated_take",
             "reason": "Said again at 0:03"}],
    )
    if sections is not None:
        from scriptcut.project_format import write_atomic
        path = studio.paths.projects / f"{pid}.scriptcut"
        doc = json.loads(path.read_text(encoding="utf-8"))
        doc["extensions"] = sections
        write_atomic(path, doc)
    return pid


def section_bytes(studio: Studio, pid: str, ext_id: str) -> str:
    """A section as written in the project file: key order and unicode kept."""
    doc = json.loads((studio.paths.projects / f"{pid}.scriptcut").read_text(encoding="utf-8"))
    return json.dumps(doc["extensions"][ext_id], ensure_ascii=False, sort_keys=False)


def strip_volatile(doc: dict) -> dict:
    """Drop what the .drift writer stamps on every call: modifiedAt, clip ids, the timeline hash."""
    doc = json.loads(json.dumps(doc))
    doc.pop("modifiedAt", None)
    doc.get("aiStudio", {}).pop("timelineHash", None)
    for track in doc.get("tracks", []):
        for clip in track.get("clips", []):
            if str(clip.get("id", "")).startswith("clip_"):
                clip.pop("id")
    return doc


def write_legacy_pair(studio: Studio, name="Old clip") -> str:
    """A project as the previous version wrote it: <id>.drift (version 11) + <id>.json."""
    from scriptcut.engine.drift_schema import DriftProjectModel
    media_id, media = _media(studio)
    pid = studio.new_id()
    model = DriftProjectModel(str(media), project_name=name, aspect_ratio="9:16", metadata=dict(META))
    model.set_transcript([dict(w) for w in WORDS], [dict(s) for s in SILENCES])
    model.caption_style = "bold_pop"
    model.active_pacing_profile = "natural"
    model.repack_caption_cues()
    model.save_to_drift_file(str(studio.paths.projects / f"{pid}.drift"))
    meta = {"id": pid, "name": name, "created": 1.0, "modified": 2.0, "kind": "video", "media_id": media_id,
            "proxy_id": None, "aspect": "9:16", "duration": 10.0, "suggestions": [],
            "captions_enabled": True, "pacing": "natural", "export_count": 0}
    (studio.paths.projects / f"{pid}.json").write_text(json.dumps(meta), encoding="utf-8")
    return pid


def write_broken_pairs(studio: Studio):
    """Three legacy projects that must not migrate: .drift only, .json only, unreadable .drift."""
    drift_only = write_legacy_pair(studio)
    (studio.paths.projects / f"{drift_only}.json").unlink()
    json_only = write_legacy_pair(studio)
    (studio.paths.projects / f"{json_only}.drift").unlink()
    garbage = write_legacy_pair(studio)
    (studio.paths.projects / f"{garbage}.drift").write_bytes(b"not json")
    return drift_only, json_only, garbage
