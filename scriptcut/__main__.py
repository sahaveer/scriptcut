"""python -m scriptcut [--port N] [--no-browser]"""
from __future__ import annotations

import argparse
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser

BIND_HOST = "127.0.0.1"
DEFAULT_PORT = 8516
RESTART = "SCRIPTCUT_RESTART"  # "port:token" from the run before, so the open page keeps working


def _in_use(port: int) -> bool:
    """Something already answers on this port (on loopback or on all interfaces)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.3)
        return probe.connect_ex((BIND_HOST, port)) == 0


def _exclusive_socket(port: int) -> socket.socket | None:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        s.bind((BIND_HOST, port))
    except OSError:
        s.close()
        return None
    return s


def bind_free_port(start: int, tries: int = 50) -> socket.socket:
    """A listening-ready socket on the first free port at or after start (exclusive on Windows)."""
    for port in range(start, start + tries):
        if _in_use(port):
            continue
        s = _exclusive_socket(port)
        if s is not None:
            return s
    raise SystemExit(f"No free port found between {start} and {start + tries - 1}.")


LOCK_NAME = "scriptcut.lock"
URL_NAME = "instance.url"


def acquire_instance(lock_dir, url: str, info_dir=None):
    """Take the one-per-work-folder lock. Returns an open handle (keep it), or None if another
    ScriptCut already holds it. The lock is released by the OS if the process dies."""
    from pathlib import Path
    lock_dir, info_dir = Path(lock_dir), Path(info_dir or lock_dir)
    lock_dir.mkdir(parents=True, exist_ok=True)
    handle = open(lock_dir / LOCK_NAME, "a+b")
    try:
        if sys.platform == "win32":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    info_dir.mkdir(parents=True, exist_ok=True)
    (info_dir / URL_NAME).write_text(url, encoding="utf-8")
    handle.info_file = info_dir / URL_NAME
    return handle


def running_instance_url(info_dir):
    from pathlib import Path
    try:
        return (Path(info_dir) / URL_NAME).read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def release_instance(handle) -> None:
    try:
        handle.info_file.unlink(missing_ok=True)
        if sys.platform == "win32":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    except OSError:
        pass
    handle.close()


def _reopen(port: int, seconds: float = 10) -> socket.socket | None:
    """The same port again after a restart. Windows can hold it for a moment."""
    deadline = time.monotonic() + seconds
    while (sock := _exclusive_socket(port)) is None and time.monotonic() < deadline:
        time.sleep(0.2)
    return sock


def free_port(start: int, tries: int = 50) -> int:
    s = bind_free_port(start, tries)
    port = s.getsockname()[1]
    s.close()
    return port


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="scriptcut")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args(argv)

    import uvicorn
    from scriptcut import config
    from scriptcut.engine.runtime_paths import configure_local_engines
    from scriptcut.server.app import create_app

    try:
        moved = config.prepare_work_folder()
    except config.WorkFolderBlocked as exc:
        print(exc, flush=True)
        return 1
    if moved:
        print(f"Windows protects your Documents folder, so ScriptCut saves your work in {moved}.", flush=True)
    paths = config.paths().ensure()
    old_port, _, old_token = os.environ.pop(RESTART, "").partition(":")
    sock = _reopen(int(old_port)) if old_port.isdigit() and len(old_token) >= 43 else None
    page_waits = sock is not None
    sock = sock or bind_free_port(args.port)
    port = sock.getsockname()[1]
    token = old_token if page_waits else secrets.token_urlsafe(32)
    url = f"http://{BIND_HOST}:{port}/?t={token}"
    instance = acquire_instance(paths.temp, url, info_dir=paths.runtime)
    if instance is None:
        sock.close()
        other = running_instance_url(paths.runtime)
        print("ScriptCut is already running." + (f" Opening it:" + chr(10) + f"  {other}" if other else ""), flush=True)
        if other and not args.no_browser:
            webbrowser.open(other)
        return 0
    try:
        configure_local_engines()
        app = create_app(paths, token, port=port)
    except BaseException:
        sock.close()
        release_instance(instance)
        raise
    print(f"ScriptCut is running. If your browser did not open, go to:\n  {url}\nClose this window to stop ScriptCut.",
          flush=True)
    if not args.no_browser and not page_waits:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=3))
    follow_up = []

    def restart(command=None) -> None:
        """Stop, then run `command` (an installer that opens ScriptCut again) or ScriptCut itself."""
        follow_up[:] = command or [sys.executable, *sys.orig_argv[1:]]
        threading.Timer(0.3, lambda: setattr(server, "should_exit", True)).start()  # let the answer leave first

    app.state.restart = restart
    try:
        server.run(sockets=[sock])
    finally:
        release_instance(instance)
    if follow_up:
        sock.close()
        subprocess.Popen(follow_up, env={**os.environ, RESTART: f"{port}:{token}"})
    return 0


if __name__ == "__main__":
    sys.exit(main())
