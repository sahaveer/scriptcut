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

from scriptcut import config, project_format

from scriptcut.server import export_folder, export_space, files, folder_picker
from scriptcut.server.jobs import JobError, Jobs
from scriptcut.server.routes_projects import check_id
from scriptcut.server.state import Studio


class ExportBody(BaseModel):
    revision: str = Field(max_length=64)
    enhance_voice: bool = True
    srt: bool = True
    clean_voice: bool = False
    lossless: bool = False
    options: dict[str, StrictBool] = Field(default_factory=dict)


def reveal_in_explorer(path: Path) -> None:
    if os.name == "nt":
        subprocess.Popen(["explorer", "/select,", str(path)])


def _next_version(folder: Path, stem: str) -> int:
    """Above every version already there, captions files too: the folder may hold the user's own files."""
    pattern = re.compile(re.escape(stem) + r"_v(\d+)(_[^.]*)?\.(mp4|mkv|srt)$", re.IGNORECASE)
    found = [int(m.group(1)) for p in folder.iterdir() if (m := pattern.match(p.name))]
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
    current: dict = {}   # the export the bar shows: job_id, project_id, name
    made_here: dict = {}  # export id -> saved_as(), so a finished export opens while another project is open

    def export_path(export_id: str) -> Path:
        check_id(export_id)
        rel = ((studio.meta.get("exports") or {}).get(export_id) if studio.active else None) or made_here.get(export_id)
        if not rel:
            raise HTTPException(404, "Not found")
        path = (studio.paths.exports / rel).resolve()
        if not any(path.is_relative_to(f.resolve()) for f in export_folder.known(studio.paths)):
            raise HTTPException(404, "Not found")
        if not path.is_file():
            raise HTTPException(404, "This export was moved or deleted.")
        return path

    def saved_as(path: Path) -> str:
        """Relative inside ScriptCut's own folder, so that folder can be moved. Otherwise the full path."""
        path, home = path.resolve(), studio.paths.exports.resolve()
        return path.relative_to(home).as_posix() if path.is_relative_to(home) else str(path)

    def available(option):
        try:
            return option["available"] is None or bool(option["available"](studio))
        except Exception:
            return False

    def chosen_voice() -> str | None:
        """The sound an extension chose for the open project, if the engine has it."""
        from scriptcut.engine.audio_mastering import AUDIO_DSP_PRESETS
        choose = app.state.extensions["export_voice"]
        try:
            preset = choose(studio) if choose and studio.active is not None else None
        except Exception:
            logging.getLogger(__name__).exception("the export voice could not be read")
            return None
        return preset if preset in AUDIO_DSP_PRESETS else None

    @r.get("/export/voice")
    def voice():
        with studio.lock:
            return {"preset": chosen_voice()}

    @r.get("/export/folder")
    def save_folder():
        return export_folder.describe(studio.paths)

    @r.post("/export/folder/choose")
    def choose_folder():
        try:
            picked = folder_picker.pick("Save exports to")
            if picked:
                export_folder.choose(studio.paths, picked)
        except (folder_picker.PickerBusy, folder_picker.PickerFailed, export_folder.FolderProblem) as exc:
            raise HTTPException(409, str(exc))
        return export_folder.describe(studio.paths)

    @r.post("/export/folder/reset")
    def reset_folder():
        export_folder.reset(studio.paths)
        return export_folder.describe(studio.paths)

    @r.get("/export/settings")
    def last_settings():
        return export_folder.switches(studio.paths)

    @r.get("/export/options")
    def list_options():
        with studio.lock:
            return [dict(key=o["key"], label=o["label"], default=o["default"], available=available(o))
                    for o in app.state.extensions["export_options"]]

    def sources_now():
        """(original files, clips) of the open project."""
        clips = copy.deepcopy(studio.clip_list())
        if len(clips) == 1:
            return [Path(studio.active.video_path)], clips
        sources = [studio.media_file(c["media_id"]) for c in clips]
        if any(s is None for s in sources):
            raise HTTPException(409, "A clip of this project is missing.")
        return sources, clips

    def space_for(lossless: bool, clean: bool) -> dict:
        with studio.lock:
            if studio.active is None:
                raise HTTPException(404, "Open a project first")
            if studio.meta.get("kind") != "video":
                raise HTTPException(409, "Attach the video first")
            sources, clips = sources_now()
            edited = sum(k["end"] - k["start"] for k in studio.active.compute_keep_segments())
        need = export_space.needed_bytes(sources, edited, clips[-1]["start"] + clips[-1]["duration"], lossless, clean)
        folder = export_folder.chosen(studio.paths)
        if folder is not None and not folder.is_dir():
            return {"fits": False, "message": export_folder.missing(folder)}
        return export_space.check(folder or studio.paths.exports, need)

    @r.get("/export/space")
    def space(lossless: bool = False, clean: bool = False):
        return space_for(lossless, clean)

    @r.get("/export/current")
    def current_export():
        """The export that runs now, or the last one until it is dismissed. None when there is nothing to show."""
        job = jobs.get(current["job_id"]) if current else None
        return {**current, "job": job} if job else None

    @r.post("/export/current/dismiss")
    def dismiss():
        if not jobs.busy("export"):
            current.clear()
        return {"ok": True}

    @r.post("/export")
    def start_export(body: ExportBody):
        if body.clean_voice and not body.lossless and config.voice_cleaner(studio.paths.tools) is None:
            raise HTTPException(409, "Install Clean voice first.")
        room = space_for(body.lossless, body.clean_voice)
        if not room["fits"]:
            raise HTTPException(409, room["message"])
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
            last = {**export_folder.switches(studio.paths), "srt": body.srt}
            if not body.lossless:
                last.update(enhance=body.enhance_voice, clean=body.clean_voice)
            try:
                export_folder.remember(studio.paths, last)
            except OSError:
                pass  # the export matters more than remembering its switches
            sources, clips = sources_now()
            frame_canvas, position = studio.frame_canvas(), studio.frame_position
            shaped = bool(studio.meta.get("frame_shape")) or len(clips) > 1
            name = studio.meta.get("name") or "video"
            pid = studio.active_id
            voice_preset = chosen_voice()
            selected = [o for o in app.state.extensions["export_options"]
                        if not body.lossless and body.options.get(o["key"], o["default"]) and available(o)]
            if selected:
                captions = project_format.captions_document(model, keeps)
                captions["layout"] = studio.caption_layout()
                snapshot = copy.deepcopy(dict(
                    project_id=pid, revision=body.revision, caption_revision=studio.caption_revision,
                    captions=captions, sections=studio.sections, keep_segments=keeps, name=name,
                    canvas=dict(width=model.width, height=model.height, fps=model.fps)))

        stem = files.safe_name(name + ".mp4")[:-4]
        try:
            folder = export_folder.for_export(studio.paths, stem)
        except export_folder.FolderProblem as exc:
            raise HTTPException(409, str(exc))

        def run(report):
            from scriptcut.engine import encoders, framing, lossless_master
            from scriptcut.engine.video_assembler import assemble_first_cut
            report(0.02, "Checking the video" if body.lossless else "Choosing the video encoder")
            source, several = sources[0], len(sources) > 1
            offsets, lengths = [c["start"] for c in clips], [c["duration"] for c in clips]
            if several:
                real = offsets[-1] + lengths[-1]
            else:
                info = files.probe(source)
                real = info["duration"]
                if shaped:  # the file knows best how large its picture is
                    clips[0].update(width=info["width"], height=info["height"])
            cut_list = clamp_keeps(keeps, real) if real else keeps
            if not cut_list:
                raise JobError("Everything is cut. Bring some words back first.")
            enc = None
            if not body.lossless:
                try:
                    enc = encoders.pick("ffmpeg", "hevc")
                except RuntimeError:
                    raise JobError("No working video encoder was found. Re-run the setup screen.")
            version = _next_version(folder, stem)
            out = folder / (f"{stem}_v{version}_lossless.mkv" if body.lossless else f"{stem}_v{version}.mp4")
            work = folder / f".{stem}_v{version}.part{out.suffix}"
            steps = {"audio_mastering": "Enhancing your voice", "slicing": "Cutting the video",
                     "audio_mux": "Joining the sound", "final_mux": "Saving the file"}

            def progress(pct, stage, _detail):
                report(pct / 100.0 * (0.60 if selected else 0.97), steps.get(stage))
            extra = {}
            if body.clean_voice:
                extra["audio_preset"] = "voice_df"
            elif body.enhance_voice and voice_preset and voice_preset != "voice_df":  # Clean voice has its own switch
                extra["audio_preset"] = voice_preset
            if several:
                extra.update(sources=[str(s) for s in sources], clip_offsets=offsets, clip_lengths=lengths)
            if shaped:
                extra["clip_filters"] = framing.export_filters(clips, frame_canvas, position)
            try:
                if body.lossless:
                    report(0.04, "Writing the lossless master")
                    pieces = lossless_master.clip_pieces(cut_list, offsets, [real] if not several else lengths)
                    lossless_master.render(sources, pieces, work, folder, lambda f: report(0.04 + 0.93 * f))
                    res = {"encoder": "ffv1"}
                else:
                    res = assemble_first_cut(str(source), str(work), cut_list,
                                             enhance_audio=body.enhance_voice or body.clean_voice,
                                             progress_callback=progress, encoder=enc, **extra)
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
            rel = made_here[export_id] = saved_as(out)
            with studio.lock:
                held = studio.meta if studio.active_id == pid else (studio._read_meta(pid) or {})
                studio.set_project_meta(pid, exports={**(held.get("exports") or {}), export_id: rel})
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
                    extra_rel = saved_as(path)
                    with studio.lock:
                        made_here[extra_id] = extra_rel
                        held = studio.meta if studio.active_id == pid else (studio._read_meta(pid) or {})
                        studio.set_project_meta(pid, exports={**(held.get("exports") or {}), extra_id: extra_rel})
                    outputs.append(dict(key=key, export_id=extra_id, filename=path.name))
                except JobError as exc:
                    errors.append(dict(key=key, message=str(exc)))
                except Exception:
                    errors.append(dict(key=key, message="The extra export failed. Your cut is saved."))
            info = files.probe(out)
            return {"outputs": outputs, "option_errors": errors,
                    "export_id": export_id, "filename": out.name, "duration": round(info["duration"], 3),
                    "encoder": res.get("encoder") or enc.name, "lossless": body.lossless, "has_srt": srt_text is not None}

        job_id = jobs.start_exclusive("export", run)
        if job_id is None:
            raise HTTPException(409, "An export is already running")
        current.clear()
        current.update(job_id=job_id, project_id=pid, name=name)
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
