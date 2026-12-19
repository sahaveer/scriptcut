"""Export the edited MP4 (+ SRT). Exports are referred to by id only."""
from __future__ import annotations

import copy
import logging
import os
import re
import subprocess
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, StrictBool

from scriptcut import project_format

from scriptcut.server import files
from scriptcut.server.jobs import JobError, Jobs
from scriptcut.server.routes_projects import check_id
from scriptcut.server.state import Studio


class ExportBody(BaseModel):
    revision: str = Field(max_length=64)
    enhance_voice: bool = True
    srt: bool = True
    options: dict[str, StrictBool] = Field(default_factory=dict)


def reveal_in_explorer(path: Path) -> None:
    if os.name == "nt":
        subprocess.Popen(["explorer", "/select,", str(path)])


def _next_version(folder: Path, stem: str) -> int:
    pattern = re.compile(re.escape(stem) + r"_v(\d+)\.mp4$", re.IGNORECASE)
    found = [int(m.group(1)) for p in folder.glob(f"{stem}_v*.mp4") if (m := pattern.match(p.name))]
    return max(found, default=0) + 1


def clamp_keeps(keeps, duration: float, min_len: float = 0.1):
    """Trim keep segments to the media's real length; drop ones that end up shorter than min_len."""
    out = []
    for k in keeps:
        start, end = float(k["start"]), min(float(k["end"]), float(duration))
        if end - start >= min_len:
            out.append({**k, "start": start, "end": end})
    return out


def build(app: FastAPI) -> APIRouter:
    studio: Studio = app.state.studio
    jobs: Jobs = app.state.jobs
    r = APIRouter(prefix="/api")

    def export_path(export_id: str) -> Path:
        check_id(export_id)
        rel = (studio.meta.get("exports") or {}).get(export_id) if studio.active else None
        if not rel:
            raise HTTPException(404, "Not found")
        path = (studio.paths.exports / rel).resolve()
        try:
            path.relative_to(studio.paths.exports.resolve())
        except ValueError:
            raise HTTPException(404, "Not found")
        if not path.is_file():
            raise HTTPException(404, "This export was moved or deleted.")
        return path

    def available(option):
        try:
            return option["available"] is None or bool(option["available"](studio))
        except Exception:
            return False

    @r.get("/export/options")
    def list_options():
        with studio.lock:
            return [dict(key=o["key"], label=o["label"], default=o["default"], available=available(o))
                    for o in app.state.extensions["export_options"]]

    @r.post("/export")
    def start_export(body: ExportBody):
        with studio.lock:
            if studio.active is None:
                raise HTTPException(404, "Open a project first")
            if body.revision != studio.revision:
                raise HTTPException(409, "This project was changed in another tab. It has been reloaded.")
            if studio.meta.get("kind") != "video":
                raise HTTPException(409, "Attach the video first")
            if jobs.busy("export"):
                raise HTTPException(409, "An export is already running")
            model = studio.active
            keeps = model.compute_keep_segments()
            if not keeps:
                raise HTTPException(409, "Everything is cut. Bring some words back first.")
            if not model.caption_cues:
                model.repack_caption_cues()
            srt_text = model.export_srt_content() if body.srt else None
            source = Path(model.video_path)
            name = studio.meta.get("name") or "video"
            pid = studio.active_id
            selected = [o for o in app.state.extensions["export_options"]
                        if body.options.get(o["key"], o["default"]) and available(o)]
            if selected:
                captions = project_format.captions_document(model, keeps)
                captions["layout"] = studio.caption_layout()
                snapshot = copy.deepcopy(dict(
                    project_id=pid, revision=body.revision, caption_revision=studio.caption_revision,
                    captions=captions, sections=studio.sections, keep_segments=keeps, name=name,
                    canvas=dict(width=model.width, height=model.height, fps=model.fps)))

        stem = files.safe_name(name + ".mp4")[:-4]
        folder = studio.paths.exports / stem
        folder.mkdir(parents=True, exist_ok=True)

        def run(report):
            from scriptcut.engine import encoders
            from scriptcut.engine.video_assembler import assemble_first_cut
            report(0.02, "Choosing the video encoder")
            real = files.probe(source)["duration"]
            cut_list = clamp_keeps(keeps, real) if real else keeps
            if not cut_list:
                raise JobError("Everything is cut. Bring some words back first.")
            try:
                enc = encoders.pick("ffmpeg", "hevc")
            except RuntimeError:
                raise JobError("No working video encoder was found. Re-run the setup screen.")
            version = _next_version(folder, stem)
            out = folder / f"{stem}_v{version}.mp4"
            work = folder / f".{stem}_v{version}.part.mp4"
            steps = {"audio_mastering": "Enhancing your voice", "slicing": "Cutting the video",
                     "audio_mux": "Joining the sound", "final_mux": "Saving the file"}

            def progress(pct, stage, _detail):
                report(pct / 100.0 * (0.60 if selected else 0.97), steps.get(stage))
            try:
                res = assemble_first_cut(str(source), str(work), cut_list, enhance_audio=body.enhance_voice,
                                         progress_callback=progress, encoder=enc)
            except ValueError as exc:
                raise JobError(str(exc))
            except subprocess.CalledProcessError:
                raise JobError("The export failed while encoding. Try again; if it keeps failing, re-run setup.")
            finally:
                if not work.exists():
                    work.with_suffix("").unlink(missing_ok=True)
            os.replace(work, out)
            if srt_text is not None:
                out.with_suffix(".srt").write_text(srt_text, encoding="utf-8")
            export_id = studio.new_id()
            rel = out.relative_to(studio.paths.exports).as_posix()
            with studio.lock:
                current = studio.meta if studio.active_id == pid else (studio._read_meta(pid) or {})
                studio.set_project_meta(pid, exports={**(current.get("exports") or {}), export_id: rel})
            outputs, errors = [], []
            for index, option in enumerate(selected):
                key = option["key"]

                def option_report(value, message=None, offset=index):
                    fraction = 0 if value is None else max(0, min(1, value))
                    report(0.60 + 0.39 * (offset + fraction) / len(selected), message)

                try:
                    data = dict(copy.deepcopy(snapshot), stem=stem, version=version, folder=folder)
                    result = option["run"](out, data, option_report)
                    if result is None:
                        continue
                    path = Path(result).resolve()
                    if not path.is_relative_to(folder.resolve()) or not path.is_file():
                        logging.getLogger(__name__).warning("Ignored invalid output from %s", key)
                        continue
                    extra_id = studio.new_id()
                    extra_rel = path.relative_to(studio.paths.exports.resolve()).as_posix()
                    with studio.lock:
                        current = studio.meta if studio.active_id == pid else (studio._read_meta(pid) or {})
                        studio.set_project_meta(pid, exports={**(current.get("exports") or {}), extra_id: extra_rel})
                    outputs.append(dict(key=key, export_id=extra_id, filename=path.name))
                except JobError as exc:
                    errors.append(dict(key=key, message=str(exc)))
                except Exception:
                    errors.append(dict(key=key, message="The extra export failed. Your cut is saved."))
            info = files.probe(out)
            return {"outputs": outputs, "option_errors": errors,
                    "export_id": export_id, "filename": out.name, "duration": round(info["duration"], 3),
                    "encoder": res.get("encoder", enc.name), "has_srt": srt_text is not None}

        job_id = jobs.start_exclusive("export", run)
        if job_id is None:
            raise HTTPException(409, "An export is already running")
        return {"job_id": job_id}

    @r.get("/exports/{export_id:path}/file")
    def export_file(export_id: str):
        path = export_path(export_id)
        return FileResponse(path, filename=path.name)

    @r.post("/exports/{export_id:path}/reveal")
    def reveal(export_id: str):
        reveal_in_explorer(export_path(export_id))
        return {"ok": True}

    return r
