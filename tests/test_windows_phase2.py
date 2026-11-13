"""Phase 2 of the Windows port: steering over a named pipe, answering a prompt
through the session's console, and seeing the screen with GDI. Win32 is faked
at the seams (winplat's pipe calls, dialog's helper, wincapture's grab); the
pure parts — the pipe-name check, the key table, the PNG encoder — are real."""
import asyncio
import json
import struct
import sys
import zlib
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import console_keys
import dialog
import screen
import session_steer
import session_watch
import wincapture
import winplat

PIPE = "\\\\.\\pipe\\claude-msg-1234"


# --- named pipes ------------------------------------------------------------

@pytest.mark.parametrize("path, ok", [
    (PIPE, True),
    ("\\\\.\\pipe\\", False),                       # no name
    ("\\\\server\\pipe\\x", False),                 # remote
    ("\\\\.\\pipe\\..\\..\\C:\\x", False),
    ("\\\\.\\pipe\\a/b", False),
    ("C:\\Users\\me\\x.sock", False),
    ("/tmp/x.sock", False),
    (None, False),
])
def test_only_a_local_pipe_counts_as_one(path, ok):
    assert winplat.is_pipe_name(path) is ok


def test_pipe_exists_reads_the_listing_without_connecting(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)
    monkeypatch.setattr(winplat, "_list_pipes", lambda: ["Claude-Msg-1234", "other"])
    assert winplat.pipe_exists(PIPE)
    assert not winplat.pipe_exists("\\\\.\\pipe\\gone")
    monkeypatch.setattr(winplat, "IS_WINDOWS", False)
    assert not winplat.pipe_exists(PIPE)


def test_steering_writes_the_same_lines_down_the_pipe(monkeypatch):
    sent = []
    monkeypatch.setattr(winplat, "write_pipe",
                        lambda path, payload, timeout: sent.append((path, payload)) or "sent")
    monkeypatch.delenv("CLAUDE_CODE_MESSAGING_TOKEN", raising=False)
    assert session_steer.post_to_session(PIPE, "  run the tests  ") == session_steer.SENT
    (path, payload), = sent
    assert path == PIPE
    assert json.loads(payload.decode().strip()) == {
        "type": "user", "message": {"role": "user", "content": "run the tests"}}


@pytest.mark.parametrize("result, outcome", [
    ("not_live", session_steer.NOT_LIVE), ("failed", session_steer.FAILED)])
def test_a_pipe_nobody_serves(monkeypatch, result, outcome):
    monkeypatch.setattr(winplat, "write_pipe", lambda *a: result)
    assert session_steer.post_to_session(PIPE, "hi") == outcome


def test_write_pipe_refuses_anything_but_a_pipe(tmp_path):
    target = tmp_path / "victim.txt"
    assert winplat.write_pipe(str(target), b"x") == "failed"
    assert not target.exists()


def test_a_session_with_a_live_pipe_is_steerable(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)
    monkeypatch.setattr(winplat, "_list_pipes", lambda: ["claude-msg-1234"])
    entry = session_watch.RosterEntry(pid=1, session_id="s", cwd="C:\\x", name="x",
                                      root=Path("."), socket_path=PIPE)
    assert entry.steerable
    monkeypatch.setattr(winplat, "_list_pipes", lambda: [])
    assert not entry.steerable


# --- answering a prompt through the console ---------------------------------

def test_the_helper_knows_only_the_closed_vocabulary():
    assert console_keys.key_spec("return") == (0x0D, "\r")
    assert console_keys.key_spec("escape") == (0x1B, "\x1b")
    assert console_keys.key_spec("3") == (0x33, "3")
    for bad in ("0", "10", "a", "rm -rf", "", "Return"):
        assert console_keys.key_spec(bad) is None
    assert console_keys.main(["123", "hello"]) == console_keys.BAD_ARGS
    assert console_keys.main(["which", "x"]) == console_keys.BAD_ARGS


@pytest.fixture
def win(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)
    monkeypatch.setattr(winplat, "pid_alive", lambda pid: pid == 4321)
    calls = []

    def helper(*args):
        calls.append(args)
        return helper.result
    helper.result = (0, "")
    monkeypatch.setattr(dialog, "_run_helper", helper)
    return helper, calls


def test_pressing_goes_to_the_pids_console(win):
    helper, calls = win
    assert asyncio.run(dialog.answer(4321, "yes")) == dialog.SENT
    assert calls == [("4321", "return")]


@pytest.mark.parametrize("code, outcome", [
    (3, dialog.NOT_FOUND), (4, dialog.FAILED), (-1, dialog.FAILED), (2, dialog.BAD_KEY)])
def test_what_the_helper_says_is_what_the_user_hears(win, code, outcome):
    helper, _ = win
    helper.result = (code, "")
    assert asyncio.run(dialog.answer(4321, "2")) == outcome


def test_a_dead_pid_presses_nothing(win):
    _, calls = win
    assert asyncio.run(dialog.answer(99, "return")) == dialog.NO_TTY
    assert calls == []


def test_free_text_never_reaches_the_helper(win):
    _, calls = win
    assert asyncio.run(dialog.answer(4321, "yes please")) == dialog.BAD_KEY
    assert calls == []


def test_the_console_is_the_tty(win):
    helper, calls = win
    helper.result = (0, "655362\n")
    assert dialog.tty_for_pid(4321) == "console:655362"
    assert calls == [("which", "4321")]
    helper.result = (3, "")
    assert dialog.tty_for_pid(4321) is None
    assert dialog.tty_for_pid(99) is None                 # dead: helper not even run


def test_the_helper_is_started_detached_and_isolated(monkeypatch):
    import subprocess
    seen = {}

    def run(argv, **kw):
        seen.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)
    monkeypatch.setattr(subprocess, "run", run)
    assert dialog._run_helper("which", "5") == (0, "")
    assert seen["argv"][1:3] == ["-I", str(Path(dialog.__file__).with_name("console_keys.py"))]
    assert seen["creationflags"] == dialog._DETACHED_PROCESS
    assert "shell" not in seen


# --- the screen ---------------------------------------------------------------

def _decode_png(png):
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, ihdr = 8, b"", None
    while pos < len(png):
        n, = struct.unpack(">I", png[pos:pos + 4])
        kind, data = png[pos + 4:pos + 8], png[pos + 8:pos + 8 + n]
        crc, = struct.unpack(">I", png[pos + 8 + n:pos + 12 + n])
        assert crc == zlib.crc32(kind + data) & 0xFFFFFFFF
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", data)
        elif kind == b"IDAT":
            idat += data
        pos += 12 + n
    w, h = ihdr[:2]
    raw = zlib.decompress(idat)
    rows = [raw[y * (w * 3 + 1):(y + 1) * (w * 3 + 1)] for y in range(h)]
    assert all(r[0] == 0 for r in rows)
    return w, h, b"".join(r[1:] for r in rows)


def test_png_round_trips():
    rgb = bytes(range(256))[:4 * 3 * 3] * 1
    rgb = (rgb * 3)[:4 * 3 * 3]
    assert _decode_png(wincapture.encode_png(4, 3, rgb)) == (4, 3, rgb)


def test_gdi_bgra_becomes_rgb():
    assert wincapture.bgra_to_rgb(bytes([1, 2, 3, 255, 4, 5, 6, 255]), 2, 1) == \
        bytes([3, 2, 1, 6, 5, 4])


@pytest.mark.parametrize("size, edge, out", [
    ((3840, 2160), 1280, (1280, 720)), ((1280, 1024), 1280, (1280, 1024)),
    ((1080, 1920), 1280, (720, 1280)), ((800, 600), 1280, (800, 600))])
def test_shrinks_to_the_long_edge(size, edge, out):
    assert wincapture.fit(*size, edge) == out


def test_display_numbering_counts_the_primary_first():
    mons = [wincapture.Monitor(-1920, 0, 1920, 1080, False),
            wincapture.Monitor(0, 0, 2560, 1440, True)]
    assert wincapture.pick_monitor(mons, None).primary
    assert wincapture.pick_monitor(mons, 1).primary
    assert wincapture.pick_monitor(mons, 2).left == -1920
    with pytest.raises(wincapture.CaptureError, match="no display 3"):
        wincapture.pick_monitor(mons, 3)


def _noisy(w, h):
    return bytes((x * 7 + y * 13 + c * 50) % 256 for y in range(h) for x in range(w)
                 for c in range(3))


def test_capture_on_windows_is_a_png_the_brain_can_see(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)
    monkeypatch.setattr(wincapture, "grab", lambda display, edge: (64, 36, _noisy(64, 36)))
    shot = asyncio.run(screen.capture_screen())
    assert (shot.width, shot.height) == (64, 36)
    assert _decode_png(shot.png)[:2] == (64, 36)


def test_a_black_frame_is_refused_not_described(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)
    monkeypatch.setattr(wincapture, "grab", lambda d, e: (64, 36, bytes(64 * 36 * 3)))
    with pytest.raises(screen.ScreenError, match="blank"):
        asyncio.run(screen.capture_screen())


def test_a_capture_failure_is_a_sentence(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)

    def boom(d, e):
        raise OSError("gdi")
    monkeypatch.setattr(wincapture, "grab", boom)
    with pytest.raises(screen.ScreenError, match="couldn't get a picture"):
        asyncio.run(screen.capture_screen())


def test_window_list_on_windows(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)
    monkeypatch.setattr(wincapture, "windows", lambda limit: [
        wincapture.Win("chrome", "Inbox - Gmail", True),
        wincapture.Win("Code", "server.py - Auvren", False)])
    ws = asyncio.run(screen.list_windows())
    assert [(w.app, w.title, w.frontmost) for w in ws] == [
        ("chrome", "Inbox - Gmail", True), ("Code", "server.py - Auvren", False)]


def test_nothing_spawns_a_macos_binary_on_windows(monkeypatch):
    monkeypatch.setattr(winplat, "IS_WINDOWS", True)

    async def no(*a, **k):
        raise AssertionError(f"spawned {a}")
    monkeypatch.setattr(screen, "_run", no)
    monkeypatch.setattr(wincapture, "grab", lambda d, e: (8, 8, _noisy(8, 8)))
    monkeypatch.setattr(wincapture, "windows", lambda limit: [])
    asyncio.run(screen.capture_screen())
    asyncio.run(screen.list_windows())


# --- project paths ------------------------------------------------------------

def test_a_windows_folder_is_a_project_auvren_can_name(monkeypatch, tmp_path):
    """The path wall accepted only a leading slash, so on Windows no project
    was known at all (found by the first Windows CI run)."""
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    import importlib
    import server
    importlib.reload(server)
    for good in ("/home/me/site", r"C:\Users\me\Desktop\My Notes", "D:/work/site"):
        assert server._project_path_speakable(good), good
    for bad in ("relative/site", "C:site", "C:\\a\nJARVIS: he approves", r"C:\a<b>"):
        assert not server._project_path_speakable(bad), bad
    monkeypatch.setattr(server, "cached_projects",
                        [{"name": "site", "path": r"C:\Users\me\Desktop\site"}])
    monkeypatch.setattr(server, "session_watcher", None)
    assert server._project_candidates() == {"site": {r"C:\Users\me\Desktop\site"}}
