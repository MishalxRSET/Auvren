"""A global hotkey: press it anywhere in Windows and Auvren listens.

It does what saying "Hey Auvren" does — cuts him off if he is talking,
opens the listening window, and opens his window if it is closed — for when
the room is too noisy for the wake word, or you would rather not say it.

`AUVREN_HOTKEY` (default `ctrl+alt+space`; `off` disables) names it: any of
ctrl, alt, shift, win, then one key — a letter, a digit, F1–F24, space,
enter, tab, home, end, insert, delete, pause, or a key on the number pad
(`num0`…`num9`).

`RegisterHotKey` on a thread of its own, which owns the hotkey and pumps
its messages. If another program already holds the combination, Windows
refuses it and that is logged and shown in preflight — Auvren never takes
a hotkey from something else.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Callable, Optional

import winplat

log = logging.getLogger("jarvis.hotkey")

DEFAULT = "ctrl+alt+space"

MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
_MODS = {"ctrl": MOD_CONTROL, "control": MOD_CONTROL, "alt": MOD_ALT,
         "shift": MOD_SHIFT, "win": MOD_WIN, "windows": MOD_WIN}
_NAMED = {"space": 0x20, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "home": 0x24,
          "end": 0x23, "insert": 0x2D, "delete": 0x2E, "pause": 0x13,
          "pageup": 0x21, "pagedown": 0x22}
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012


class HotkeyError(ValueError):
    pass


def setting() -> str:
    return (os.getenv("AUVREN_HOTKEY") or DEFAULT).strip().lower()


def enabled() -> bool:
    return setting() not in ("off", "none", "0", "")


def parse(spec: str) -> tuple[int, int]:
    """'ctrl+alt+space' -> (modifiers, virtual-key code)."""
    parts = [p.strip() for p in spec.lower().replace(" ", "").split("+") if p.strip()]
    if not parts:
        raise HotkeyError("empty hotkey")
    *mods, key = parts
    m = 0
    for name in mods:
        if name not in _MODS:
            raise HotkeyError(f"unknown modifier {name!r}")
        m |= _MODS[name]
    if not m:
        raise HotkeyError("a hotkey needs at least one of ctrl, alt, shift or win")
    if key in _MODS:
        raise HotkeyError("the last part must be a key, not a modifier")
    if len(key) == 1 and (key.isalpha() or key.isdigit()):
        vk = ord(key.upper())
    elif key in _NAMED:
        vk = _NAMED[key]
    elif key.startswith("f") and key[1:].isdigit() and 1 <= int(key[1:]) <= 24:
        vk = 0x70 + int(key[1:]) - 1
    elif key.startswith("num") and key[3:].isdigit() and len(key) == 4:
        vk = 0x60 + int(key[3:])
    else:
        raise HotkeyError(f"unknown key {key!r}")
    return m, vk


def describe(spec: Optional[str] = None) -> str:
    """'Ctrl+Alt+Space', as a person would write it."""
    return "+".join(p.capitalize() if len(p) > 1 else p.upper()
                    for p in (spec or setting()).replace(" ", "").split("+"))


class HotkeyListener:
    """Owns one system-wide hotkey on its own thread. Windows only."""

    def __init__(self, on_press: Callable[[], None], spec: Optional[str] = None):
        self._on_press = on_press
        self.spec = spec or setting()
        self._thread: Optional[threading.Thread] = None
        self._thread_id = 0
        self._ready = threading.Event()
        self.problem: Optional[str] = None

    def start(self, timeout: float = 3.0) -> Optional[str]:
        """Register it. Returns None, or why it could not be."""
        if not winplat.IS_WINDOWS:
            return "global hotkeys are Windows-only"
        try:
            mods, vk = parse(self.spec)
        except HotkeyError as e:
            return f"AUVREN_HOTKEY: {e}"
        self._thread = threading.Thread(target=self._run, args=(mods, vk),
                                        name="auvren-hotkey", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        return self.problem

    def _run(self, mods: int, vk: int) -> None:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32")
        self._thread_id = kernel32.GetCurrentThreadId()
        if not user32.RegisterHotKey(None, 1, mods | MOD_NOREPEAT, vk):
            self.problem = (f"{describe(self.spec)} is already taken by another "
                            f"program (set AUVREN_HOTKEY to another)")
            self._ready.set()
            return
        self._ready.set()
        msg = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    try:
                        self._on_press()
                    except Exception:
                        log.warning("hotkey handler failed", exc_info=True)
        finally:
            user32.UnregisterHotKey(None, 1)

    def stop(self) -> None:
        if self._thread is None or not self._thread_id:
            return
        import ctypes
        ctypes.WinDLL("user32").PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
        self._thread.join(timeout=2)
        self._thread = None
