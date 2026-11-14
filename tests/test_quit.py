"""Stopping a running Auvren cleanly, for the installer.

An upgrade used to leave the old Auvren running: nothing asked it to stop,
and the installer's "Start Auvren now" then found it on the port and only
opened a window on the OLD version. The installer now runs
`auvren-cli --quit` (POST /api/quit with the tool token) and waits.
"""
import importlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JARVIS_PORT", "8340")
    import data_paths
    importlib.reload(data_paths)
    import run_store
    importlib.reload(run_store)
    import server
    importlib.reload(server)
    run_store.init_db()
    raised = []
    monkeypatch.setattr(server.signal, "raise_signal", raised.append)
    with TestClient(server.app) as c:
        yield c, server, data_paths, raised


def test_a_web_page_cannot_make_auvren_quit(env):
    c, _, _, raised = env
    r = c.post("/api/quit", headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    r = c.post("/api/quit")                                # no Origin, no token
    assert r.status_code == 403
    assert raised == []


def test_the_installer_with_the_token_makes_it_quit_cleanly(env):
    c, server, data_paths, raised = env
    token = data_paths.ensure_tool_token()
    r = c.post("/api/quit", headers={"Authorization": f"Bearer {token}"})
    assert r.status_code == 200 and r.json() == {"status": "quitting"}
    import time
    for _ in range(50):
        if raised:
            break
        time.sleep(0.02)
    assert raised == [server.signal.SIGINT], "the same clean shutdown as the tray's Quit"


def test_auvren_s_own_page_may_quit_it(env):
    c, _, _, raised = env
    assert c.post("/api/quit", headers={"Origin": "http://localhost:8340"}).status_code == 200


def test_quit_when_nothing_is_running_is_success(monkeypatch):
    import auvren_app
    monkeypatch.setattr(auvren_app, "_already_running", lambda port=0: False)
    assert auvren_app.main(["--quit"]) == 0


def test_quit_that_cannot_reach_auvren_says_so(monkeypatch, tmp_path, capsys):
    """No token file (or a refusal): exit 1, so the installer ends it instead."""
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "empty"))
    import data_paths
    importlib.reload(data_paths)
    import auvren_app
    monkeypatch.setattr(auvren_app, "_already_running", lambda port=0: True)
    assert auvren_app._quit(timeout=0.1) == 1
    assert "could not ask Auvren to quit" in capsys.readouterr().err


def test_the_version_is_one_value_everywhere():
    import version
    import server
    assert server.app.version == version.__version__
    iss = (Path(__file__).parent.parent / "packaging" / "auvren.iss").read_text(encoding="utf-8")
    assert '#define AppVersion "' not in iss.split("#ifndef AppVersion")[0], \
        "the installer must take its version from version.py (build.ps1), not its own"
