"""Where exports are saved: the folder the user chose, else ScriptCut's own exports folder."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Optional

from scriptcut.config import Paths


class FolderProblem(RuntimeError):
    """Shown to the user as written."""


def _file(paths: Paths) -> Path:
    return paths.runtime / "export_folder.json"


def _read(paths: Paths) -> dict:
    try:
        data = json.loads(_file(paths).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(paths: Paths, data: dict) -> None:
    paths.runtime.mkdir(parents=True, exist_ok=True)
    tmp = _file(paths).with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, _file(paths))


def chosen(paths: Paths) -> Optional[Path]:
    folder = _read(paths).get("folder")
    return Path(folder) if isinstance(folder, str) and folder else None


def known(paths: Paths) -> list[Path]:
    """Every folder exports may be opened from. A project file alone can't point ScriptCut anywhere else."""
    used = _read(paths).get("used")
    return [paths.exports, *(Path(f) for f in (used if isinstance(used, list) else []) if isinstance(f, str) and f)]


SWITCHES = ("enhance", "clean", "srt")


def switches(paths: Paths) -> dict:
    """The sound and captions choices of the last export, if there was one."""
    try:
        data = json.loads((paths.runtime / "export_settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: data[k] for k in SWITCHES if isinstance(data.get(k), bool)} if isinstance(data, dict) else {}


def remember(paths: Paths, values: dict) -> None:
    paths.runtime.mkdir(parents=True, exist_ok=True)
    target = paths.runtime / "export_settings.json"
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps({k: values[k] for k in SWITCHES if isinstance(values.get(k), bool)}), encoding="utf-8")
    os.replace(tmp, target)


def choose(paths: Paths, folder: str) -> None:
    target = Path(folder)
    try:
        with tempfile.TemporaryFile(dir=target):
            pass
    except OSError as exc:
        raise FolderProblem("ScriptCut can't save in that folder. Choose another one.") from exc
    used = [str(f) for f in known(paths)[1:] if f != target]
    _write(paths, {"folder": str(target), "used": [*used, str(target)]})


def reset(paths: Paths) -> None:
    _write(paths, {**_read(paths), "folder": None})


def describe(paths: Paths) -> dict:
    folder = chosen(paths)
    return {"folder": str(folder or paths.exports), "custom": folder is not None}


def for_export(paths: Paths, stem: str) -> Path:
    """The folder for one export. Only ScriptCut's own folder gets a subfolder for each project."""
    folder = chosen(paths)
    if folder is None:
        folder = paths.exports / stem
        folder.mkdir(parents=True, exist_ok=True)
    elif not folder.is_dir():
        raise FolderProblem(missing(folder))
    return folder


def missing(folder: Path) -> str:
    return f"The folder {folder} was not found. Connect its drive, or change Save to."
