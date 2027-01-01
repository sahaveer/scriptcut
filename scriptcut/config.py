r"""Every path ScriptCut uses comes from here.

Defaults (Windows):
  Documents\ScriptCut\{projects,media,exports,temp}   - the user's own work. When Windows does not let
                                                        ScriptCut write there: %USERPROFILE%\ScriptCut\...
  %LOCALAPPDATA%\ScriptCut\{tools,models,runtime,extensions}    - downloaded tools, models and add-ons

Each folder can be overridden with SCRIPTCUT_<NAME>_DIR (e.g. SCRIPTCUT_PROJECTS_DIR).
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import sys
import tempfile
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Optional

MODEL_NAME = "faster-whisper-large-v3-turbo"
MODEL_REPO = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"
SETUP_MANIFEST = Path(__file__).resolve().parent / "setup" / "manifest.json"


class ToolMissing(RuntimeError):
    """A required external tool (FFmpeg / FFprobe) could not be found."""


@dataclass(frozen=True)
class Paths:
    projects: Path
    media: Path
    exports: Path
    temp: Path
    tools: Path
    models: Path
    runtime: Path
    extensions: Path

    def ensure(self) -> "Paths":
        for f in fields(self):
            getattr(self, f.name).mkdir(parents=True, exist_ok=True)
        return self


def _home() -> Path:
    return Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or Path.home())


def _known_documents() -> Optional[Path]:
    """Windows 'Documents' known folder (follows OneDrive redirection)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        from uuid import UUID

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        u = UUID("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}")  # FOLDERID_Documents
        guid = GUID(u.fields[0], u.fields[1], u.fields[2], (ctypes.c_ubyte * 8)(*u.bytes[8:]))
        out = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0:
            return None
        value = out.value
        ctypes.windll.ole32.CoTaskMemFree(out)
        return Path(value) if value else None
    except Exception:
        return None


def _documents() -> Path:
    home = _home()
    known = _known_documents()
    if known is not None:
        try:
            known.relative_to(home)  # only trust it for the current profile
            return known
        except ValueError:
            pass
    return home / "Documents"


def _local_appdata() -> Path:
    value = os.environ.get("LOCALAPPDATA")
    return Path(value) if value else _home() / "AppData" / "Local"


WORK_FOLDERS = ("projects", "media", "exports", "temp")


class WorkFolderBlocked(RuntimeError):
    """Windows stops ScriptCut from writing to the folder that holds the user's projects."""


def _moved_work_folder() -> Path:
    return _home() / "ScriptCut"


def _work_folder() -> Path:
    moved = _moved_work_folder()
    return moved if (moved / "projects").is_dir() else _documents() / "ScriptCut"


def prepare_work_folder() -> Optional[Path]:
    """Check that the work folder can be written. Returns the new folder when it had to move.

    Windows Security can protect Documents from apps it does not know (Controlled folder access)."""
    if all(os.environ.get(f"SCRIPTCUT_{name.upper()}_DIR") for name in WORK_FOLDERS):
        return None
    folder = _work_folder()
    projects = folder / "projects"
    try:
        projects.mkdir(parents=True, exist_ok=True)
        # Not tempfile: on Windows it repeats a refused write thousands of times.
        probe = projects / ".scriptcut-write-test"
        probe.write_bytes(b"")
        probe.unlink()
        return None
    except OSError as exc:
        moved = _moved_work_folder()
        if folder == moved:
            raise
        try:
            has_projects = any(projects.iterdir())
        except OSError:
            has_projects = False
        if has_projects:
            raise WorkFolderBlocked(
                f"Windows does not let ScriptCut save to {folder}, where your projects are. In Windows Security, open "
                "Virus & threat protection > Ransomware protection > Allow an app through Controlled folder access, "
                f"and add {sys.executable}. Then start ScriptCut again.") from exc
        (moved / "projects").mkdir(parents=True, exist_ok=True)
        return moved


def paths() -> Paths:
    docs = _work_folder()
    local = _local_appdata() / "ScriptCut"
    defaults = {
        "projects": docs / "projects",
        "media": docs / "media",
        "exports": docs / "exports",
        "temp": docs / "temp",
        "tools": local / "tools",
        "models": local / "models",
        "runtime": local / "runtime",
        "extensions": local / "extensions",
    }
    resolved = {}
    for name, default in defaults.items():
        override = os.environ.get(f"SCRIPTCUT_{name.upper()}_DIR")
        resolved[name] = Path(override) if override else default
    return Paths(**resolved)


def _tool(name: str) -> str:
    exe = name + (".exe" if os.name == "nt" else "")
    tools = paths().tools
    for candidate in (tools / "ffmpeg" / "bin" / exe, tools / "ffmpeg" / exe, tools / exe):
        if candidate.is_file():
            return str(candidate)
    found = shutil.which(name)
    if found:
        return found
    raise ToolMissing(f"{name} was not found. Open ScriptCut and finish the setup screen.")


def ffmpeg() -> str:
    return _tool("ffmpeg")


def ffprobe() -> str:
    return _tool("ffprobe")


def voice_cleaner(tools: Optional[Path] = None) -> Optional[Path]:
    """The Clean voice tool (DeepFilterNet): ScriptCut's own, else the same release already on this PC's PATH.

    None means the user has to install it."""
    exe = (tools or paths().tools) / "deepfilter" / "deep-filter.exe"
    if exe.is_file():
        return exe
    for release in load_setup_manifest().get("voice", {}).get("files", []):
        for name in ("deep-filter", release["name"]):
            found = shutil.which(name)
            if found and Path(found).stat().st_size == release["size"]:
                return Path(found)
    return None


def ffmpeg_or_name() -> str:
    """Resolved FFmpeg path, or plain 'ffmpeg' so callers fail with a normal subprocess error."""
    try:
        return ffmpeg()
    except ToolMissing:
        return "ffmpeg"


def ffprobe_or_name() -> str:
    try:
        return ffprobe()
    except ToolMissing:
        return "ffprobe"


def load_setup_manifest() -> dict:
    return json.loads(SETUP_MANIFEST.read_text(encoding="utf-8"))


def read_model_settings(models_dir: Path) -> tuple[Optional[str], str]:
    try:
        settings = json.loads((models_dir / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, "cpu"
    if isinstance(settings, dict):
        model, device = settings.get("model"), settings.get("device")
        if isinstance(model, str) and device in ("cpu", "gpu") and model in load_setup_manifest()["models"]:
            return model, device
    return None, "cpu"


def write_model_settings(models_dir: Path, model: str, device: str) -> None:
    models_dir.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=models_dir, delete=False)
    temp_path = Path(tmp.name)
    try:
        with tmp:
            json.dump({"model": model, "device": device}, tmp)
        temp_path.replace(models_dir / "settings.json")
    finally:
        temp_path.unlink(missing_ok=True)


def model_complete(folder: Path, files: list) -> bool:
    try:
        for entry in files:
            info = (folder / entry["name"]).stat()
            if not stat.S_ISREG(info.st_mode) or info.st_size != entry["size"]:
                return False
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def installed_models(models_dir: Path, catalog: dict) -> dict[str, Path]:
    installed = {}
    for model_id, spec in catalog.items():
        folder = models_dir / spec["folder"]
        if model_complete(folder, spec["files"]):
            installed[model_id] = folder
    return installed


def default_model(catalog: dict) -> str:
    return next(model_id for model_id, spec in catalog.items() if spec["default"])


def active_model(catalog: dict, installed: dict, preferred: Optional[str]) -> Optional[str]:
    if preferred in installed:
        return preferred
    default = default_model(catalog)
    return default if default in installed else next(iter(installed), None)


def model_override() -> Optional[Path]:
    override = os.environ.get("SCRIPTCUT_MODEL")
    if override and (Path(override) / "model.bin").is_file():
        return Path(override)
    return None


def model_dir(models_dir: Optional[Path] = None) -> Optional[Path]:
    """Resolve the override or the selected complete model folder."""
    override = model_override()
    if override is not None:
        return override
    models_dir = models_dir or paths().models
    catalog = load_setup_manifest()["models"]
    installed = installed_models(models_dir, catalog)
    preferred, _ = read_model_settings(models_dir)
    return installed.get(active_model(catalog, installed, preferred))
