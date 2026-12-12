import pytest
from fastapi.testclient import TestClient

from scriptcut import config
from scriptcut.server.app import create_app

TOKEN = "t" * 43
PORT = 8600
BASE = f"http://127.0.0.1:{PORT}"
ORIGIN = BASE


@pytest.fixture
def paths(tmp_path):
    p = config.Paths(*(tmp_path / n for n in ("projects", "media", "exports", "temp", "tools", "models", "runtime")))
    return p.ensure()


@pytest.fixture
def app(paths):
    return create_app(paths, TOKEN, port=PORT)


@pytest.fixture
def anon(app):
    with TestClient(app, base_url=BASE) as c:
        yield c


@pytest.fixture
def client(app):
    """Logged-in client: cookie set, Origin header on every request."""
    with TestClient(app, base_url=BASE, headers={"Origin": ORIGIN}) as c:
        r = c.get(f"/?t={TOKEN}", follow_redirects=False)
        assert r.status_code in (302, 303, 307)
        yield c
