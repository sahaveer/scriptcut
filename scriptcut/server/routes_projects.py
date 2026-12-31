"""Project list / open / delete / undo / redo."""
from __future__ import annotations

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel, Field

from scriptcut.server.state import Conflict, NotFound, NothingToDo, Studio, valid_id


class RevisionBody(BaseModel):
    revision: str = Field(max_length=64)


def check_id(value: str) -> str:
    if not valid_id(value):
        raise HTTPException(422, "Unknown item")
    return value


def studio_call(fn, *args, **kwargs):
    """Map Studio exceptions to HTTP errors with plain messages."""
    try:
        return fn(*args, **kwargs)
    except Conflict as exc:
        raise HTTPException(409, "This project was changed in another tab. It has been reloaded.") from exc
    except NotFound as exc:
        raise HTTPException(404, "Not found") from exc
    except NothingToDo as exc:
        raise HTTPException(409, "Nothing to undo or redo") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def build(app: FastAPI) -> APIRouter:
    if not hasattr(app.state, "studio"):
        app.state.studio = Studio(app.state.paths)
    studio: Studio = app.state.studio
    r = APIRouter(prefix="/api")

    @r.get("/projects")
    def list_projects():
        return studio.list_projects()

    @r.get("/project")
    def active_project(if_open: int = 0):
        if if_open and studio.active is None:
            return None  # the UI asks this at start; "nothing open" is not an error there
        return studio_call(studio.response)

    @r.post("/projects/{project_id:path}/open")
    def open_project(project_id: str):
        return studio_call(studio.open, check_id(project_id))

    @r.delete("/projects/{project_id:path}")
    def delete_project(project_id: str):
        check_id(project_id)
        jobs = getattr(app.state, "jobs", None)
        if jobs is not None and jobs.busy(("attach", "append", "export")):
            raise HTTPException(409, "Wait for the running export or upload to finish, then delete the project.")
        studio_call(studio.delete, project_id)
        return {"ok": True}

    @r.post("/undo")
    def undo(body: RevisionBody):
        return studio_call(studio.undo, body.revision)

    @r.post("/redo")
    def redo(body: RevisionBody):
        return studio_call(studio.redo, body.revision)

    return r
