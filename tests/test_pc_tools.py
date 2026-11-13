"""Phase 3: the PC-control tools — web search (parsed from a real DuckDuckGo
results page, trimmed), volume, brightness, system info, opening apps,
folders and documents, and timers/reminders. Win32 is faked at the seams
(`_endpoint`, `_run_powershell`, `_explorer`)."""
import asyncio
import importlib
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import pc_tools
import reminders
import winplat

FIXTURE = Path(__file__).parent / "fixtures" / "ddg_results.html"


# --- web search --------------------------------------------------------------

def test_results_from_a_real_page_without_the_ad():
    rs = pc_tools.parse_results(FIXTURE.read_text(encoding="utf-8"))
    assert rs[0].title == "Zener diode - Wikipedia"
    assert rs[0].url == "https://en.wikipedia.org/wiki/Zener_diode"
    assert "Zener" in rs[0].snippet and "<b>" not in rs[0].snippet
    assert not any("ads.example" in r.url for r in rs)


def test_redirect_links_are_unwrapped():
    rs = pc_tools.parse_results(FIXTURE.read_text(encoding="utf-8"))
    assert rs[-1].url == "https://example.org/zener?a=1" and rs[-1].title == "Zener & friends"


def test_search_posts_the_query_and_says_when_offline():
    seen = {}

    def handler(request):
        seen["body"] = request.content.decode()
        return httpx.Response(200, text=FIXTURE.read_text(encoding="utf-8"))
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    rs = asyncio.run(pc_tools.web_search("  zener   diode ", client=client))
    assert "q=zener+diode" in seen["body"] and len(rs) == 4

    def down(request):
        raise httpx.ConnectError("no network")
    client = httpx.AsyncClient(transport=httpx.MockTransport(down))
    with pytest.raises(pc_tools.ToolError, match="reach the web"):
        asyncio.run(pc_tools.web_search("x", client=client))
    with pytest.raises(pc_tools.ToolError):
        asyncio.run(pc_tools.web_search("   "))


# --- volume and brightness ---------------------------------------------------

class FakeEndpoint:
    def __init__(self, level=50, muted=False):
        self.level, self.muted = level, muted

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def get(self):
        return self.level, self.muted

    def set_level(self, pct):
        self.level = pct

    def set_mute(self, m):
        self.muted = m


@pytest.fixture
def windows(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)


def test_volume_level_change_and_mute(windows, monkeypatch):
    ep = FakeEndpoint(50, muted=True)
    monkeypatch.setattr(pc_tools, "_endpoint", lambda: ep)
    assert pc_tools.volume(level=40) == (40, False), "setting a level unmutes"
    assert pc_tools.volume(change=-60) == (0, False), "clamped at zero"
    assert pc_tools.volume(change=150) == (100, False)
    assert pc_tools.volume(mute=True) == (100, True)
    assert pc_tools.volume() == (100, True), "no arguments: just report"


def test_volume_failure_is_a_sentence(windows, monkeypatch):
    class Broken(FakeEndpoint):
        def __enter__(self):
            raise OSError("com")
    monkeypatch.setattr(pc_tools, "_endpoint", lambda: Broken())
    with pytest.raises(pc_tools.ToolError, match="volume"):
        pc_tools.volume(level=10)


def test_off_windows_it_says_so(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", False)
    for fn in (lambda: pc_tools.volume(level=1), lambda: pc_tools.brightness(level=1),
               lambda: pc_tools.open_app("x"), lambda: pc_tools.open_path("x", "file")):
        with pytest.raises(pc_tools.ToolError, match="Windows"):
            fn()


def test_brightness_level_travels_in_the_environment(windows, monkeypatch):
    calls = []

    def ps(script, env):
        calls.append((script, env))
        return 0, "70" if env["AUVREN_BRIGHTNESS"] == "" else env["AUVREN_BRIGHTNESS"]
    monkeypatch.setattr(pc_tools, "_run_powershell", ps)
    assert pc_tools.brightness(level=35) == 35
    assert calls[-1][1] == {"AUVREN_BRIGHTNESS": "35"}
    assert all(s is pc_tools._BRIGHTNESS_SCRIPT for s, _ in calls), "the script never changes"
    assert pc_tools.brightness(change=20) == 90


def test_an_external_monitor_says_so(windows, monkeypatch):
    monkeypatch.setattr(pc_tools, "_run_powershell", lambda s, e: (3, "unsupported"))
    with pytest.raises(pc_tools.ToolError, match="external monitor"):
        pc_tools.brightness(level=50)


def test_system_info_reads_as_a_sentence():
    info = pc_tools.SysInfo(battery=42, plugged_in=False, memory_used=9.3, memory_total=16,
                            cpu=12, disk_free=120, disk_total=476, uptime_hours=5.5)
    text = pc_tools.describe(info)
    assert text.startswith("battery 42% on battery") and "9.3 of 16 GB" in text
    assert "120 GB free" in text and "up 5.5 hours" in text
    assert pc_tools.describe(pc_tools.SysInfo()) == "nothing I could read"
    assert pc_tools.system_info().disk_total, "the disk is readable anywhere"


# --- opening things -----------------------------------------------------------

@pytest.fixture
def folders(tmp_path, monkeypatch, windows):
    docs = tmp_path / "Documents"
    (docs / "Sem 3" / "DSA").mkdir(parents=True)
    (docs / "Sem 3" / "DSA" / "Module 3 Trees.pdf").write_bytes(b"%PDF")
    (docs / "Sem 3" / "run me.bat").write_text("echo hi", encoding="utf-8")
    (docs / "Sem 3" / "notes.txt").write_text("x", encoding="utf-8")
    outside = tmp_path / "Secret"
    outside.mkdir()
    (outside / "Module 3 Trees.pdf").write_bytes(b"%PDF")
    monkeypatch.setenv("AUVREN_FOLDERS", str(docs))
    opened = []
    monkeypatch.setattr(pc_tools, "_explorer", opened.append)
    return docs, opened


def test_open_a_document_by_what_it_is_called(folders):
    docs, opened = folders
    got = pc_tools.open_path("module 3 trees", "file")
    assert got == docs / "Sem 3" / "DSA" / "Module 3 Trees.pdf" and opened == [got]


def test_open_a_folder(folders):
    docs, opened = folders
    assert pc_tools.open_path("DSA", "folder") == docs / "Sem 3" / "DSA"


def test_a_script_is_never_opened(folders):
    _, opened = folders
    with pytest.raises(pc_tools.ToolError, match="runs it"):
        pc_tools.open_path("run me", "file")
    assert opened == []


def test_nothing_outside_the_allowed_folders(folders, monkeypatch, tmp_path):
    _, opened = folders
    with pytest.raises(pc_tools.ToolError, match="couldn't find"):
        pc_tools.open_path("secret", "folder")
    assert opened == []


def test_apps_come_from_the_start_menu_and_never_an_uninstaller(tmp_path, monkeypatch, windows):
    sm = tmp_path / "Programs"
    (sm / "Spotify").mkdir(parents=True)
    for name in ("Spotify.lnk", "Uninstall Spotify.lnk"):
        (sm / "Spotify" / name).write_bytes(b"L")
    (sm / "Visual Studio Code.lnk").write_bytes(b"L")
    monkeypatch.setattr(pc_tools, "start_menu_dirs", lambda: [sm])
    opened = []
    monkeypatch.setattr(pc_tools, "_explorer", opened.append)
    assert pc_tools.open_app("spotify") == "Spotify"
    assert opened == [sm / "Spotify" / "Spotify.lnk"]
    assert pc_tools.find_app("visual studio", [sm]).stem == "Visual Studio Code"
    with pytest.raises(pc_tools.ToolError, match="Start menu"):
        pc_tools.open_app("photoshop")


# --- timers and reminders ----------------------------------------------------

@pytest.fixture
def store(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    return reminders


NOW = datetime(2026, 11, 8, 16, 0)


def test_when_understands_minutes_and_clock_times(store):
    assert store.when(in_minutes=10, now=NOW) == NOW + timedelta(minutes=10)
    assert store.when(at="17:30", now=NOW) == datetime(2026, 11, 8, 17, 30)
    assert store.when(at="09:00", now=NOW) == datetime(2026, 11, 9, 9, 0), "past: tomorrow"
    assert store.when(at="9:00", date="2026-11-12", now=NOW) == datetime(2026, 11, 12, 9, 0)
    for bad in (dict(at="25:00"), dict(at="soon"), dict(in_minutes=-5), dict(),
                dict(at="9:00", date="2026-01-01"), dict(at="9:00", date="tuesday")):
        with pytest.raises(store.ReminderError):
            store.when(now=NOW, **bad)


def test_due_once_and_survives_a_restart(store):
    store.add(datetime.now() - timedelta(seconds=1), "call mum")
    store.add(datetime.now() + timedelta(hours=1), "submit DSA lab")
    importlib.reload(store)                                  # "a restart"
    fired = store.due()
    assert [r.text for r in fired] == ["call mum"]
    assert store.due() == [], "said once"
    assert [r.text for r in store.pending()] == ["submit DSA lab"]


def test_cancel_by_words_timer_or_all(store):
    store.add(datetime.now() + timedelta(hours=1), "call mum")
    store.add(datetime.now() + timedelta(hours=2), "submit DSA lab")
    store.add(datetime.now() + timedelta(minutes=5), "", kind="timer")
    assert [r.kind for r in store.cancel("timer")] == ["timer"]
    assert [r.text for r in store.cancel("the mum one")] == ["call mum"]
    assert store.cancel("photosynthesis") == []
    assert len(store.cancel("all")) == 1 and store.pending() == []


def test_how_they_are_said():
    now = datetime(2026, 11, 8, 16, 0)
    assert reminders.say_time(datetime(2026, 11, 8, 17, 30).timestamp(), now) == "5:30 pm"
    assert reminders.say_time(datetime(2026, 11, 9, 7, 0).timestamp(), now) == "tomorrow at 7 am"
    assert reminders.say_time(datetime(2026, 11, 8, 0, 5).timestamp(), now) == "12:05 am"
    assert reminders.say_duration(600) == "10 minutes"
    assert reminders.say_duration(5400) == "1 hour 30 minutes"
    t = time.time()
    timer = reminders.Reminder(1, t, "pasta", "timer", t - 600)
    assert reminders.announcement(timer, now=t) == "Your pasta timer is up, sir — 10 minutes."
    late = reminders.Reminder(2, t - 3600, "call mum", "reminder", t - 7200)
    assert "I wasn't running then" in reminders.announcement(late, now=t)


# --- the server ----------------------------------------------------------------

@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    import server as srv
    importlib.reload(srv)
    return srv


def _brain(origin="user"):
    return SimpleNamespace(current_origin=origin, turn_untrusted_source=None,
                           turn_is_tainted=False, generation_untrusted_source=None,
                           mark_untrusted=lambda *a, **k: None, current_channel="voice")


def test_changing_the_machine_needs_the_user(server, monkeypatch):
    monkeypatch.setattr(server, "brain_instance", _brain(origin="system"))
    for tool in ("set_volume", "set_brightness", "open_app", "open_file", "open_folder",
                 "set_timer", "set_reminder", "cancel_reminder", "web_search"):
        reply = asyncio.run(server.run_tool_call(tool, {"name": "x", "level": 5}))
        assert "only do that when you ask" in str(reply), tool


def test_every_new_tool_is_offered_to_both_brains(server):
    import jarvis_mcp
    import local_brain
    new = {"web_search", "set_volume", "set_brightness", "system_info", "open_app",
           "open_folder", "open_file", "set_timer", "set_reminder", "list_reminders",
           "cancel_reminder"}
    assert new <= {s["name"] for s in jarvis_mcp.TOOL_SPECS}
    assert new <= set(local_brain.LOCAL_TOOLS) and new <= set(server.TOOL_HANDLERS)
    assert server.TAINTING_TOOLS["web_search"] == "a web page"


def test_search_results_arrive_wrapped(server, monkeypatch):
    async def fake(query):
        return pc_tools.parse_results(FIXTURE.read_text(encoding="utf-8"))
    monkeypatch.setattr(pc_tools, "web_search", fake)
    out = asyncio.run(server.tool_web_search({"query": "zener"}))
    assert "<session-output" in out and "Zener diode - Wikipedia" in out
    assert out.index("<session-output") < out.index("Zener diode - Wikipedia")


def test_a_timer_said_back_and_then_said_when_due(server, monkeypatch):
    assert server.tool_set_timer({"minutes": 10, "label": "pasta"}) == "Timer set for 10 minutes."
    assert "remind you" in server.tool_set_reminder({"text": "call mum", "in_minutes": 30})
    assert "call mum" in server.tool_list_reminders({})
    said = []

    class Speech:
        async def say(self, line, priority):
            said.append(line)
    monkeypatch.setattr(server, "speech", Speech())
    monkeypatch.setattr(server, "voice_clients", {object()})
    t = time.time()
    asyncio.run(server._say_reminder(reminders.Reminder(1, t, "call mum", "reminder", t - 60)))
    assert said == ["A reminder, sir: call mum."]


def test_volume_tool_reports_the_new_level(server, monkeypatch):
    monkeypatch.setattr(pc_tools, "volume", lambda level, change, mute: (40, False))
    assert asyncio.run(server.tool_set_volume({"level": "40"})) == "Volume is now 40%."
    assert "number" in asyncio.run(server.tool_set_volume({"level": "loud"}))
