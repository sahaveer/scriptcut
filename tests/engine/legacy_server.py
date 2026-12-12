"""Stand-in for the old private app's `web_server` module.

The ported engine tests partly exercised that server's endpoints. ScriptCut has a new server
(tests/server/*), so any ported test that reaches the old server is marked xfail with this reason
(see docs/specs/notes-ported-tests.md).
"""
import pytest

REASON = "old web_server endpoint; replaced by the new server API (tests/server)"


class _LegacyServer:
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        pytest.xfail(f"{REASON}: web_server.{name}")


server = _LegacyServer()
