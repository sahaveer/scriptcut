import shutil

import pytest

from scriptcut.engine import encoders


@pytest.fixture(autouse=True)
def fresh():
    encoders.clear_cache()
    yield
    encoders.clear_cache()


def test_falls_back_when_nvenc_rejected(monkeypatch):
    monkeypatch.setattr(encoders, "available", lambda ff: list(encoders._ARGS))
    monkeypatch.setattr(encoders, "test_encode", lambda ff, name: name != "hevc_nvenc")
    assert encoders.pick("fake-ffmpeg", "hevc").name == "hevc_qsv"


def test_lgpl_build_reaches_media_foundation(monkeypatch):
    lgpl = ["hevc_nvenc", "hevc_qsv", "hevc_amf", "h264_mf"]
    monkeypatch.setattr(encoders, "available", lambda ff: lgpl)
    monkeypatch.setattr(encoders, "test_encode", lambda ff, name: name == "h264_mf")
    enc = encoders.pick("fake-ffmpeg", "hevc")
    assert enc.name == "h264_mf" and not enc.is_hevc


def test_libx264_only_if_present(monkeypatch):
    monkeypatch.setattr(encoders, "available", lambda ff: ["hevc_nvenc"])
    monkeypatch.setattr(encoders, "test_encode", lambda ff, name: False)
    with pytest.raises(RuntimeError):
        encoders.pick("fake-ffmpeg", "hevc")


def test_hevc_args_carry_hvc1_tag():
    for name in ("hevc_nvenc", "hevc_qsv", "hevc_amf"):
        assert "hvc1" in encoders._ARGS[name]


def test_real_ffmpeg_picks_working_encoder():
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not available")
    enc = encoders.pick("ffmpeg", "hevc")
    assert enc.name in encoders.CHAINS["hevc"]
    assert encoders.test_encode("ffmpeg", enc.name)
