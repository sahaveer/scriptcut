from tests.server.conftest import BASE, ORIGIN, PORT, TOKEN


def test_bad_host_rejected(anon):
    r = anon.get("/", headers={"Host": "evil.example"})
    assert r.status_code == 400


def test_host_with_wrong_port_rejected(anon):
    r = anon.get("/", headers={"Host": "127.0.0.1:9999"})
    assert r.status_code == 400


def test_localhost_host_allowed(anon):
    r = anon.get("/app.css", headers={"Host": f"localhost:{PORT}"})
    assert r.status_code != 400


def test_post_with_lookalike_origin_forbidden(client):
    r = client.post("/api/health", headers={"Origin": "https://localhost.evil.example"})
    assert r.status_code == 403


def test_post_without_origin_forbidden(client):
    client.headers.pop("Origin", None)
    r = client.post("/api/health")
    assert r.status_code == 403


def test_put_without_origin_forbidden(client):
    client.headers.pop("Origin", None)
    r = client.put("/api/uploads/" + "a" * 32 + "/0", content=b"x")
    assert r.status_code == 403


def test_api_without_cookie_401(anon):
    r = anon.get("/api/health")
    assert r.status_code == 401


def test_wrong_token_401(anon):
    r = anon.get("/?t=wrong", follow_redirects=False)
    assert r.status_code == 401
    assert "sc_session" not in r.cookies


def test_token_sets_cookie_and_api_works(anon):
    r = anon.get(f"/?t={TOKEN}", follow_redirects=False)
    assert r.status_code in (302, 303, 307)
    assert r.headers["location"] == "/"
    cookie = r.headers["set-cookie"]
    assert f"sc_session_{PORT}=" in cookie and "httponly" in cookie.lower() and "samesite=strict" in cookie.lower()
    r = anon.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True


def test_docs_and_openapi_hidden(client):
    assert client.get("/docs").status_code == 404
    assert client.get("/openapi.json").status_code == 404
    assert client.get("/redoc").status_code == 404


def test_static_without_cookie(anon):
    r = anon.get("/app.css")
    assert r.status_code == 200


def test_index_without_cookie_is_served(anon):
    # The page itself carries no data; the API needs the cookie.
    r = anon.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]


def test_security_headers(anon):
    r = anon.get("/")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert "frame-ancestors 'none'" in r.headers.get("content-security-policy", "")


def test_post_with_origin_ok(client):
    r = client.post("/api/health", headers={"Origin": ORIGIN})
    assert r.status_code == 200


def test_bind_host_is_loopback():
    from scriptcut.__main__ import BIND_HOST
    assert BIND_HOST == "127.0.0.1"


def test_cookie_name_is_per_port(anon):
    r = anon.get(f"/?t={TOKEN}", follow_redirects=False)
    assert f"sc_session_{PORT}=" in r.headers["set-cookie"]


def test_messy_foreign_cookies_do_not_lock_out(app):
    from fastapi.testclient import TestClient
    with TestClient(app, base_url=BASE) as c:
        cookie = f'ajs={{"a":1}}; a=b c; sc_session_{PORT}={TOKEN}'
        assert c.get("/api/health", headers={"Cookie": cookie}).status_code == 200


def test_cookie_for_other_port_rejected(app):
    from fastapi.testclient import TestClient
    with TestClient(app, base_url=BASE) as c:
        assert c.get("/api/health", headers={"Cookie": f"sc_session_8506={TOKEN}"}).status_code == 401


def test_websocket_needs_exact_origin(app):
    import asyncio
    from scriptcut.server.security import SecurityMiddleware
    sent = []

    async def inner(scope, receive, send):
        sent.append("reached")

    mw = SecurityMiddleware(inner, token=TOKEN, port=PORT)
    scope = {"type": "websocket", "path": "/api/ws", "headers": [
        (b"host", f"127.0.0.1:{PORT}".encode()), (b"origin", b"http://127.0.0.1:9999"),
        (b"cookie", f"sc_session_{PORT}={TOKEN}".encode())]}
    events = []

    async def send(msg):
        events.append(msg)

    async def receive():
        return {"type": "websocket.connect"}

    asyncio.run(mw(scope, receive, send))
    assert not sent
    assert events and events[0]["type"] == "websocket.close"


def test_free_port_skips_port_in_use():
    import socket
    from scriptcut.__main__ import free_port
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("0.0.0.0", 0))
    s.listen(1)
    busy = s.getsockname()[1]
    try:
        assert free_port(busy) != busy
    finally:
        s.close()


def test_default_port_is_not_8506():
    from scriptcut.__main__ import DEFAULT_PORT
    assert DEFAULT_PORT != 8506


def test_each_start_uses_new_script_addresses(anon, client, paths):
    """A browser may keep an old script for days. New addresses make every start load the current ones."""
    import re
    from fastapi.testclient import TestClient
    from scriptcut.server.app import create_app

    def base(web):
        [found] = set(re.findall(r'"(/v/[0-9a-f]+/)(?:js/app[.]js|app[.]css)"', web.get("/").text))
        return found

    first = base(anon)
    with TestClient(create_app(paths, TOKEN, port=PORT), base_url=BASE) as again:
        assert base(again) != first
    for name in ("js/app.js", "js/extensions.js", "app.css"):
        reply = anon.get(first + name)
        assert reply.status_code == 200 and reply.headers["cache-control"] == "no-cache"
        assert reply.content == anon.get("/" + name).content
    assert anon.get("/js/app.js").headers["cache-control"] == "no-cache"


def test_script_addresses_do_not_reach_the_api(anon, client):
    for path in ("/v/abcdef01/api/projects", "/v/abcdef01/js/../api/projects", "/v/abcdef01/js/%2e%2e/api/projects"):
        assert client.get(path).status_code == 404
        assert anon.get(path, headers={"Host": "evil.example"}).status_code == 400
