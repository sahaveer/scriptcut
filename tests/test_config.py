import json
import os
from pathlib import Path

import pytest

from scriptcut import config


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    for name in ("projects", "media", "exports", "temp", "tools", "models", "runtime", "extensions"):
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
    assert p.extensions == local / "extensions"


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


def test_model_dir(clean_env, monkeypatch):
    manifest = config.load_setup_manifest()
    for spec in manifest["models"].values():
        for entry in spec["files"]:
            entry["size"] = 1
    monkeypatch.setattr(config, "load_setup_manifest", lambda: manifest)
    models = config.paths().models

    def install(model_id):
        spec = manifest["models"][model_id]
        folder = models / spec["folder"]
        folder.mkdir(parents=True)
        for entry in spec["files"]:
            (folder / entry["name"]).write_bytes(b"x")
        return folder

    assert config.model_dir() is None
    medium = install("medium")
    assert config.model_dir() == medium
    small = install("small")
    assert config.model_dir() == small
    turbo = install("large-v3-turbo")
    assert config.model_dir() == turbo
    config.write_model_settings(models, "medium", "cpu")
    assert config.model_dir() == medium
    (medium / "config.json").write_bytes(b"wrong size")
    assert config.model_dir() == turbo
    monkeypatch.setenv("SCRIPTCUT_MODEL", str(clean_env))
    assert config.model_dir() == turbo
    (clean_env / "model.bin").write_bytes(b"x")
    assert config.model_dir() == clean_env


def test_model_settings(clean_env):
    models = config.paths().models
    settings = models / "settings.json"
    assert config.read_model_settings(models) == (None, "cpu")
    config.write_model_settings(models, "large-v3-turbo", "cpu")
    config.write_model_settings(models, "small", "gpu")
    assert json.loads(settings.read_text(encoding="utf-8")) == {"model": "small", "device": "gpu"}
    assert config.read_model_settings(models) == ("small", "gpu")
    assert list(models.iterdir()) == [settings]
    for contents in ('{', '[]', '{"model": "small", "device": "cuda"}', '{"model": "unknown", "device": "gpu"}'):
        settings.write_text(contents, encoding="utf-8")
        assert config.read_model_settings(models) == (None, "cpu")


@pytest.fixture
def blocked_documents(tmp_path, monkeypatch):
    """Windows Controlled folder access: unknown apps may read Documents but not write there."""
    for name in ("projects", "media", "exports", "temp"):
        monkeypatch.delenv(f"SCRIPTCUT_{name.upper()}_DIR", raising=False)
    home = tmp_path / "home"
    (home / "Documents").mkdir(parents=True)
    monkeypatch.setenv("USERPROFILE", str(home))
    real = Path.mkdir

    def mkdir(self, *args, **kwargs):
        if home / "Documents" in self.parents:
            raise FileNotFoundError(2, "The system cannot find the file specified", str(self))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    return home


def test_blocked_documents_moves_the_work_folder_for_good(blocked_documents, monkeypatch):
    home = blocked_documents
    assert config.paths().projects == home / "Documents" / "ScriptCut" / "projects"
    assert config.prepare_work_folder() == home / "ScriptCut"
    assert config.paths().projects == home / "ScriptCut" / "projects"
    assert config.paths().exports == home / "ScriptCut" / "exports"
    assert config.prepare_work_folder() is None
    monkeypatch.undo()
    monkeypatch.setenv("USERPROFILE", str(home))
    for name in ("projects", "media", "exports", "temp"):
        monkeypatch.delenv(f"SCRIPTCUT_{name.upper()}_DIR", raising=False)
    config.prepare_work_folder()
    assert config.paths().projects == home / "ScriptCut" / "projects"


def test_existing_projects_are_never_hidden_by_a_move(tmp_path, monkeypatch):
    for name in ("projects", "media", "exports", "temp"):
        monkeypatch.delenv(f"SCRIPTCUT_{name.upper()}_DIR", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    projects = tmp_path / "Documents" / "ScriptCut" / "projects"
    (projects / "my-video").mkdir(parents=True)
    assert config.prepare_work_folder() is None and list(projects.iterdir()) == [projects / "my-video"]

    def refuse(*_, **__):
        raise PermissionError(13, "blocked")

    monkeypatch.setattr(Path, "write_bytes", refuse)
    with pytest.raises(config.WorkFolderBlocked, match="Ransomware protection"):
        config.prepare_work_folder()
    assert not (tmp_path / "ScriptCut").exists()


def test_chosen_work_folders_are_left_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    for name in ("projects", "media", "exports", "temp"):
        monkeypatch.setenv(f"SCRIPTCUT_{name.upper()}_DIR", str(tmp_path / "mine" / name))
    assert config.prepare_work_folder() is None
    assert not (tmp_path / "Documents").exists() and not (tmp_path / "ScriptCut").exists()
