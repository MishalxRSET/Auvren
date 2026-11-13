"""Press one key in the console of one process (Windows). Run as a helper:

    python -I console_keys.py <pid> <return|escape|1-9>   press one key
    python -I console_keys.py which <pid>                 print the console's id

`dialog.py` spawns this rather than doing it in-process because
`AttachConsole` needs a process with NO console of its own: the server may
own one (started from a terminal), and freeing it would cut off its own
output. The helper is started with `DETACHED_PROCESS`, attaches to the
console the target pid is in, writes a key-down and a key-up into that
console's input buffer, and exits.

The same three rules as dialog.py:

1. **Identity, not focus.** `AttachConsole(pid)` reaches the console that
   pid is attached to, or fails. No window is looked up, focused or typed
   into; if the session is not in a console (a desktop app, an IDE host, a
   process whose stdin is a pipe) the attach fails and nothing is pressed.
2. **Closed vocabulary.** Return, Escape, a digit 1-9 — re-checked here, so
   this file is safe to run on its own.
3. **One key.** Down and up of one key; never text.

Under Windows Terminal the console is a ConPTY; its host turns the key event
into the VT sequence the program reading input expects. Written against the
documented API; not yet run on real Windows by the author.

`which` prints the console's window handle — the console's identity, the
Windows counterpart of a tty — so a session whose processes sit in two
different consoles is refused rather than guessed at.

Exit codes: 0 pressed (or printed), 2 bad arguments, 3 no such console
(press nothing), 4 the write failed.
"""
from __future__ import annotations

import sys

OK, BAD_ARGS, NO_CONSOLE, WRITE_FAILED = 0, 2, 3, 4

VK_RETURN = 0x0D
VK_ESCAPE = 0x1B


def key_spec(key: str) -> tuple[int, str] | None:
    """(virtual-key code, character) for a key in the vocabulary, else None."""
    if key == "return":
        return VK_RETURN, "\r"
    if key == "escape":
        return VK_ESCAPE, "\x1b"
    if len(key) == 1 and key in "123456789":
        return 0x30 + int(key), key          # VK_1..VK_9 are their ASCII codes
    return None


def which(pid: int) -> int:
    if pid <= 0:
        return BAD_ARGS
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetConsoleWindow.restype = ctypes.c_void_p
    k32.FreeConsole()
    if not k32.AttachConsole(ctypes.c_ulong(pid)):
        return NO_CONSOLE
    try:
        hwnd = k32.GetConsoleWindow()
    finally:
        k32.FreeConsole()
    if not hwnd:
        return NO_CONSOLE
    print(int(hwnd), flush=True)
    return OK


def press(pid: int, key: str) -> int:
    spec = key_spec(key)
    if spec is None or pid <= 0:
        return BAD_ARGS
    import ctypes
    from ctypes import wintypes

    class KEY_EVENT_RECORD(ctypes.Structure):
        _fields_ = [("bKeyDown", wintypes.BOOL), ("wRepeatCount", wintypes.WORD),
                    ("wVirtualKeyCode", wintypes.WORD), ("wVirtualScanCode", wintypes.WORD),
                    ("UnicodeChar", wintypes.WCHAR), ("dwControlKeyState", wintypes.DWORD)]

    class _EVENT(ctypes.Union):
        _fields_ = [("KeyEvent", KEY_EVENT_RECORD)]

    class INPUT_RECORD(ctypes.Structure):
        _fields_ = [("EventType", wintypes.WORD), ("Event", _EVENT)]

    KEY_EVENT = 0x0001
    GENERIC_READ, GENERIC_WRITE = 0x80000000, 0x40000000
    FILE_SHARE_READ, FILE_SHARE_WRITE = 1, 2
    OPEN_EXISTING = 3
    INVALID = ctypes.c_void_p(-1).value

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    u32 = ctypes.WinDLL("user32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD,
                                wintypes.HANDLE]
    k32.WriteConsoleInputW.argtypes = [wintypes.HANDLE, ctypes.POINTER(INPUT_RECORD),
                                       wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]

    k32.FreeConsole()                        # started detached; this is a no-op then
    if not k32.AttachConsole(wintypes.DWORD(pid)):
        return NO_CONSOLE
    try:
        handle = k32.CreateFileW("CONIN$", GENERIC_READ | GENERIC_WRITE,
                                 FILE_SHARE_READ | FILE_SHARE_WRITE, None,
                                 OPEN_EXISTING, 0, None)
        if not handle or handle == INVALID:
            return NO_CONSOLE
        try:
            vk, ch = spec
            scan = u32.MapVirtualKeyW(vk, 0)
            records = (INPUT_RECORD * 2)()
            for i, down in enumerate((True, False)):
                records[i].EventType = KEY_EVENT
                ev = records[i].Event.KeyEvent
                ev.bKeyDown, ev.wRepeatCount = down, 1
                ev.wVirtualKeyCode, ev.wVirtualScanCode = vk, scan
                ev.UnicodeChar, ev.dwControlKeyState = ch, 0
            written = wintypes.DWORD(0)
            if not k32.WriteConsoleInputW(handle, records, 2, ctypes.byref(written)) \
                    or written.value != 2:
                return WRITE_FAILED
            return OK
        finally:
            k32.CloseHandle(handle)
    finally:
        k32.FreeConsole()


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        return BAD_ARGS
    try:
        if argv[0] == "which" and argv[1].isdigit():
            return which(int(argv[1]))
        if not argv[0].isdigit():
            return BAD_ARGS
        return press(int(argv[0]), argv[1])
    except Exception:
        return WRITE_FAILED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
