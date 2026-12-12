"""The real run checks, against the FFmpeg and model on this machine (skipped when absent)."""
import os
import shutil
from pathlib import Path

import pytest

from scriptcut.setup import tools


def test_verify_ffmpeg_real():
    exe = shutil.which("ffmpeg")
    if not exe:
        pytest.skip("no FFmpeg on PATH")
    assert tools.verify_ffmpeg(exe)


def test_verify_ffmpeg_rejects_non_program(tmp_path):
    fake = tmp_path / "ffmpeg.exe"
    fake.write_bytes(b"not a program")
    assert tools.verify_ffmpeg(str(fake)) is None


def test_verify_model_real():
    folder = os.environ.get("SCRIPTCUT_MODEL")
    if not folder or not (Path(folder) / "model.bin").is_file():
        pytest.skip("no model on this machine")
    assert tools.verify_model(Path(folder)) is True


def test_verify_model_rejects_empty_folder(tmp_path):
    assert tools.verify_model(tmp_path) is False
