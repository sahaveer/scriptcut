"""First-run setup routes: what is installed, and install what is missing."""
from __future__ import annotations

from typing import List

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel, Field

from scriptcut.server.jobs import JobError, Jobs
from scriptcut.setup import tools


class InstallBody(BaseModel):
    components: List[str] = Field(min_length=1, max_length=2)


def build(app: FastAPI) -> APIRouter:
    if not hasattr(app.state, "jobs"):
        app.state.jobs = Jobs()
    jobs: Jobs = app.state.jobs
    paths = app.state.paths
    r = APIRouter(prefix="/api/setup")

    @r.get("/status")
    def setup_status():
        return tools.status(paths=paths)

    @r.post("/install")
    def setup_install(body: InstallBody):
        wanted = [c for c in tools.COMPONENTS if c in body.components]
        if not wanted or len(set(body.components)) != len(body.components) \
                or any(c not in tools.COMPONENTS for c in body.components):
            raise HTTPException(422, "Choose ffmpeg and/or model.")
        if jobs.busy("setup"):
            raise HTTPException(409, "Setup is already running.")

        def run(report):
            share = 1.0 / len(wanted)
            for index, component in enumerate(wanted):
                def progress(fraction=None, step=None, _i=index):
                    report(None if fraction is None else (_i + fraction) * share, step)
                try:
                    tools.install(component, progress, paths=paths)
                except tools.SetupError as exc:
                    raise JobError(str(exc))
            from scriptcut.engine import encoders
            from scriptcut.engine.runtime_paths import configure_local_engines
            configure_local_engines()
            encoders.clear_cache()
            report(1.0, "Ready")
            return tools.status(paths=paths)

        return {"job_id": jobs.start("setup", run)}

    return r
