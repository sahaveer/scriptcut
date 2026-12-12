"""First-run setup: resumable, checked, mirrored downloads (served by a local HTTP server)."""
import hashlib
import io
import os
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from scriptcut import config
from scriptcut.setup import tools


class Server:
    """Serves named byte blobs; can fail a path with 503 or cut the first response at 50 %."""

    def __init__(self):
        self.blobs, self.fail, self.cut_once, self.requests = {}, set(), set(), []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.requests.append((self.path, self.headers.get("Range")))
                if self.path in outer.fail or self.path not in outer.blobs:
                    self.send_response(503 if self.path in outer.fail else 404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = outer.blobs[self.path]
                start = 0
                rng = self.headers.get("Range")
                if rng and rng.startswith("bytes="):
                    start = int(rng[6:].split("-")[0])
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    self.send_response(200)
                body = data[start:]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.path in outer.cut_once:
                    outer.cut_once.discard(self.path)
                    self.wfile.write(body[: len(data) // 2 - start])
                    self.wfile.flush()
                    self.connection.shutdown(2)
                    return
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def add(self, path, data):
        self.blobs[path] = data
        return self.base + path

    def close(self):
        self.httpd.shutdown()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


@pytest.fixture
def paths(tmp_path):
    p = config.Paths(*(tmp_path / n for n in ("projects", "media", "exports", "temp", "tools", "models", "runtime")))
    return p.ensure()


@pytest.fixture(autouse=True)
def no_real_checks(monkeypatch):
    """Fake archives are not real programs: skip the run checks, and hide any FFmpeg on PATH."""
    monkeypatch.setattr(tools, "verify_ffmpeg", lambda exe: "test-build")
    monkeypatch.setattr(tools, "verify_model", lambda folder: True)
    monkeypatch.setattr(tools, "ffmpeg_on_path", lambda: None)
    monkeypatch.setattr(tools, "disk_free_bytes", lambda path: 50 * 1024 ** 3)
    monkeypatch.delenv("SCRIPTCUT_MODEL", raising=False)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fake_ffmpeg_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("ffmpeg-build/bin/ffmpeg.exe", b"x" * 5000)
        z.writestr("ffmpeg-build/bin/ffprobe.exe", b"y" * 3000)
        z.writestr("ffmpeg-build/LICENSE.txt", b"LGPL")
    return buf.getvalue()


def manifest(server, *, zip_bytes=None, model_bytes=None, ffmpeg_urls=None, bad_hash=False):
    zip_bytes = zip_bytes or fake_ffmpeg_zip()
    model_bytes = model_bytes or os.urandom(200_000)
    small = b'{"a": 1}'
    return {
        "ffmpeg": {"kind": "zip", "files": [{
            "name": "ffmpeg.zip", "size": len(zip_bytes),
            "sha256": "0" * 64 if bad_hash else sha(zip_bytes),
            "urls": ffmpeg_urls or [server.add("/ffmpeg.zip", zip_bytes)]}]},
        "model": {"kind": "files", "files": [
            {"name": "model.bin", "size": len(model_bytes), "sha256": sha(model_bytes),
             "urls": [server.add("/model.bin", model_bytes)]},
            {"name": "config.json", "size": len(small), "sha256": sha(small),
             "urls": [server.add("/config.json", small)]}]},
    }


def test_install_ffmpeg_flattens_into_tools_bin(server, paths):
    steps = []
    tools.install("ffmpeg", lambda p=None, s=None: steps.append(s), paths=paths, manifest=manifest(server))
    assert (paths.tools / "ffmpeg" / "bin" / "ffmpeg.exe").read_bytes() == b"x" * 5000
    assert (paths.tools / "ffmpeg" / "bin" / "ffprobe.exe").is_file()
    assert not list((paths.tools).glob("*.part")) and not (paths.tools / "downloads").exists()
    st = tools.status(paths=paths, manifest=manifest(server))
    assert st["ffmpeg"] == {"ok": True, "source": "app", "version": "test-build"}
    assert any(s and "Downloading" in s for s in steps)


def test_interrupted_download_resumes(server, paths):
    data = os.urandom(400_000)
    m = manifest(server, model_bytes=data)
    server.cut_once.add("/model.bin")
    tools.install("model", lambda *a, **k: None, paths=paths, manifest=m)
    ranges = [r for p, r in server.requests if p == "/model.bin"]
    assert ranges[0] is None
    assert ranges[1] == f"bytes={len(data) // 2}-", ranges
    assert (paths.models / config.MODEL_NAME / "model.bin").read_bytes() == data
    assert tools.status(paths=paths, manifest=m)["model"]["ok"] is True


def test_wrong_hash_is_reported_and_deleted(server, paths):
    m = manifest(server, bad_hash=True)
    with pytest.raises(tools.SetupError, match="Download was damaged, please retry"):
        tools.install("ffmpeg", lambda *a, **k: None, paths=paths, manifest=m)
    leftovers = [p for p in paths.tools.rglob("*") if p.is_file()]
    assert leftovers == []


def test_second_mirror_used_when_first_fails(server, paths):
    zip_bytes = fake_ffmpeg_zip()
    server.fail.add("/down/ffmpeg.zip")
    urls = [server.base + "/down/ffmpeg.zip", server.add("/mirror/ffmpeg.zip", zip_bytes)]
    tools.install("ffmpeg", lambda *a, **k: None, paths=paths,
                  manifest=manifest(server, zip_bytes=zip_bytes, ffmpeg_urls=urls))
    assert ("/mirror/ffmpeg.zip", None) in server.requests
    assert (paths.tools / "ffmpeg" / "bin" / "ffmpeg.exe").is_file()


def test_low_disk_names_the_drive(server, paths, monkeypatch):
    monkeypatch.setattr(tools, "disk_free_bytes", lambda path: 1 * 1024 ** 3)
    with pytest.raises(tools.SetupError) as err:
        tools.install("model", lambda *a, **k: None, paths=paths, manifest=manifest(server))
    drive = os.path.splitdrive(str(paths.models))[0] or str(paths.models)
    assert drive in str(err.value) and "3 GB" in str(err.value)
    assert server.requests == []


def test_ffmpeg_on_path_is_used_without_download(server, paths, monkeypatch):
    monkeypatch.setattr(tools, "ffmpeg_on_path", lambda: r"X:\somewhere\ffmpeg.exe")
    st = tools.status(paths=paths, manifest=manifest(server))
    assert st["ffmpeg"] == {"ok": True, "source": "path", "version": "test-build"}
    tools.install("ffmpeg", lambda *a, **k: None, paths=paths, manifest=manifest(server))
    assert server.requests == []


def test_status_when_nothing_installed(server, paths):
    st = tools.status(paths=paths, manifest=manifest(server))
    assert st["ffmpeg"] == {"ok": False, "source": None, "version": None}
    assert st["model"]["ok"] is False and st["model"]["size"] > 0
    assert st["ready"] is False and st["disk_free_gb"] == 50.0


def test_unknown_component_rejected(paths, server):
    with pytest.raises(ValueError):
        tools.install("bogus", lambda *a, **k: None, paths=paths, manifest=manifest(server))


def test_real_manifest_is_pinned():
    m = tools.load_manifest()
    for comp in ("ffmpeg", "model"):
        for f in m[comp]["files"]:
            assert len(f["sha256"]) == 64 and f["size"] > 0 and f["urls"]
            assert all(u.startswith("https://") for u in f["urls"])
    names = {f["name"] for f in m["model"]["files"]}
    assert {"model.bin", "config.json", "tokenizer.json", "vocabulary.json", "preprocessor_config.json"} <= names
    assert all("/resolve/main/" not in u for f in m["model"]["files"] for u in f["urls"])
