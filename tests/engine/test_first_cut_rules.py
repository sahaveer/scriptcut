"""Locked rules that the old server tests used to cover."""
import tempfile
from pathlib import Path

from scriptcut import config
from scriptcut.engine.drift_schema import DriftProjectModel
from scriptcut.engine import transcriber

META = {"duration": 10.0, "fps": 30.0, "width": 1920, "height": 1080}


def _model():
    tmp = Path(tempfile.mkdtemp())
    (tmp / "v.mp4").write_bytes(b"")
    m = DriftProjectModel(str(tmp / "v.mp4"), project_name="t", aspect_ratio="16:9", metadata=META)
    words = [{"id": i, "word": t, "start": float(i), "end": i + .8, "is_deleted": False}
             for i, t in enumerate(["Today", "we", "learn.", "Today", "we", "learn."])]
    m.set_transcript(words, [])
    return m


def test_repeated_takes_are_suggestions_never_cuts():
    m = _model()
    result = m.apply_ai_smart_draft()
    assert len(result["repeated_takes"]) == 1
    assert not any(w["is_deleted"] for w in m.words)


def test_transcriber_defaults_cpu_int8(monkeypatch):
    for k in ("SCRIPTCUT_DEVICE", "SCRIPTCUT_COMPUTE_TYPE", "SCRIPTCUT_MODEL"):
        monkeypatch.delenv(k, raising=False)
    t = transcriber.AudioTranscriber()
    assert t.device == "cpu" and t.compute_type == "int8"


def test_transcriber_uses_installed_model(monkeypatch, tmp_path):
    monkeypatch.delenv("SCRIPTCUT_MODEL", raising=False)
    monkeypatch.setenv("SCRIPTCUT_MODELS_DIR", str(tmp_path))
    manifest = config.load_setup_manifest()
    spec = manifest["models"]["large-v3-turbo"]
    spec["files"] = [{"name": "model.bin", "size": 1}]
    monkeypatch.setattr(config, "load_setup_manifest", lambda: manifest)
    model = tmp_path / spec["folder"]
    model.mkdir()
    (model / "model.bin").write_bytes(b"x")
    assert transcriber.AudioTranscriber().model_source() == str(model)


def test_transcriber_uses_saved_device_with_environment_override(monkeypatch, tmp_path):
    monkeypatch.delenv("SCRIPTCUT_DEVICE", raising=False)
    monkeypatch.delenv("SCRIPTCUT_COMPUTE_TYPE", raising=False)
    monkeypatch.setenv("SCRIPTCUT_MODELS_DIR", str(tmp_path))
    config.write_model_settings(tmp_path, "small", "gpu")
    t = transcriber.AudioTranscriber()
    assert (t.device, t.compute_type) == ("cuda", "float16")
    monkeypatch.setenv("SCRIPTCUT_DEVICE", "cpu")
    t = transcriber.AudioTranscriber()
    assert (t.device, t.compute_type) == ("cpu", "int8")
