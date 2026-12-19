"""The real run checks, against the FFmpeg and model on this machine (skipped when absent)."""
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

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


def test_gpu_info_probe_and_cache(monkeypatch):
    monkeypatch.setitem(sys.modules, "ctranslate2", SimpleNamespace(get_cuda_device_count=lambda: 2))
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(stdout="GPU A, 2560\nGPU B, 8192\n")

    monkeypatch.setattr(tools.subprocess, "run", run)
    tools.gpu_info.cache_clear()
    try:
        expected = {"available": True, "name": "GPU A", "vram_gb": 2.5}
        assert tools.gpu_info() == tools.gpu_info() == expected
        assert len(calls) == 1
        command, kwargs = calls[0]
        assert command == ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"]
        assert kwargs["timeout"] == 10 and kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
    finally:
        tools.gpu_info.cache_clear()
