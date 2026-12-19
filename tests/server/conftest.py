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
    p = config.Paths(*(tmp_path / n for n in ("projects", "media", "exports", "temp", "tools", "models", "runtime", "extensions")))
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


@pytest.fixture
def make_app_with(paths):
    """Build a logged-in client whose app loads exactly the given extension entries."""
    from contextlib import ExitStack
    stack = ExitStack()

    def make(entries):
        app = create_app(paths, TOKEN, port=PORT, extension_entries=entries)
        c = stack.enter_context(TestClient(app, base_url=BASE, headers={"Origin": ORIGIN}))
        r = c.get(f"/?t={TOKEN}", follow_redirects=False)
        assert r.status_code in (302, 303, 307)
        return c

    yield make
    stack.close()


@pytest.fixture
def anon_for(paths):
    """Build a client with no session cookie whose app loads exactly the given extension entries."""
    from contextlib import ExitStack
    stack = ExitStack()

    def make(entries):
        app = create_app(paths, TOKEN, port=PORT, extension_entries=entries)
        return stack.enter_context(TestClient(app, base_url=BASE))

    yield make
    stack.close()
