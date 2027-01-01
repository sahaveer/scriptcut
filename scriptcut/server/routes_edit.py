"""Editing API: every route takes {revision, ...} and returns Studio.response()."""
from __future__ import annotations

from typing import List, Literal

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from scriptcut.engine.retake_detector import detect_retakes, prune_retakes
from scriptcut.server import files
from scriptcut.server.routes_projects import check_id, studio_call
from scriptcut.server.state import CAPTION_PRESETS, Studio


class Rev(BaseModel):
    revision: str = Field(max_length=64)


class CutBody(Rev):
    word_ids: List[int] = Field(min_length=1, max_length=200000)
    cut: bool = True


class PauseBody(Rev):
    pause_index: int
    cut: bool = True


class CutPausesBody(Rev):
    min_sec: float = Field(default=0.75, ge=0.1, le=30.0)


class PacingBody(Rev):
    level: Literal["tight", "natural", "relaxed"]


class ShapeBody(Rev):
    shape: Literal["original", "9:16", "16:9", "1:1"]
    position: float = Field(default=0.5, ge=0, le=1)


class WordTextBody(Rev):
    word_id: int
    text: str = Field(min_length=1, max_length=200)


class TrimBody(Rev):
    word_id: int
    edge: Literal["start", "end"]
    frames: int = Field(ge=-60, le=60)


class CaptionsBody(Rev):
    enabled: bool
    preset: Literal["bold_pop", "clean", "neon", "bilingual"] = "bold_pop"


def build(app: FastAPI) -> APIRouter:
    studio: Studio = app.state.studio
    r = APIRouter(prefix="/api")

    def known_words(ids):
        model = studio_call(studio.require_active)
        have = {w["id"] for w in model.words}
        if any(i not in have for i in ids):
            raise HTTPException(422, "Unknown word")

    @r.post("/edit/cut")
    def cut(body: CutBody):
        known_words(body.word_ids)
        return studio_call(studio.commit, body.revision, lambda m: m.cut_words(body.word_ids, body.cut))

    @r.post("/edit/pause")
    def pause(body: PauseBody):
        model = studio_call(studio.require_active)
        if not 0 <= body.pause_index < len(model.silences):
            raise HTTPException(422, "Unknown pause")

        def op(m):
            s = m.silences[body.pause_index]
            s["is_deleted"] = body.cut
            s.pop("deleted_with_words", None)
        return studio_call(studio.commit, body.revision, op)

    @r.post("/edit/cut_pauses")
    def cut_pauses(body: CutPausesBody):
        return studio_call(studio.commit, body.revision, lambda m: m.cut_silences(min_duration=body.min_sec))

    @r.post("/edit/clean")
    def clean(body: CutPausesBody):
        """Long silences, repeated takes and false starts, in one undo step."""
        result = {}

        def op(m):
            cut = lambda items: sum(bool(x.get("is_deleted")) for x in items)
            words, silences = cut(m.words), cut(m.silences)
            m.cut_silences(min_duration=body.min_sec)
            takes = set(detect_retakes(m.words)["flagged_word_ids"])
            for take in m.detect_repeated_takes():
                takes.update(take["word_ids"])
            if takes:
                prune_retakes(m, sorted(takes))
            gone = {w["id"] for w in m.words if w.get("is_deleted")}
            studio.meta["suggestions"] = [s for s in studio.meta.get("suggestions") or []
                                          if not gone.issuperset(s["word_ids"])]
            result.update(words=cut(m.words) - words, silences=cut(m.silences) - silences)
        return {**studio_call(studio.commit, body.revision, op), "cleaned": result}

    @r.post("/edit/pacing")
    def pacing(body: PacingBody):
        from scriptcut.engine.pacing_profiles import apply_pacing_profile

        def op(m):
            # Pacing changes the timing around cuts only; every cut word and pause stays as the creator left it.
            words = [w.get("is_deleted") for w in m.words]
            pauses = [(s.get("is_deleted"), s.get("deleted_with_words")) for s in m.silences]
            apply_pacing_profile(m, body.level)
            for w, flag in zip(m.words, words):
                w["is_deleted"] = flag
            for s, (flag, with_words) in zip(m.silences, pauses):
                s["is_deleted"] = flag
                if with_words is None:
                    s.pop("deleted_with_words", None)
                else:
                    s["deleted_with_words"] = with_words
            studio.meta["pacing"] = body.level
        return studio_call(studio.commit, body.revision, op)

    @r.post("/edit/shape")
    def shape(body: ShapeBody):
        studio_call(studio.require_active)
        if studio.meta.get("kind") != "video":
            raise HTTPException(409, "Attach the video first")

        def op(m):
            meta = studio.meta
            if not meta.get("clips"):  # projects from older versions can hold the size of a turned phone video
                source = studio.media_file(str(meta.get("media_id") or ""))
                try:
                    info = files.probe(source)
                    m.orig_width, m.orig_height = info["width"] or m.orig_width, info["height"] or m.orig_height
                except (TypeError, ValueError):
                    pass
            meta.setdefault("recorded_canvas", [m.width, m.height])
            meta["frame_shape"] = None if body.shape == "original" else body.shape
            meta["frame_position"] = body.position
            m.width, m.height = studio.frame_canvas() if meta["frame_shape"] else meta["recorded_canvas"]
        return studio_call(studio.commit, body.revision, op)

    @r.post("/edit/word_text")
    def word_text(body: WordTextBody):
        if not body.text.strip():
            raise HTTPException(422, "Type the word")
        known_words([body.word_id])
        return studio_call(studio.commit, body.revision, lambda m: m.update_word_text(body.word_id, body.text))

    @r.post("/edit/trim")
    def trim(body: TrimBody):
        known_words([body.word_id])
        return studio_call(studio.commit, body.revision,
                           lambda m: m.nudge_word_boundary(body.word_id, body.edge, body.frames, m.fps or 30.0))

    @r.post("/edit/restore_all")
    def restore_all(body: Rev):
        return studio_call(studio.commit, body.revision, lambda m: m.restore_all())

    def _suggestion(sid: str):
        if len(sid) > 16 or not sid.isalnum():
            raise HTTPException(404, "Not found")
        for s in studio.meta.get("suggestions") or []:
            if s["id"] == sid:
                return s
        raise HTTPException(404, "This suggestion is no longer there.")

    @r.post("/suggestions/{sid:path}/accept")
    def accept(sid: str, body: Rev):
        studio_call(studio.require_active)
        s = _suggestion(sid)

        def op(m):
            have = {w["id"] for w in m.words}
            m.cut_words([i for i in s["word_ids"] if i in have], True)
            studio.meta["suggestions"] = [x for x in studio.meta["suggestions"] if x["id"] != sid]
        return studio_call(studio.commit, body.revision, op)

    @r.post("/suggestions/{sid:path}/dismiss")
    def dismiss(sid: str, body: Rev):
        studio_call(studio.require_active)
        _suggestion(sid)

        def op(m):
            studio.meta["suggestions"] = [x for x in studio.meta["suggestions"] if x["id"] != sid]
        return studio_call(studio.commit, body.revision, op)

    @r.post("/captions")
    def captions(body: CaptionsBody):
        def op(m):
            studio.meta["captions_enabled"] = body.enabled
            if m.caption_style != body.preset or not m.caption_cues:
                m.caption_style = body.preset
                m.repack_caption_cues()
        return studio_call(studio.commit, body.revision, op)

    @r.get("/projects/{project_id:path}/srt")
    def srt(project_id: str):
        check_id(project_id)
        model, meta = studio_call(studio.read_model, project_id)
        name = meta.get("name") or "captions"
        if not model.caption_cues:
            model.repack_caption_cues()
        text = model.export_srt_content()
        filename = files.safe_name(name + ".srt")
        return Response(text, media_type="application/x-subrip; charset=utf-8",
                        headers={"content-disposition": f'attachment; filename="{filename}"'})

    return r
