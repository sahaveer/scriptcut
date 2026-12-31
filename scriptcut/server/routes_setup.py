"""First-run setup routes: what is installed, and install what is missing."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel, Field

from scriptcut import config
from scriptcut.server.jobs import JobError, Jobs
from scriptcut.server.routes_media import model_jobs_lock, reset_transcriber
from scriptcut.setup import tools


class InstallBody(BaseModel):
    components: list[str] = Field(min_length=1, max_length=3)
    models: list[str] | None = Field(default=None, max_length=4)


class ModelBody(BaseModel):
    model: str


class ActiveBody(ModelBody):
    device: Literal["cpu", "gpu"]


def build(app: FastAPI) -> APIRouter:
    if not hasattr(app.state, "jobs"):
        app.state.jobs = Jobs()
    jobs: Jobs = app.state.jobs
    paths = app.state.paths
    r = APIRouter(prefix="/api/setup")

    @r.get("/status")
    def setup_status():
        return tools.status(paths=paths)

    def require_idle():
        if jobs.busy(("setup", "transcribe", "append")):
            raise HTTPException(409, "Wait for setup or transcription to finish.")

    @r.post("/install")
    def setup_install(body: InstallBody):
        if len(set(body.components)) != len(body.components) \
                or any(c not in tools.COMPONENTS for c in body.components):
            raise HTTPException(422, "Choose ffmpeg, model and/or voice.")
        manifest = tools.load_manifest()
        catalog = manifest["models"]
        if any(model_id not in catalog for model_id in body.models or []):
            raise HTTPException(422, "Choose a speech model from the list.")
        wanted = [("ffmpeg", None)] if "ffmpeg" in body.components else []
        if "voice" in body.components:
            wanted.append(("voice", None))
        if "model" in body.components:
            model_ids = body.models or [config.default_model(catalog)]
            wanted.extend(("model", model_id) for model_id in dict.fromkeys(model_ids))

        def run(report):
            share = 1.0 / len(wanted)
            try:
                for index, (component, model_id) in enumerate(wanted):
                    def progress(fraction=None, step=None, _i=index):
                        report(None if fraction is None else (_i + fraction) * share, step)
                    tools.install(component, progress, paths=paths, manifest=manifest, model_id=model_id)
            except tools.SetupError as exc:
                raise JobError(str(exc))
            finally:
                if "model" in body.components:
                    reset_transcriber()
            from scriptcut.engine import encoders
            from scriptcut.engine.runtime_paths import configure_local_engines
            configure_local_engines()
            encoders.clear_cache()
            report(1.0, "Ready")
            return tools.status(paths=paths, manifest=manifest)

        with model_jobs_lock:
            require_idle()
            return {"job_id": jobs.start("setup", run)}

    @r.post("/active")
    def setup_active(body: ActiveBody):
        with model_jobs_lock:
            require_idle()
            manifest = tools.load_manifest()
            try:
                tools.set_active(paths, manifest["models"], body.model, body.device)
            except tools.SetupError as exc:
                raise HTTPException(422, str(exc)) from exc
            reset_transcriber()
            return tools.status(paths=paths, manifest=manifest)

    @r.post("/remove")
    def setup_remove(body: ModelBody):
        with model_jobs_lock:
            require_idle()
            manifest = tools.load_manifest()
            try:
                tools.remove_model(paths, manifest["models"], body.model)
            except tools.SetupError as exc:
                raise HTTPException(422, str(exc)) from exc
            return tools.status(paths=paths, manifest=manifest)

    return r
