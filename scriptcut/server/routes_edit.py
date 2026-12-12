"""Editing API: every route takes {revision, ...} and returns Studio.response()."""
from __future__ import annotations

from typing import List, Literal

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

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


class WordTextBody(Rev):
    word_id: int
    text: str = Field(min_length=1, max_length=200)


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

    @r.post("/edit/word_text")
    def word_text(body: WordTextBody):
        if not body.text.strip():
            raise HTTPException(422, "Type the word")
        known_words([body.word_id])
        return studio_call(studio.commit, body.revision, lambda m: m.update_word_text(body.word_id, body.text))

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
        if project_id == studio.active_id:
            model, name = studio.active, studio.meta.get("name") or "captions"
        else:
            meta = studio._read_meta(project_id)
            if not meta or not studio.drift_path(project_id).is_file():
                raise HTTPException(404, "Not found")
            from scriptcut.engine.drift_schema import DriftProjectModel
            model = DriftProjectModel.load_from_drift_file(str(studio.drift_path(project_id)))
            name = meta.get("name") or "captions"
        if not model.caption_cues:
            model.repack_caption_cues()
        text = model.export_srt_content()
        filename = files.safe_name(name + ".srt")
        return Response(text, media_type="application/x-subrip; charset=utf-8",
                        headers={"content-disposition": f'attachment; filename="{filename}"'})

    return r
