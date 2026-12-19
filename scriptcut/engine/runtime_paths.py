"""Tool and model discovery, backed by scriptcut.config (no hard-coded install paths)."""
import os
from pathlib import Path

from scriptcut import config


def configure_local_engines():
    """Put the app's own FFmpeg folder first on PATH so engine calls to 'ffmpeg' find it."""
    try:
        directory = Path(config.ffmpeg()).parent
    except config.ToolMissing:
        return None
    current = os.environ.get('PATH', '')
    if str(directory) not in current.split(os.pathsep):
        os.environ['PATH'] = str(directory) + os.pathsep + current
    return directory


def bundled_model(models_dir: Path | None = None):
    found = config.model_dir(models_dir)
    return str(found) if found else None


def temp_dir() -> Path:
    temp = config.paths().temp
    temp.mkdir(parents=True, exist_ok=True)
    return temp
