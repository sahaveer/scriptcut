"""Uploads (chunked, resumable), transcription into a new project, attach video, media streaming."""
from __future__ import annotations

import copy
import json
import logging
import math
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from scriptcut import config, project_format
from scriptcut.server import clips, encode, files
from scriptcut.server.jobs import JobError, Jobs
from scriptcut.server.routes_projects import check_id, studio_call
from scriptcut.server.state import Studio, valid_id

MAX_UPLOAD = 20 * 1024 ** 3
MAX_CHUNK = 8 * 1024 * 1024
ASPECT_CANVAS = {"9:16": (1080, 1920), "16:9": (1920, 1080), "1:1": (1080, 1080)}

_transcriber = None
_transcriber_models_dir = None
_transcriber_lock = threading.Lock()
model_jobs_lock = threading.Lock()


log = logging.getLogger(__name__)


def transcriber(models_dir: Path | None = None):
    global _transcriber, _transcriber_models_dir
    models_dir = models_dir or config.paths().models
    with _transcriber_lock:
        if _transcriber is None or _transcriber_models_dir != models_dir:
            from scriptcut.engine.transcriber import AudioTranscriber
            _transcriber = AudioTranscriber(models_dir=models_dir)
            _transcriber_models_dir = models_dir
        return _transcriber


def reset_transcriber() -> None:
    global _transcriber
    with _transcriber_lock:
        _transcriber = None


WINDOW = 30.0      # seconds of sound the speech model hears at a time. It reports only after each window
_pace = 0.5        # seconds of work for one second of sound: a guess until this PC has done a window


def listen(studio: Studio, path: Path, duration: float, report) -> Dict[str, Any]:
    """Speech to words. report(0..1) also moves inside a window, so the page never looks stuck."""
    global _pace
    started = time.monotonic()
    heard = {"part": 0.0, "at": started}
    finished = threading.Event()

    def progress(part: float) -> None:
        global _pace
        now = time.monotonic()
        seconds = (part - heard["part"]) * duration
        if seconds > WINDOW / 2:
            _pace = min(20.0, max(0.02, (now - heard["at"]) / seconds))
        heard.update(part=max(part, heard["part"]), at=now)
        report(heard["part"])

    def tick() -> None:
        while not finished.wait(0.5):
            part, at = heard["part"], heard["at"]
            window = min(WINDOW, max(0.0, (1 - part) * duration))
            if duration > 0 and window:
                inside = 1 - math.exp(-(time.monotonic() - at) / max(1.0, _pace * window))
                report(part + window / duration * 0.95 * inside)

    ticker = threading.Thread(target=tick, daemon=True)
    ticker.start()
    try:
        return transcriber(studio.paths.models).transcribe(str(path), progress=progress)
    finally:
        finished.set()
        ticker.join()


class UploadStart(BaseModel):
    filename: str = Field(max_length=255)
    size: int


class FinishBody(BaseModel):
    aspect: Optional[Literal["9:16", "16:9", "1:1"]] = None
    more: bool = False  # further recordings follow, so make a preview that the next one can be joined to


class AssetBody(BaseModel):
    revision: str = Field(max_length=64)
    kind: str = Field(max_length=16)


# ---------------------------------------------------------------- helpers
def _uploads_dir(studio: Studio) -> Path:
    d = studio.paths.temp / "uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _upload_info(studio: Studio, upload_id: str) -> Dict[str, Any]:
    check_id(upload_id)
    info_file = _uploads_dir(studio) / upload_id / "info.json"
    try:
        return json.loads(info_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(404, "This upload has expired. Choose the file again.")


def _save_info(studio: Studio, info: Dict[str, Any]) -> None:
    (_uploads_dir(studio) / info["id"] / "info.json").write_text(json.dumps(info), encoding="utf-8")


def _take_upload(studio: Studio, upload_id: str) -> tuple[str, Path, Dict[str, Any]]:
    """Move a completed upload into media/<media_id>/<safe name>. Returns (media_id, path, info)."""
    info = _upload_info(studio, upload_id)
    folder = _uploads_dir(studio) / upload_id
    data = folder / "data.part"
    if not data.is_file() or data.stat().st_size != info["size"]:
        raise HTTPException(409, "The upload is not complete. Choose the file again.")
    media_id = studio.new_id()
    target_dir = studio.paths.media / media_id
    target_dir.mkdir(parents=True)
    target = target_dir / info["safe_name"]
    shutil.move(str(data), str(target))
    shutil.rmtree(folder, ignore_errors=True)
    return media_id, target, info


def suggestions_for(model) -> List[Dict[str, Any]]:
    """Repeated takes / false starts as cards to accept. Never cuts anything."""
    from scriptcut.engine.retake_detector import detect_retakes
    by_id = {w["id"]: w for w in model.words}
    groups: List[List[int]] = []
    for item in detect_retakes(model.words).get("retakes", []):
        ids = [i for i in item.get("word_ids", []) if i in by_id]
        if ids and item.get("type") in ("abandoned_prefix", "ngram_repeat"):
            groups.append(ids)
    for item in model.detect_repeated_takes():
        ids = [i for i in item.get("word_ids", []) if i in by_id]
        if ids and not any(set(ids) & set(g) for g in groups):
            groups.append(ids)
    out = []
    for n, ids in enumerate(sorted(groups, key=lambda g: by_id[g[0]]["start"]), start=1):
        words = [by_id[i] for i in ids]
        start, end = words[0]["start"], words[-1]["end"]
        out.append({
            "id": f"s{n}", "kind": "repeated_take", "word_ids": ids,
            "text": " ".join(w["word"] for w in words), "start": start, "end": end,
            "reason": "You said this again right after. Keep the better take.",
        })
    return out


def _canvas_meta(aspect: str, duration: float) -> Dict[str, Any]:
    w, h = ASPECT_CANVAS[aspect]
    return {"width": w, "height": h, "fps": 30.0, "duration": duration}


def _aspect_of(info) -> str:
    w, h = info["width"], info["height"]
    return "9:16" if h > w else ("1:1" if w == h else "16:9")


def make_proxy(studio: Studio, src: Path, info: Dict[str, Any], report=lambda f: None) -> Optional[str]:
    """Browser-friendly H.264 preview (long side 1280). Returns the proxy media id, or None if it
    could not be made (the project then plays the original file, which some browsers can't show)."""
    try:
        return _make_proxy(studio, src, info, report)
    except Exception:
        log.warning("Preview build failed", exc_info=True)
        return None


def _make_proxy(studio: Studio, src: Path, info: Dict[str, Any], report) -> Optional[str]:
    from scriptcut.engine import encoders
    enc = encoders.pick("ffmpeg", "h264")
    proxy_id = studio.new_id()
    folder = studio.paths.media / proxy_id
    folder.mkdir(parents=True)
    out = folder / "preview.mp4"
    scale = "scale=-2:1280" if info["height"] >= info["width"] else "scale=1280:-2"
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vf", scale + ",format=yuv420p",
           *enc.args, "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2", "-movflags", "+faststart",
           str(out.with_suffix(".part.mp4"))]
    try:
        encode.run(cmd, float(info.get("duration") or 0), report)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    out.with_suffix(".part.mp4").replace(out)
    return proxy_id


def cleanup_on_start(studio: Studio) -> None:
    """Remove leftovers of a run that was killed mid-job: chunks, orphan media, half-written projects."""
    shutil.rmtree(studio.paths.temp / "uploads", ignore_errors=True)
    shutil.rmtree(studio.paths.temp / "work", ignore_errors=True)
    referenced = set()
    metas = []
    for meta_file in studio.paths.projects.glob("*.json"):  # previous format, not migrated yet
        try:
            metas.append(json.loads(meta_file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    unreadable = False
    with studio.lock:
        for project_file in studio.paths.projects.glob("*" + project_format.SUFFIX):
            try:
                doc = project_format.read_document(project_file)
            except (OSError, ValueError):
                unreadable = True  # its media ids are unknown: keep every media folder this time
                continue
            metas.append(project_format.flat_meta(doc))
            referenced.update(project_format.asset_media_ids(doc))
    for meta in metas:
        if isinstance(meta, dict):
            referenced.update(x for x in (meta.get("media_id"), meta.get("proxy_id"), *(meta.get("old_media") or []))
                              if x)
    trash = studio.paths.temp / "trash" / "orphans"
    for folder in studio.paths.media.iterdir() if studio.paths.media.is_dir() and not unreadable else []:
        if folder.is_dir() and valid_id(folder.name) and folder.name not in referenced:
            trash.mkdir(parents=True, exist_ok=True)
            shutil.move(str(folder), str(trash / folder.name))
    # Previous-format .drift files are never touched, even without their .json.
    for tmp in studio.paths.projects.glob("*.tmp"):
        tmp.unlink(missing_ok=True)


# ---------------------------------------------------------------- routes
def build(app: FastAPI) -> APIRouter:
    studio: Studio = app.state.studio
    if not hasattr(app.state, "jobs"):
        app.state.jobs = Jobs()
    jobs: Jobs = app.state.jobs
    cleanup_on_start(studio)
    joinable: Dict[str, Dict[str, Any]] = {}  # previews of this run that another clip can be joined to, by id
    r = APIRouter(prefix="/api")

    @r.get("/jobs/{job_id:path}")
    def get_job(job_id: str):
        check_id(job_id)
        job = jobs.get(job_id)
        if not job:
            raise HTTPException(404, "Not found")
        return job

    @r.post("/uploads")
    def start_upload(body: UploadStart):
        problem = files.check_filename(body.filename)
        if problem:
            raise HTTPException(422, problem)
        if body.size <= 0 or body.size > MAX_UPLOAD:
            raise HTTPException(422, "Files up to 20 GB can be added.")
        upload_id = studio.new_id()
        (_uploads_dir(studio) / upload_id).mkdir()
        _save_info(studio, {"id": upload_id, "filename": body.filename, "safe_name": files.safe_name(body.filename),
                            "size": body.size, "chunks": []})
        return {"upload_id": upload_id, "chunk_size": MAX_CHUNK}

    @r.put("/uploads/{upload_id:path}/{index}")
    async def put_chunk(upload_id: str, index: int, request: Request):
        jobs.uploading()
        info = _upload_info(studio, upload_id)
        chunks: List[int] = info["chunks"]
        if index > len(chunks) or index < 0:
            raise HTTPException(409, "A part of the upload is missing. Retrying.")
        body = bytearray()
        async for piece in request.stream():
            body.extend(piece)
            if len(body) > MAX_CHUNK:
                raise HTTPException(413, "Upload part too large.")
        offset = sum(chunks[:index])
        if not body or offset + len(body) > info["size"]:
            raise HTTPException(413, "Upload part too large.")
        data = _uploads_dir(studio) / upload_id / "data.part"
        with data.open("r+b" if data.exists() else "wb") as f:
            f.truncate(offset)  # resend of a part replaces it (resumable)
            f.seek(offset)
            f.write(body)
        info["chunks"] = chunks[:index] + [len(body)]
        _save_info(studio, info)
        return {"received": offset + len(body)}

    @r.post("/uploads/{upload_id:path}/finish")
    def finish_upload(upload_id: str, body: FinishBody):
        if not files.is_source_media(_upload_info(studio, upload_id)["filename"]):
            raise HTTPException(422, "Choose a video or audio file to start a project.")

        def run(report):
            report(0.02, "Preparing audio")
            try:
                meta = files.probe(path)
            except ValueError:
                raise JobError("This file can't be opened. Try exporting it again as MP4 or MP3.")
            if not meta["has_audio"]:
                raise JobError("This video has no sound track")
            if kind == "video" and not meta["has_video"]:
                kind_here = "audio"
            else:
                kind_here = kind
            if kind_here == "video":
                aspect = _aspect_of(meta)
                metadata = {k: meta[k] for k in ("width", "height", "fps", "duration")}
            else:
                aspect = body.aspect or "9:16"
                metadata = _canvas_meta(aspect, meta["duration"])
            playable = kind_here != "video" or files.browser_playable(meta, path)
            seen = {"preview": 0.0}

            def preview():
                """Made while the speech is heard: the two hardly slow each other down."""
                done = lambda f: seen.update(preview=f)
                if kind_here != "video" or (playable and not body.more):
                    return None
                if not body.more:
                    return make_proxy(studio, path, meta, done)
                item = {"media_id": media_id, "start": 0.0, "duration": float(meta["duration"]),
                        "width": meta["width"], "height": meta["height"]}
                try:
                    made = clips.build_preview(studio, [item], None, done)
                except Exception:
                    log.warning("Preview build failed", exc_info=True)
                    return None
                joinable[made["preview"]] = made
                return made["preview"]

            report(0.05, "Listening to your audio")
            beside = ThreadPoolExecutor(1)
            making = beside.submit(preview)
            beside.shutdown(wait=False)
            try:
                result = listen(studio, path, float(meta["duration"]), lambda f: report(0.05 + 0.8 * f))
                if not result.get("words"):
                    raise JobError("No speech was found in this recording.")
            except Exception:
                if proxy := making.result():
                    shutil.rmtree(studio.paths.media / proxy, ignore_errors=True)
                raise
            report(0.86, "Finding pauses")

            def prepare(model):
                model.cut_silences(min_duration=0.75)
                report(0.92, "Looking for repeated takes")
                return suggestions_for(model)

            pid = created["pid"] = studio.create_project(
                name=name, media_id=media_id, media_path=path, kind=kind_here, aspect=aspect,
                words=result["words"], silences=result["silences"], metadata=metadata, prepare=prepare)
            while not making.done():
                report(0.93 + 0.06 * seen["preview"], "Preparing preview")
                time.sleep(0.2)
            if proxy := making.result():
                studio.set_project_meta(pid, proxy_id=proxy)
            report(1.0, "Done")
            return {"project_id": pid}

        created = {"pid": None}

        def guarded(report):
            try:
                return run(report)
            except Exception:
                if created["pid"] is None:  # never remove media that a saved project points at
                    shutil.rmtree(studio.paths.media / media_id, ignore_errors=True)
                raise

        with model_jobs_lock:
            if jobs.busy("setup"):
                raise HTTPException(409, "Setup is already running.")
            media_id, path, info = _take_upload(studio, upload_id)
            kind = files.kind_of(info["filename"])
            name = files.display_name(info["filename"])
            return {"job_id": jobs.start("transcribe", guarded)}

    @r.post("/projects/{project_id:path}/clips/{upload_id}")
    def add_clip(project_id: str, upload_id: str):
        """Transcribe another recording and put it at the end of the open project."""
        check_id(project_id)
        check_id(upload_id)
        name = _upload_info(studio, upload_id)["filename"]
        if not files.is_source_media(name) or files.kind_of(name) != "video":
            raise HTTPException(422, "Choose a video file (MP4 or MOV).")

        def run(report):
            report(0.02, "Preparing the clip")
            try:
                meta = files.probe(path)
            except ValueError:
                raise JobError("This file can't be opened. Try exporting it again as MP4.")
            if not meta["has_video"]:
                raise JobError("This file has no picture. Choose a video file.")
            if not meta["has_audio"]:
                raise JobError("This video has no sound track")
            item = {"media_id": media_id, "name": files.display_name(name), "start": clips.total_length(items),
                    "duration": float(meta["duration"]), "width": meta["width"], "height": meta["height"]}
            seen = {"speech": 0.0, "join": 0.0}

            def moved(**part):
                seen.update(part)
                report(0.05 + 0.6 * seen["speech"] + 0.31 * seen["join"])

            def join():
                joined = clips.build_preview(studio, items + [item], start_from, lambda f: moved(join=f))
                made.append(joined["preview"])
                return joined

            report(0.05, "Listening to your audio")
            with ThreadPoolExecutor(1) as beside:  # leaving it waits, so a failure can remove the joined preview
                joining = beside.submit(join)
                heard = listen(studio, path, float(meta["duration"]), lambda f: moved(speech=f))
                if not heard.get("words"):
                    raise JobError("No speech was found in this recording.")
                moved(speech=1.0)
                report(None, "Preparing preview")
                joined = joining.result()
            try:
                clips.append(studio, project_id, previous, joined, heard["words"], heard["silences"], suggestions_for)
            except ValueError as exc:
                raise JobError(str(exc))
            made.clear()
            return {"project_id": project_id}

        def guarded(report):
            try:
                return run(report)
            except Exception:
                for mid in [media_id, *made]:  # nothing in the project points at these yet
                    shutil.rmtree(studio.paths.media / mid, ignore_errors=True)
                raise

        with model_jobs_lock, studio.lock:
            if studio.active_id != project_id:
                raise HTTPException(404, "Open the project first.")
            if studio.meta.get("kind") != "video":
                raise HTTPException(409, "Attach the video first")
            if jobs.busy("setup"):
                raise HTTPException(409, "Setup is already running.")
            if jobs.busy("append"):
                raise HTTPException(409, "Another clip is being added. Wait for it to finish.")
            previous = copy.deepcopy(studio.meta.get("clips"))
            items = copy.deepcopy(studio.clip_list())
            start_from = previous or (joinable.get(studio.meta.get("proxy_id")) if len(items) == 1 else None)
            made: List[str] = []
            media_id, path, _ = _take_upload(studio, upload_id)
            return {"job_id": jobs.start("append", guarded)}

    @r.post("/projects/{project_id:path}/attach/{upload_id}")
    def attach_video(project_id: str, upload_id: str):
        check_id(project_id)
        check_id(upload_id)
        if studio.active_id != project_id:
            raise HTTPException(404, "Open the project first.")
        if studio.meta.get("kind") != "audio":
            raise HTTPException(409, "This project already has its video.")
        info = _upload_info(studio, upload_id)
        if not files.is_source_media(info["filename"]) or files.kind_of(info["filename"]) != "video":
            raise HTTPException(422, "Choose the video file (MP4 or MOV).")
        media_id, path, info = _take_upload(studio, upload_id)
        reference = Path(studio.active.video_path)
        expected = float(studio.active.raw_duration)

        def run(report):
            report(0.05, "Checking the video")
            try:
                meta = files.probe(path)
            except ValueError:
                raise JobError("This file can't be opened. Try exporting it again as MP4.")
            if not meta["has_video"]:
                raise JobError("This file has no picture. Choose the video file.")
            if not meta["has_audio"]:
                raise JobError("This video has no sound track")
            if abs(meta["duration"] - expected) > 0.5:
                raise JobError("This video is a different length from your audio. Choose the full recording.")
            report(0.3, "Matching the sound")
            from scriptcut.engine.audio_sync import align_two_audio_tracks
            try:
                match = align_two_audio_tracks(str(reference), str(path), max_align_sec=45.0)
            except Exception:
                raise JobError("The audio doesn't match this project")
            if float(match.get("confidence") or 0) < 0.82 or abs(float(match.get("offset_sec") or 0)) > 0.12:
                raise JobError("The audio doesn't match this project")
            metadata = {k: meta[k] for k in ("width", "height", "fps")}
            metadata["duration"] = min(float(meta["duration"]), expected)
            with studio.lock:
                if studio.active_id != project_id:
                    raise JobError("The project was closed. Open it and attach the video again.")
                studio_call(studio.replace_media, studio.revision, media_id, path, "video", metadata=metadata)
            if not files.browser_playable(meta, path):
                report(0.7, "Preparing preview")
                proxy = make_proxy(studio, path, meta, lambda f: report(0.7 + 0.29 * f))
                if proxy and studio.active_id == project_id:
                    studio.set_meta(proxy_id=proxy)
            report(1.0, "Done")
            return {"project_id": project_id}

        def guarded(report):
            try:
                return run(report)
            except Exception:
                if studio.meta.get("media_id") != media_id:
                    shutil.rmtree(studio.paths.media / media_id, ignore_errors=True)
                raise

        return {"job_id": jobs.start("attach", guarded)}

    @r.post("/projects/{project_id:path}/assets/{upload_id}")
    def add_asset(project_id: str, upload_id: str, body: AssetBody):
        check_id(project_id)
        check_id(upload_id)
        if studio.active_id != project_id:
            raise HTTPException(404, "Open the project first.")
        info = _upload_info(studio, upload_id)
        allowed = files.ASSET_EXT.get(body.kind)
        if allowed is None or Path(info["filename"]).suffix.lower() not in allowed:
            raise HTTPException(422, f"This file is not a {body.kind} that can be added.")
        if info["size"] > files.MAX_ASSET:
            raise HTTPException(413, "Files up to 2 GB can be added here.")
        with studio.lock:
            studio_call(studio._check, body.revision)  # refuse a stale page before moving the file
            media_id, _, info = _take_upload(studio, upload_id)
            try:
                project = studio_call(studio.add_asset, body.revision, media_id, body.kind, info["safe_name"])
            except Exception:
                shutil.rmtree(studio.paths.media / media_id, ignore_errors=True)
                raise
        return {"media_id": media_id, "kind": body.kind, "name": info["safe_name"], "project": project}

    @r.get("/media/{media_id:path}")
    def get_media(media_id: str):
        check_id(media_id)
        allowed = {studio.meta.get("media_id"), studio.meta.get("proxy_id"),
                   (studio.meta.get("clips") or {}).get("preview")} - {None}
        if studio.active is None:
            raise HTTPException(404, "Not found")
        path = studio.media_file(media_id) if media_id in allowed else studio.asset_file(media_id)
        if path is None:
            raise HTTPException(404, "Not found")
        return FileResponse(path, headers={"cache-control": "no-store"})

    return r
