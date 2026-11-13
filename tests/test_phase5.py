"""Phase 5: typing to Auvren, the global hotkey, and the packed Auvren.exe
(paths, helpers, the launcher). The packed build itself is checked by
freezing it (see packaging/build.ps1); here its decisions are tested from
source, with `sys.frozen` faked."""
import asyncio
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import app_paths
import hotkey
import winplat


# --- the hotkey ------------------------------------------------------------------

@pytest.mark.parametrize("spec, want", [
    ("ctrl+alt+space", (hotkey.MOD_CONTROL | hotkey.MOD_ALT, 0x20)),
    ("Win+Shift+A", (hotkey.MOD_WIN | hotkey.MOD_SHIFT, ord("A"))),
    ("alt+f9", (hotkey.MOD_ALT, 0x78)),
    ("ctrl + num5", (hotkey.MOD_CONTROL, 0x65)),
    ("ctrl+7", (hotkey.MOD_CONTROL, ord("7"))),
])
def test_hotkeys_people_write(spec, want):
    assert hotkey.parse(spec) == want


@pytest.mark.parametrize("bad", ["space", "ctrl+", "ctrl+shift", "hyper+a", "ctrl+f30",
                                 "ctrl+ab", ""])
def test_a_bad_hotkey_is_refused(bad):
    with pytest.raises(hotkey.HotkeyError):
        hotkey.parse(bad)


def test_hotkey_setting(monkeypatch):
    monkeypatch.delenv("AUVREN_HOTKEY", raising=False)
    assert hotkey.setting() == "ctrl+alt+space" and hotkey.enabled()
    assert hotkey.describe() == "Ctrl+Alt+Space"
    monkeypatch.setenv("AUVREN_HOTKEY", "off")
    assert not hotkey.enabled()


def test_the_listener_refuses_off_windows_and_bad_specs(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", False)
    assert "Windows" in hotkey.HotkeyListener(lambda: None, "ctrl+a").start()
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)
    assert "AUVREN_HOTKEY" in hotkey.HotkeyListener(lambda: None, "nonsense").start()


# --- the server: typing and the hotkey -----------------------------------------

@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    import server as srv
    importlib.reload(srv)
    return srv


class FakeSpeech:
    is_speaking = True

    def __init__(self):
        self.barged = []

    async def barge_in(self, keep_unread=True, reason=""):
        self.barged.append(reason)


def test_typing_skips_the_wake_word_and_reaches_the_brain(server, monkeypatch):
    sp = FakeSpeech()
    monkeypatch.setattr(server, "speech", sp)
    monkeypatch.setattr(server.wake_gate, "enabled", True)
    handled = []

    async def handle(text):
        handled.append(text)
    monkeypatch.setattr(server, "_handle_utterance", handle)

    async def go():
        await server._on_typed("  how much   battery is left ")
        await asyncio.sleep(0)
    asyncio.run(go())
    assert handled == ["how much battery is left"], "asleep, a typed request still counts"
    assert sp.barged == ["typed"], "typing cuts him off"


def test_empty_typing_does_nothing(server, monkeypatch):
    sp = FakeSpeech()
    monkeypatch.setattr(server, "speech", sp)
    asyncio.run(server._on_typed("   "))
    assert sp.barged == []


def test_the_hotkey_wakes_him_like_his_name(server, monkeypatch):
    sp = FakeSpeech()
    monkeypatch.setattr(server, "speech", sp)
    woke = []

    async def wake_up(source, **kw):
        woke.append(source)
    monkeypatch.setattr(server, "_wake_up", wake_up)
    monkeypatch.setattr(server.wake_gate, "enabled", True)
    asyncio.run(server._on_hotkey())
    assert woke == ["hotkey"] and sp.barged == ["hotkey"]


def test_with_the_wake_word_off_the_hotkey_opens_his_window(server, monkeypatch):
    monkeypatch.setattr(server, "speech", None)
    monkeypatch.setattr(server.wake_gate, "enabled", False)
    monkeypatch.setattr(server, "voice_clients", set())
    monkeypatch.setattr(server, "_summon_enabled", lambda: True)
    opened = []

    async def summon(request=None):
        opened.append(True)
        return True
    monkeypatch.setattr(server, "_summon_app", summon)
    asyncio.run(server._on_hotkey())
    assert opened == [True]


def test_the_suite_never_registers_a_real_hotkey():
    assert not hotkey.enabled()


# --- the packed app -----------------------------------------------------------

@pytest.fixture
def frozen(monkeypatch, tmp_path):
    exe_dir = tmp_path / "Program Files" / "Auvren"
    exe_dir.mkdir(parents=True)
    monkeypatch.setattr(app_paths, "FROZEN", True)
    monkeypatch.setattr(sys, "executable", str(exe_dir / app_paths.GUI_NAME))
    return exe_dir


def test_from_source_helpers_are_python_scripts():
    argv = app_paths.helper_argv("console-keys", "console_keys.py")
    assert argv[0] == sys.executable and argv[1] == "-I"
    assert argv[2].endswith("console_keys.py")
    assert app_paths.helper_argv("mcp", "jarvis_mcp.py", isolated=False)[1].endswith("jarvis_mcp.py")


def test_packed_helpers_are_the_console_program(frozen):
    assert app_paths.helper_argv("mcp", "jarvis_mcp.py") == [
        str(frozen / app_paths.CLI_NAME), "--helper", "mcp"]
    assert app_paths.restart_argv()[0] == sys.executable
    target, args, workdir = app_paths.autostart_command()
    assert target == str(frozen / app_paths.GUI_NAME) and args == "--background"


def test_packed_data_goes_to_the_users_folder(frozen, monkeypatch, tmp_path):
    import auvren_app
    home = tmp_path / "LocalAppData" / "Auvren"
    monkeypatch.setenv("AUVREN_HOME", str(home))
    monkeypatch.delenv("JARVIS_DATA_DIR", raising=False)
    monkeypatch.delenv("JARVIS_ENV_FILE", raising=False)
    auvren_app._prepare_home()
    import os
    assert os.environ["JARVIS_DATA_DIR"] == str(home / "data")
    assert os.environ["JARVIS_ENV_FILE"] == str(home / ".env")
    assert (home / ".env").read_text(encoding="utf-8") == (app_paths.bundle_dir() / ".env.example").read_text(encoding="utf-8")
    (home / ".env").write_text("USER_NAME=me\n", encoding="utf-8")
    auvren_app._prepare_home()
    assert (home / ".env").read_text(encoding="utf-8") == "USER_NAME=me\n", "never overwritten"


def test_launcher_routes(monkeypatch):
    import auvren_app
    calls = []
    monkeypatch.setattr(auvren_app, "_prepare_home", lambda: None)
    monkeypatch.setattr(auvren_app, "_helper", lambda n, r: calls.append(("helper", n, r)) or 0)
    monkeypatch.setattr(auvren_app, "_setup", lambda w: calls.append(("setup", w)) or 0)
    monkeypatch.setattr(auvren_app, "_open_window", lambda: calls.append(("open",)) or 0)
    monkeypatch.setattr(auvren_app, "_serve", lambda open_window: calls.append(("serve", open_window)) or 0)
    running = {"up": False}
    monkeypatch.setattr(auvren_app, "_already_running", lambda port=0: running["up"])
    auvren_app.main(["--helper", "console-keys", "1", "return"])
    auvren_app.main(["--setup", "speech"])
    auvren_app.main([])
    auvren_app.main(["--background"])
    running["up"] = True
    auvren_app.main([])
    auvren_app.main(["--background"])
    assert calls == [("helper", "console-keys", ["1", "return"]), ("setup", "speech"),
                     ("serve", True), ("serve", False), ("open",)], \
        "double-click opens; already running opens a window; background never does"


def test_the_key_helper_runs_through_the_cli(monkeypatch):
    import auvren_app
    assert auvren_app._helper("console-keys", ["1", "hello"]) == 2
    assert auvren_app._helper("nope", []) == 2


def test_the_spec_bundles_what_the_code_reads():
    spec = (Path(__file__).parent.parent / "packaging" / "auvren.spec").read_text(encoding="utf-8")
    for needed in ('"frontend" / "dist"', '"models" / "wakeword"', '"jarvis_home"',
                   '".env.example"', '"get_piper.ps1"', 'name="auvren-cli"', "console=False"):
        assert needed in spec
    assert app_paths.CLI_NAME.startswith("auvren-cli")
