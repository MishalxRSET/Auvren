"""Seeing the screen on Windows: one picture of one display, and the window list.

The Windows half of `screen.py`, with no subprocess and no dependency:
GDI through `ctypes` for the pixels, `zlib` for the PNG, `EnumWindows` for
the list. Everything `screen.py` promises still holds — called only on a
turn the user drove, never on a timer, never written to disk (the pixels go
from a GDI bitmap straight into the PNG bytes in memory).

The capture is shrunk BY GDI (`StretchBlt` in HALFTONE mode, which averages
rather than drops pixels), so a 4K screen is never copied out at full size.
The thread is made per-monitor DPI aware for the capture, otherwise a scaled
display (125%, 150%) is captured as a blurred, virtualised image of itself.

The pure parts — `fit`, `bgra_to_rgb`, `encode_png`, `sample` — are tested
on any OS; the `ctypes` parts are reached only on Windows and were written
against the documented API, not yet run on real Windows by the author.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path


class CaptureError(Exception):
    """The message is meant to be spoken."""


@dataclass
class Monitor:
    left: int
    top: int
    width: int
    height: int
    primary: bool


@dataclass
class Win:
    app: str
    title: str
    frontmost: bool


# ── pure ──────────────────────────────────────────────────────────────────

def fit(width: int, height: int, max_edge: int) -> tuple[int, int]:
    """The size to shrink to so the longer edge is at most `max_edge`."""
    if width <= 0 or height <= 0:
        raise ValueError("empty display")
    scale = min(1.0, max_edge / max(width, height))
    return max(1, round(width * scale)), max(1, round(height * scale))


def bgra_to_rgb(buf: bytes, width: int, height: int) -> bytes:
    """GDI's top-down 32-bit BGRA rows to packed RGB."""
    n = width * height
    if len(buf) < n * 4:
        raise ValueError("short bitmap")
    rgb = bytearray(n * 3)
    rgb[0::3] = buf[2:n * 4:4]
    rgb[1::3] = buf[1:n * 4:4]
    rgb[2::3] = buf[0:n * 4:4]
    return bytes(rgb)


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    """An 8-bit RGB PNG, stdlib only."""
    stride = width * 3
    raw = b"".join(b"\x00" + rgb[y * stride:(y + 1) * stride] for y in range(height))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + kind + data
                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))

    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 6))
            + chunk(b"IEND", b""))


def sample(rgb: bytes, width: int, height: int, edge: int) -> list[tuple[int, int, int]]:
    """A coarse grid of pixels, for the blank-frame check."""
    out = []
    for gy in range(edge):
        y = min(height - 1, gy * height // edge)
        for gx in range(edge):
            x = min(width - 1, gx * width // edge)
            i = (y * width + x) * 3
            out.append((rgb[i], rgb[i + 1], rgb[i + 2]))
    return out


def pick_monitor(monitors: list[Monitor], display: int | None) -> Monitor:
    """None: the primary display. N: the Nth, counting the primary as 1 —
    the same numbering `screencapture -D` uses on the Mac."""
    if not monitors:
        raise CaptureError("I can't find a display to look at, sir")
    ordered = sorted(monitors, key=lambda m: (not m.primary, m.left, m.top))
    if display is None:
        return ordered[0]
    if not 1 <= display <= len(ordered):
        raise CaptureError(f"there's no display {display}, sir — I can see "
                           f"{len(ordered)}")
    return ordered[display - 1]


# ── Windows ───────────────────────────────────────────────────────────────

_DPI_PER_MONITOR_V2 = -4


def _api():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, res in (("GetDC", wintypes.HDC), ("CreateCompatibleDC", wintypes.HDC),
                      ("CreateDIBSection", wintypes.HBITMAP),
                      ("SelectObject", wintypes.HGDIOBJ),
                      ("GetForegroundWindow", wintypes.HWND),
                      ("SetThreadDpiAwarenessContext", ctypes.c_void_p)):
        for lib in (user32, gdi32):
            fn = getattr(lib, name, None)
            if fn is not None:
                fn.restype = res
    user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.SetStretchBltMode.argtypes = [wintypes.HDC, ctypes.c_int]
    gdi32.SetBrushOrgEx.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
    gdi32.StretchBlt.argtypes = [wintypes.HDC] + [ctypes.c_int] * 4 + \
        [wintypes.HDC] + [ctypes.c_int] * 4 + [wintypes.DWORD]
    return ctypes, wintypes, user32, gdi32, kernel32


def _monitors(ctypes, wintypes, user32) -> list[Monitor]:
    class MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    found: list[Monitor] = []
    PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC,
                              ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def each(hmon, _hdc, _rect, _lp):
        info = MONITORINFO()
        info.cbSize = ctypes.sizeof(MONITORINFO)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            r = info.rcMonitor
            found.append(Monitor(r.left, r.top, r.right - r.left, r.bottom - r.top,
                                 bool(info.dwFlags & 1)))
        return True

    user32.EnumDisplayMonitors(None, None, PROC(each), 0)
    return found


def grab(display: int | None, max_edge: int) -> tuple[int, int, bytes]:
    """(width, height, RGB) of one display, already shrunk. Windows only."""
    ctypes, wintypes, user32, gdi32, _k = _api()

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG),
                    ("biHeight", wintypes.LONG), ("biPlanes", wintypes.WORD),
                    ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                    ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                    ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                    ("biClrImportant", wintypes.DWORD)]

    previous = user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(_DPI_PER_MONITOR_V2))
    screen = mem = bitmap = old = None
    try:
        mon = pick_monitor(_monitors(ctypes, wintypes, user32), display)
        tw, th = fit(mon.width, mon.height, max_edge)
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        if not screen or not mem:
            raise CaptureError("I couldn't get a picture of your screen, sir")
        header = BITMAPINFOHEADER()
        header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        header.biWidth, header.biHeight = tw, -th          # negative: top-down rows
        header.biPlanes, header.biBitCount = 1, 32
        bits = ctypes.c_void_p()
        bitmap = gdi32.CreateDIBSection(mem, ctypes.byref(header), 0,
                                        ctypes.byref(bits), None, 0)
        if not bitmap or not bits.value:
            raise CaptureError("I couldn't get a picture of your screen, sir")
        old = gdi32.SelectObject(mem, bitmap)
        gdi32.SetStretchBltMode(mem, 4)                    # HALFTONE: averages
        gdi32.SetBrushOrgEx(mem, 0, 0, None)
        SRCCOPY, CAPTUREBLT = 0x00CC0020, 0x40000000
        if not gdi32.StretchBlt(mem, 0, 0, tw, th, screen, mon.left, mon.top,
                                mon.width, mon.height, SRCCOPY | CAPTUREBLT):
            raise CaptureError("I couldn't get a picture of your screen, sir — "
                               "it may be locked")
        gdi32.GdiFlush()
        return tw, th, bgra_to_rgb(ctypes.string_at(bits.value, tw * th * 4), tw, th)
    finally:
        if old:
            gdi32.SelectObject(mem, old)
        if bitmap:
            gdi32.DeleteObject(bitmap)
        if mem:
            gdi32.DeleteDC(mem)
        if screen:
            user32.ReleaseDC(None, screen)
        if previous:
            user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(previous))


def windows(limit: int) -> list[Win]:
    """Visible top-level windows with a title, front one first. Windows only.

    Skipped: tool windows, owned popups, and "cloaked" windows (suspended
    Store apps and windows on another virtual desktop report as visible
    but are not on screen)."""
    ctypes, wintypes, user32, _g, kernel32 = _api()
    dwmapi = ctypes.WinDLL("dwmapi")
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindow.restype = wintypes.HWND
    kernel32.OpenProcess.restype = wintypes.HANDLE
    front = user32.GetForegroundWindow()
    found: list[tuple[bool, Win]] = []
    names: dict[int, str] = {}

    def app_name(pid: int) -> str:
        if pid not in names:
            name = ""
            h = kernel32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
            if h:
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    size = wintypes.DWORD(len(buf))
                    if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                        name = Path(buf.value).stem
                finally:
                    kernel32.CloseHandle(h)
            names[pid] = name or "unknown"
        return names[pid]

    PROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def each(hwnd, _lp):
        if not user32.IsWindowVisible(hwnd) or user32.GetWindow(hwnd, 4):   # GW_OWNER
            return True
        if user32.GetWindowLongW(hwnd, -20) & 0x80:                        # WS_EX_TOOLWINDOW
            return True
        cloaked = wintypes.DWORD(0)
        dwmapi.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), 4)   # DWMWA_CLOAKED
        if cloaked.value:
            return True
        n = user32.GetWindowTextLengthW(hwnd)
        if n <= 0:
            return True
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        is_front = bool(front) and hwnd == front
        found.append((is_front, Win(app=app_name(pid.value), title=buf.value.strip(),
                                    frontmost=is_front)))
        return True

    user32.EnumWindows(PROC(each), 0)
    found.sort(key=lambda fw: not fw[0])                    # stable: front first
    return [w for _f, w in found if w.title][:limit]
