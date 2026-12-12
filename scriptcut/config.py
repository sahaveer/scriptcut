r"""Every path ScriptCut uses comes from here.

Defaults (Windows):
  Documents\ScriptCut\{projects,media,exports,temp}   - the user's own work
  %LOCALAPPDATA%\ScriptCut\{tools,models,runtime}    - downloaded tools and models

Each folder can be overridden with SCRIPTCUT_<NAME>_DIR (e.g. SCRIPTCUT_PROJECTS_DIR).
"""
from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Optional

MODEL_NAME = "faster-whisper-large-v3-turbo"
MODEL_REPO = "mobiuslabsgmbh/faster-whisper-large-v3-turbo"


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


def paths() -> Paths:
    docs = _documents() / "ScriptCut"
    local = _local_appdata() / "ScriptCut"
    defaults = {
        "projects": docs / "projects",
        "media": docs / "media",
        "exports": docs / "exports",
        "temp": docs / "temp",
        "tools": local / "tools",
        "models": local / "models",
        "runtime": local / "runtime",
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


def model_dir() -> Optional[Path]:
    """Folder holding the Whisper model (model.bin), or None if not installed."""
    override = os.environ.get("SCRIPTCUT_MODEL")
    if override and (Path(override) / "model.bin").is_file():
        return Path(override)
    candidate = paths().models / MODEL_NAME
    if (candidate / "model.bin").is_file():
        return candidate
    return None
