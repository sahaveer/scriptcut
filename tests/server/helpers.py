"""Helpers to build projects in tests without transcribing."""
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


def make_project(studio: Studio, name="Test clip", kind="video", suggestions=None):
    media_id = studio.new_id()
    folder = studio.paths.media / media_id
    folder.mkdir(parents=True)
    ext = ".mp4" if kind == "video" else ".mp3"
    media = folder / ("clip" + ext)
    media.write_bytes(b"")
    pid = studio.create_project(
        name=name, media_id=media_id, media_path=media, kind=kind, aspect="9:16",
        words=[dict(w) for w in WORDS], silences=[dict(s) for s in SILENCES], metadata=dict(META),
        suggestions=suggestions if suggestions is not None else [
            {"id": "s1", "word_ids": [1, 2, 3, 4], "text": "So today we talk.", "kind": "repeated_take",
             "reason": "Said again at 0:03"}],
    )
    return pid
