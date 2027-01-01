"""First-run setup: find, download, check and install FFmpeg and the Whisper model.

Downloads resume after a dropped connection (HTTP Range), every file is checked against its
pinned SHA-256, and the next mirror is tried when a server refuses. Files are unpacked into a
side folder and only swapped into place once they have been checked, so a half-finished setup
never looks installed.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from functools import lru_cache
from http.client import HTTPException
from pathlib import Path
from typing import Callable, Optional

from scriptcut import __version__, config

MIN_FREE_BYTES = 3 * 1024 ** 3
GIB = 1024 ** 3
COMPONENTS = ("ffmpeg", "model", "voice")
CHUNK = 1024 * 1024
RETRIES_PER_MIRROR = 4
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

Progress = Callable[..., None]


class SetupError(Exception):
    """Shown to the user as written."""


def load_manifest() -> dict:
    return config.load_setup_manifest()


# ---- checks (module-level so tests can replace them) -------------------------------------------

def disk_free_bytes(path: Path) -> int:
    probe = Path(path)
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    return shutil.disk_usage(probe).free


def ffmpeg_on_path() -> Optional[str]:
    return shutil.which("ffmpeg")


def verify_ffmpeg(exe: str) -> Optional[str]:
    """Run `ffmpeg -version`; return the version text, or None if it does not run."""
    try:
        out = subprocess.run([str(exe), "-hide_banner", "-version"], capture_output=True, text=True,
                             timeout=30, creationflags=_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0 or not out.stdout.startswith("ffmpeg version"):
        return None
    return out.stdout.split()[2]


def verify_model(folder: Path) -> bool:
    """Load the model and transcribe two seconds of silence."""
    try:
        import numpy as np
        from faster_whisper import WhisperModel
        model = WhisperModel(str(folder), device="cpu", compute_type="int8")
        segments, _ = model.transcribe(np.zeros(32000, dtype=np.float32), language="en", vad_filter=False)
        list(segments)
        return True
    except Exception:
        return False


def verify_voice(exe: Path) -> bool:
    try:
        return subprocess.run([str(exe), "--version"], capture_output=True, timeout=30,
                              creationflags=_NO_WINDOW).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@lru_cache(maxsize=1)
def gpu_info() -> dict:
    try:
        import ctranslate2
        available = ctranslate2.get_cuda_device_count() > 0
    except Exception:
        available = False
    name, vram_gb = None, None
    if available:
        try:
            out = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, check=True, timeout=10, creationflags=_NO_WINDOW,
            )
            gpu_name, memory_mib = out.stdout.splitlines()[0].rsplit(",", 1)
            vram_gb = float(memory_mib) / 1024
            name = gpu_name.strip()
        except (OSError, subprocess.SubprocessError, IndexError, ValueError):
            pass
    return {"available": available, "name": name, "vram_gb": vram_gb}


# ---- locations ---------------------------------------------------------------------------------

def _exe(name: str) -> str:
    return name + (".exe" if os.name == "nt" else "")


def app_ffmpeg(paths: config.Paths) -> Path:
    return paths.tools / "ffmpeg" / "bin" / _exe("ffmpeg")


def _drive(path: Path) -> str:
    drive = os.path.splitdrive(str(Path(path).resolve()))[0]
    return drive or str(path)


# ---- status ------------------------------------------------------------------------------------

def _ffmpeg_status(paths: config.Paths) -> dict:
    own = app_ffmpeg(paths)
    if own.is_file():
        version = verify_ffmpeg(str(own))
        if version:
            return {"ok": True, "source": "app", "version": version}
    found = ffmpeg_on_path()
    if found and Path(found).resolve() != own.resolve():
        version = verify_ffmpeg(found)
        if version:
            return {"ok": True, "source": "path", "version": version}
    return {"ok": False, "source": None, "version": None}


def _model_size(spec: dict) -> int:
    return sum(entry["size"] for entry in spec["files"])


def status(paths: Optional[config.Paths] = None, manifest: Optional[dict] = None) -> dict:
    paths = paths or config.paths()
    manifest = manifest or load_manifest()
    ffmpeg = _ffmpeg_status(paths)
    catalog = manifest["models"]
    installed = config.installed_models(paths.models, catalog)
    preferred, device = config.read_model_settings(paths.models)
    active = config.active_model(catalog, installed, preferred)
    gpu = gpu_info()
    memory = gpu["vram_gb"] if gpu["available"] else None
    models = []
    for model_id, spec in catalog.items():
        models.append({
            "id": model_id, "label": spec["label"], "note": spec["note"], "languages": spec["languages"],
            "size": _model_size(spec), "vram_gb": spec["vram_gb"], "default": spec["default"],
            "installed": model_id in installed, "active": model_id == active,
            "fits_gpu": memory >= spec["vram_gb"] if memory is not None else None,
        })
    model = {"ok": bool(installed) or config.model_override() is not None,
             "size": _model_size(catalog[config.default_model(catalog)])}
    return {
        "ffmpeg": ffmpeg,
        "voice": {"ok": config.voice_cleaner(paths.tools) is not None,
                  "size": sum(f["size"] for f in manifest.get("voice", {}).get("files", []))},
        "model": model,
        "models": models,
        "active_model": active,
        "wanted_model": preferred if preferred not in installed else None,  # used before, not on this PC now
        "device": device,
        "gpu": gpu,
        "disk_free_gb": round(disk_free_bytes(paths.models) / GIB, 1),
        "ready": bool(ffmpeg["ok"] and model["ok"]),
    }


def set_active(paths: config.Paths, catalog: dict, model_id: str, device: str) -> None:
    if model_id not in config.installed_models(paths.models, catalog):
        raise SetupError("Choose an installed speech model.")
    if device == "gpu" and not gpu_info()["available"]:
        raise SetupError("No supported GPU was found.")
    config.write_model_settings(paths.models, model_id, device)


def remove_model(paths: config.Paths, catalog: dict, model_id: str) -> None:
    installed = config.installed_models(paths.models, catalog)
    preferred, _ = config.read_model_settings(paths.models)
    if model_id not in installed:
        raise SetupError("Choose an installed speech model.")
    if len(installed) == 1:
        raise SetupError("Keep at least one speech model installed.")
    if model_id == config.active_model(catalog, installed, preferred):
        raise SetupError("Choose another active speech model before removing this one.")
    folder = installed[model_id]
    # Rename out of the catalog first, so a partial deletion never looks installed.
    removed = folder.with_name(folder.name + ".removed")
    _remove(removed)
    folder.rename(removed)
    _remove(removed)


# ---- download ----------------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def _fetch(url: str, part: Path, size: int, on_bytes: Callable[[int], None]) -> None:
    """One attempt: append to `part` from where it stopped. Raises on HTTP / network errors."""
    have = part.stat().st_size if part.exists() else 0
    headers = {"User-Agent": f"ScriptCut/{__version__}"}
    if have:
        headers["Range"] = f"bytes={have}-"
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as resp:
        mode = "ab"
        if have and resp.status != 206:  # server ignored the Range: start again
            mode, have = "wb", 0
        on_bytes(have)
        with open(part, mode) as out:
            while have < size:
                block = resp.read(CHUNK)
                if not block:
                    break
                out.write(block)
                have += len(block)
                on_bytes(have)


def download(entry: dict, part: Path, on_bytes: Callable[[int], None]) -> Path:
    """Download one manifest file to `part` (resuming), check its hash, return the path."""
    part.parent.mkdir(parents=True, exist_ok=True)
    size, name = int(entry["size"]), entry["name"]
    for url in entry["urls"]:
        for _ in range(RETRIES_PER_MIRROR):
            have = part.stat().st_size if part.exists() else 0
            if have > size:
                part.unlink()
            if have == size:
                break
            try:
                _fetch(url, part, size, on_bytes)
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and part.exists():  # our partial file is not what the server has
                    part.unlink()
                    continue
                break  # this mirror refuses: try the next one
            except (urllib.error.URLError, HTTPException, OSError, TimeoutError):
                continue  # dropped connection: resume from where it stopped
        if part.exists() and part.stat().st_size == size:
            if _sha256(part) != entry["sha256"].lower():
                part.unlink()
                raise SetupError("Download was damaged, please retry.")
            return part
    raise SetupError(f"Could not download {name}. Check your internet connection, then press Retry.")


# ---- install -----------------------------------------------------------------------------------

def _check_space(target: Path, required: int = MIN_FREE_BYTES) -> None:
    if disk_free_bytes(target) < required:
        raise SetupError(f"Not enough free space on drive {_drive(target)}. ScriptCut needs at least "
                         f"{required / GIB:.3g} GB free. Free up some space, then press Retry.")


def _remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    elif path.exists():
        path.unlink()


def _swap_in(new: Path, final: Path) -> None:
    old = final.with_name(final.name + ".old")
    _remove(old)
    if final.exists():
        final.rename(old)
    try:
        new.rename(final)
    except OSError:
        if old.exists():
            old.rename(final)
        raise
    _remove(old)


def _byte_reporter(progress: Progress, files, step: str, start: float, span: float):
    total = sum(int(f["size"]) for f in files) or 1

    def for_file(index: int):
        base = sum(int(f["size"]) for f in files[:index])

        def on_bytes(have: int):
            progress(start + span * min(1.0, (base + have) / total), step)
        return on_bytes
    return for_file


def _install_ffmpeg(paths: config.Paths, spec: dict, progress: Progress) -> None:
    tools_dir = paths.tools
    downloads = tools_dir / "downloads"
    entry = spec["files"][0]
    try:
        archive = download(entry, downloads / (entry["name"] + ".part"),
                           _byte_reporter(progress, spec["files"], "Downloading FFmpeg", 0.0, 0.85)(0))
        progress(0.87, "Unpacking FFmpeg")
        new = tools_dir / "ffmpeg.new"
        _remove(new)
        with tempfile.TemporaryDirectory(dir=tools_dir, prefix="unpack_") as tmp:
            with zipfile.ZipFile(archive) as z:
                z.extractall(tmp)
            found = next((p for p in Path(tmp).rglob(_exe("ffmpeg")) if p.parent.name == "bin"), None)
            if found is None:
                raise SetupError("The FFmpeg download did not contain FFmpeg. Please retry.")
            Path(found.parent.parent).rename(new)
        progress(0.95, "Checking FFmpeg works")
        if not verify_ffmpeg(str(new / "bin" / _exe("ffmpeg"))):
            _remove(new)
            raise SetupError("FFmpeg was downloaded but does not start on this PC. Please retry.")
        _swap_in(new, tools_dir / "ffmpeg")
    except zipfile.BadZipFile:
        raise SetupError("Download was damaged, please retry.")
    finally:
        _remove(downloads)


def _install_voice(paths: config.Paths, spec: dict, progress: Progress) -> None:
    entry = spec["files"][0]
    new = paths.tools / "deepfilter.new"
    _remove(new)
    part = download(entry, new / "deep-filter.part",
                    _byte_reporter(progress, spec["files"], "Downloading Clean voice", 0.0, 0.9)(0))
    exe = part.rename(new / "deep-filter.exe")
    progress(0.95, "Checking Clean voice works")
    if not verify_voice(exe):
        _remove(new)
        raise SetupError("Clean voice was downloaded but does not start on this PC. Please retry.")
    _swap_in(new, paths.tools / "deepfilter")


def _install_model(paths: config.Paths, spec: dict, progress: Progress) -> None:
    final = paths.models / spec["folder"]
    partial = final.with_name(final.name + ".partial")
    files = spec["files"]
    label = spec["label"].removesuffix(" (recommended)")
    reporter = _byte_reporter(progress, files, f"Downloading {label}", 0.0, 0.9)
    for index, entry in enumerate(files):
        target = partial / entry["name"]
        if target.is_file() and target.stat().st_size == int(entry["size"]):
            continue  # finished in an earlier run
        part = download(entry, partial / (entry["name"] + ".part"), reporter(index))
        part.replace(target)
    progress(0.93, f"Checking {label} works")
    if not verify_model(partial):
        _remove(partial)
        raise SetupError("The speech model was downloaded but does not load. Please retry.")
    _swap_in(partial, final)


def install(component: str, progress: Progress, paths: Optional[config.Paths] = None,
            manifest: Optional[dict] = None, *, model_id: Optional[str] = None) -> dict:
    """Install one component. `progress(fraction, step)` is called as it goes."""
    if component not in COMPONENTS:
        raise ValueError(f"unknown component {component!r}")
    paths = paths or config.paths()
    manifest = manifest or load_manifest()
    if component == "ffmpeg":
        current = _ffmpeg_status(paths)
        if current["ok"]:
            progress(1.0, "FFmpeg is already installed")
            return current
        _check_space(paths.tools)
        _install_ffmpeg(paths, manifest["ffmpeg"], progress)
        return _ffmpeg_status(paths)
    if component == "voice":
        if config.voice_cleaner(paths.tools) is None:
            _check_space(paths.tools, GIB // 4)
            _install_voice(paths, manifest["voice"], progress)
        progress(1.0, "Clean voice is installed")
        return {"ok": True}
    catalog = manifest["models"]
    model_id = model_id if model_id is not None else config.default_model(catalog)
    spec = catalog[model_id]
    installed = config.installed_models(paths.models, catalog)
    if model_id in installed:
        progress(1.0, f"{spec['label']} is already installed")
        return {"ok": True}
    preferred, device = config.read_model_settings(paths.models)
    active = config.active_model(catalog, installed, preferred)
    _check_space(paths.models, _model_size(spec) + GIB)
    _install_model(paths, spec, progress)
    desired = active or model_id
    if desired != preferred:
        config.write_model_settings(paths.models, desired, device)
    return {"ok": True}
