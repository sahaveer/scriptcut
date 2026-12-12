import os
from pathlib import Path

import pytest

from scriptcut import config


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    for name in ("projects", "media", "exports", "temp", "tools", "models", "runtime"):
        monkeypatch.delenv(f"SCRIPTCUT_{name.upper()}_DIR", raising=False)
    monkeypatch.delenv("SCRIPTCUT_MODEL", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    return tmp_path


def test_defaults_resolve_under_profile(clean_env):
    p = config.paths()
    docs = clean_env / "home" / "Documents" / "ScriptCut"
    local = clean_env / "local" / "ScriptCut"
    assert p.projects == docs / "projects"
    assert p.media == docs / "media"
    assert p.exports == docs / "exports"
    assert p.temp == docs / "temp"
    assert p.tools == local / "tools"
    assert p.models == local / "models"
    assert p.runtime == local / "runtime"


def test_env_overrides_win(clean_env, monkeypatch):
    target = clean_env / "elsewhere"
    monkeypatch.setenv("SCRIPTCUT_PROJECTS_DIR", str(target))
    monkeypatch.setenv("SCRIPTCUT_MODELS_DIR", str(target / "m"))
    p = config.paths()
    assert p.projects == target
    assert p.models == target / "m"
    assert p.media == clean_env / "home" / "Documents" / "ScriptCut" / "media"


def test_ffmpeg_missing_raises(clean_env, monkeypatch):
    monkeypatch.setenv("PATH", str(clean_env / "empty"))
    with pytest.raises(config.ToolMissing):
        config.ffmpeg()
    with pytest.raises(config.ToolMissing):
        config.ffprobe()


def test_ffmpeg_found_in_tools_folder(clean_env, monkeypatch):
    monkeypatch.setenv("PATH", str(clean_env / "empty"))
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    target = config.paths().tools / "ffmpeg" / "bin" / exe
    target.parent.mkdir(parents=True)
    target.write_bytes(b"")
    assert Path(config.ffmpeg()) == target


def test_model_dir(clean_env):
    assert config.model_dir() is None
    model = config.paths().models / config.MODEL_NAME
    model.mkdir(parents=True)
    (model / "model.bin").write_bytes(b"x")
    assert config.model_dir() == model
