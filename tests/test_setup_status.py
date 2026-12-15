"""First launch: what still needs setting up, said where it can be seen.

The startup readiness checks were spoken once and logged — and with no
voice installed, nothing was spoken: a fresh install showed the orb and
nothing else. They now reach the settings panel through
`/api/settings/status`, with instructions that fit how Auvren was installed
(an installed Auvren has no `scripts\\get_piper.ps1` and no `pip`).
"""
import importlib
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).parent.parent))

import app_paths  # noqa: E402
import preflight  # noqa: E402
import tts  # noqa: E402


# -- the instructions ----------------------------------------------------------

def test_from_source_the_instructions_are_the_source_commands(monkeypatch):
    monkeypatch.setattr(app_paths, "FROZEN", False)
    assert "get_piper.ps1" in app_paths.setup_hint("voice")
    assert "requirements-stt.txt" in app_paths.setup_hint("speech")


def test_installed_the_instructions_are_auvren_cli(monkeypatch, tmp_path):
    monkeypatch.setattr(app_paths, "FROZEN", True)
    monkeypatch.setattr(app_paths, "install_dir", lambda: tmp_path / "Auvren")
    hint = app_paths.setup_hint("voice")
    assert "--setup voice" in hint and app_paths.CLI_NAME in hint
    assert "get_piper.ps1" not in hint and "pip" not in hint


def test_a_lite_build_is_told_it_has_no_such_part(monkeypatch):
    """No command adds on-device speech to a Lite build; say so."""
    monkeypatch.setattr(app_paths, "FROZEN", True)
    import importlib.util
    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "faster_whisper" else real(name, *a))
    hint = app_paths.setup_hint("speech")
    assert "Lite build" in hint and "--setup" not in hint


def test_the_voice_check_gives_the_installed_instruction(monkeypatch, tmp_path):
    monkeypatch.setattr(app_paths, "FROZEN", True)
    monkeypatch.setattr(app_paths, "install_dir", lambda: tmp_path)
    monkeypatch.setattr(tts, "engine", lambda: tts.ENGINE_PIPER)
    monkeypatch.setattr(tts, "voice_problem", lambda: "Piper is not installed.")
    check = preflight._check_voice_sync()
    assert check.status == preflight.STATUS_FAIL
    assert "--setup voice" in check.remedy and "get_piper.ps1" not in check.remedy


# -- what reaches the panel ----------------------------------------------------

@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("JARVIS_PORT", "8411")
    import data_paths
    importlib.reload(data_paths)
    import run_store
    importlib.reload(run_store)
    import server
    importlib.reload(server)
    async def no_checks(**_):
        return []
    monkeypatch.setattr(server.preflight, "run_checks", no_checks)
    run_store.init_db()
    with TestClient(server.app) as c:
        yield c, server


def _check(name, status, remedy=None):
    return preflight.Check(name=name, status=status, message=f"{name} says so", remedy=remedy)


def test_only_what_a_person_can_act_on_is_listed(env):
    _, server = env
    items = server._setup_items([
        _check("voice", preflight.STATUS_FAIL, "install it"),
        _check("local_brain", preflight.STATUS_FAIL),
        _check("accessibility", preflight.STATUS_WARN),            # "not macOS": no remedy
        _check("notes", preflight.STATUS_WARN, "fix NOTES_DIRS"),
        _check("cross_session_inbound", preflight.STATUS_WARN, "offer it to the user"),
        _check("phone", preflight.STATUS_OK),
    ])
    assert [i["name"] for i in items] == ["voice", "local_brain", "notes"]
    assert items[0] == {"name": "voice", "status": "fail",
                        "message": "voice says so", "remedy": "install it"}


def test_the_status_carries_the_checks_and_the_real_port(env, monkeypatch):
    c, server = env
    monkeypatch.setattr(server, "_last_checks", [_check("voice", preflight.STATUS_FAIL, "x")])
    body = c.get("/api/settings/status").json()
    assert [i["name"] for i in body["setup"]] == ["voice"]
    assert body["server_port"] == 8411, "not a hard-coded 8340"


def test_check_again_re_runs_the_checks(env, monkeypatch):
    """Ollama started, a model pulled: "Check again" shows it at once."""
    c, server = env
    monkeypatch.setattr(server, "_last_checks", [_check("local_brain", preflight.STATUS_FAIL, "x")])

    async def all_well(**_):
        return [_check("local_brain", preflight.STATUS_OK)]
    monkeypatch.setattr(server.preflight, "run_checks", all_well)
    assert c.get("/api/settings/status").json()["setup"] != [], "a plain read re-runs nothing"
    assert c.get("/api/settings/status?refresh=true").json()["setup"] == []


def test_with_the_local_brain_a_missing_claude_code_does_not_block(env, monkeypatch):
    """Claude Code only runs coding work when Ollama is the brain: listed,
    so coding runs can be set up, but never forcing the panel open."""
    _, server = env
    monkeypatch.setattr(server.local_brain, "brain_engine", lambda: server.local_brain.BRAIN_LOCAL)
    items = server._setup_items([_check("claude_cli", preflight.STATUS_FAIL, "install it"),
                                 _check("voice", preflight.STATUS_FAIL, "install it")])
    assert [(i["name"], i["status"]) for i in items] == [("claude_cli", "warn"), ("voice", "fail")]
    assert "Only coding runs need Claude Code" in items[0]["message"]
    monkeypatch.setattr(server.local_brain, "brain_engine", lambda: "claude")
    assert server._setup_items([_check("claude_cli", preflight.STATUS_FAIL, "x")])[0]["status"] == "fail"


def test_claude_code_is_installed_natively_not_through_npm(monkeypatch):
    """npm puts `claude.cmd` on PATH, which Auvren refuses to launch on Windows."""
    import asyncio
    import shutil
    monkeypatch.setattr(shutil, "which", lambda name: None)
    check = asyncio.run(preflight._check_claude_cli())
    assert "npm" not in check.remedy and "claude.ai/install" in check.remedy
