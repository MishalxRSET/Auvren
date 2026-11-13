"""Phase 3 of the build plan: the PC-control tools.

Web search, volume, brightness, system information, and opening apps,
folders and documents. Each is an allowlisted function with checked
arguments (the plan's first safety rule); the server's gate decides who may
call it. No new dependencies:

- **Web search**: DuckDuckGo's no-JavaScript results page over httpx,
  parsed with the stdlib HTML parser. No API key. The results are someone
  else's words, so the server wraps them untrusted and taints the turn.
- **Volume**: Windows Core Audio (`IAudioEndpointVolume`) called through
  `ctypes` COM vtables — what pycaw does, without pycaw.
- **Brightness**: the WMI `WmiMonitorBrightnessMethods` class through a
  FIXED PowerShell script; the level travels in an environment variable,
  never in the script text. Built-in laptop panels only — external monitors
  do not expose it, and that is said rather than pretended.
- **System info**: battery, memory, CPU, disk and uptime from kernel32
  (`GetSystemPowerStatus`, `GlobalMemoryStatusEx`, `GetSystemTimes`,
  `GetTickCount64`) and `shutil.disk_usage`.
- **Opening things**: an app is found among the user's own Start-menu
  shortcuts; a folder or document only inside the folders they allow
  (`AUVREN_FOLDERS`, default their Documents, Desktop, Downloads, Pictures,
  Music and Videos). A document must have a document extension: opening a
  `.bat` "to look at it" runs it, so programs and scripts are refused.

The Win32 parts were written against the documented API and are faked at
their seams in the tests; they have not yet been run on real Windows by the
port's author.
"""
from __future__ import annotations

import html
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, unquote, urlparse

import winplat


class ToolError(Exception):
    """A refusal or failure, as a sentence fit to be spoken."""


# ── web search ─────────────────────────────────────────────────────────────

SEARCH_URL = "https://html.duckduckgo.com/html/"
SEARCH_TIMEOUT = 12.0
MAX_RESULTS = 6


@dataclass
class Result:
    title: str
    url: str
    snippet: str


def _real_url(href: str) -> str:
    """DuckDuckGo sometimes links through its redirector (`/l/?uddg=`)."""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if parsed.netloc.endswith("duckduckgo.com") and parsed.path.startswith("/l/"):
        target = parse_qs(parsed.query).get("uddg", [""])[0]
        return unquote(target) if target else ""
    return href


class _ResultParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.results: list[Result] = []
        self._field: Optional[str] = None
        self._href = ""
        self._buf: list[str] = []
        self._title = self._url = ""
        self._ad = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = a.get("class") or ""
        if tag == "div" and " result " in f" {cls} ":
            self._ad = "result--ad" in cls
        if tag == "a" and ("result__a" in cls.split() or "result__snippet" in cls.split()):
            self._field = "title" if "result__a" in cls.split() else "snippet"
            self._href = a.get("href") or ""
            self._buf = []

    def handle_data(self, data):
        if self._field:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag != "a" or not self._field:
            return
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        if self._field == "title":
            self._title, self._url = text, _real_url(self._href)
        elif self._title and not self._ad:
            if self._url.startswith(("http://", "https://")):
                self.results.append(Result(self._title, self._url, text))
            self._title = self._url = ""
        self._field = None


def parse_results(page: str, limit: int = MAX_RESULTS) -> list[Result]:
    p = _ResultParser()
    p.feed(page)
    seen, out = set(), []
    for r in p.results:
        if r.url in seen:
            continue
        seen.add(r.url)
        out.append(r)
        if len(out) >= limit:
            break
    return out


async def web_search(query: str, client=None) -> list[Result]:
    import httpx
    query = " ".join(query.split())[:300]
    if not query:
        raise ToolError("What should I search for, sir?")
    own = client is None
    client = client or httpx.AsyncClient(timeout=SEARCH_TIMEOUT, follow_redirects=True)
    try:
        r = await client.post(SEARCH_URL, data={"q": query, "kl": "wt-wt"},
                              headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
        r.raise_for_status()
    except httpx.HTTPError:
        raise ToolError("I couldn't reach the web just now, sir.") from None
    finally:
        if own:
            await client.aclose()
    return parse_results(r.text)


# ── volume (Core Audio via ctypes COM) ──────────────────────────────────────

def _guid(s: str):
    import ctypes
    import uuid

    class GUID(ctypes.Structure):
        _fields_ = [("data", ctypes.c_ubyte * 16)]
    g = GUID()
    ctypes.memmove(g.data, uuid.UUID(s).bytes_le, 16)
    return g


def _method(ptr, index: int, restype, *argtypes):
    """Method `index` of a COM interface pointer, as a callable."""
    import ctypes
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    fn = proto(vtbl[index])
    return lambda *a: fn(ptr, *a)


class _Endpoint:
    """The default playback device's volume control. Windows only."""

    def __enter__(self):
        import ctypes
        ole32 = ctypes.OleDLL("ole32")
        self._ole32, self._vol = ole32, None
        try:
            ole32.CoInitializeEx(None, 0x2)                   # apartment threaded
            self._inited = True
        except OSError:
            self._inited = False                              # already, another model
        enum = ctypes.c_void_p()
        ole32.CoCreateInstance(ctypes.byref(_guid("BCDE0395-E52F-467C-8E3D-C4579291692E")),
                               None, 0x17,                    # CLSCTX_ALL
                               ctypes.byref(_guid("A95664D2-9614-4F35-A746-DE8DB63617E6")),
                               ctypes.byref(enum))
        device = ctypes.c_void_p()
        hr = _method(enum, 4, ctypes.c_long, ctypes.c_int, ctypes.c_int,
                     ctypes.POINTER(ctypes.c_void_p))(0, 1, ctypes.byref(device))
        _method(enum, 2, ctypes.c_ulong)()
        if hr != 0 or not device:
            raise ToolError("There's no speaker for me to turn up or down, sir.")
        vol = ctypes.c_void_p()
        _method(device, 3, ctypes.c_long, ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p))(
            ctypes.byref(_guid("5CDF2C82-841E-4546-9722-0CF74078229A")), 0x17, None,
            ctypes.byref(vol))
        _method(device, 2, ctypes.c_ulong)()
        self._vol = vol
        return self

    def get(self) -> tuple[int, bool]:
        import ctypes
        level, muted = ctypes.c_float(), ctypes.c_int()
        _method(self._vol, 9, ctypes.c_long, ctypes.POINTER(ctypes.c_float))(ctypes.byref(level))
        _method(self._vol, 15, ctypes.c_long, ctypes.POINTER(ctypes.c_int))(ctypes.byref(muted))
        return round(level.value * 100), bool(muted.value)

    def set_level(self, pct: int) -> None:
        import ctypes
        _method(self._vol, 7, ctypes.c_long, ctypes.c_float, ctypes.c_void_p)(pct / 100.0, None)

    def set_mute(self, mute: bool) -> None:
        import ctypes
        _method(self._vol, 14, ctypes.c_long, ctypes.c_int, ctypes.c_void_p)(int(mute), None)

    def __exit__(self, *exc):
        if getattr(self, "_vol", None):
            import ctypes
            _method(self._vol, 2, ctypes.c_ulong)()
        if self._inited:
            self._ole32.CoUninitialize()


def _endpoint():
    return _Endpoint()


def volume(level: Optional[int] = None, change: Optional[int] = None,
           mute: Optional[bool] = None) -> tuple[int, bool]:
    """Set and/or read the master volume. Returns (percent, muted) after."""
    if not winplat.IS_WINDOWS:
        raise ToolError("I can only work the volume on Windows, sir.")
    try:
        return _volume(level, change, mute)
    except ToolError:
        raise
    except OSError:
        raise ToolError("Windows wouldn't let me at the volume just now, sir.") from None


def _volume(level, change, mute) -> tuple[int, bool]:
    with _endpoint() as ep:
        current, muted = ep.get()
        target = None
        if level is not None:
            target = level
        elif change is not None:
            target = current + change
        if target is not None:
            ep.set_level(max(0, min(100, int(target))))
            if muted and mute is None:
                ep.set_mute(False)            # "volume to 40" means you want to hear it
        if mute is not None:
            ep.set_mute(bool(mute))
        return ep.get()


# ── brightness (WMI, fixed script) ──────────────────────────────────────────

_BRIGHTNESS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$want = $env:AUVREN_BRIGHTNESS
try {
  if ($want -ne $null -and $want -ne '') {
    $m = Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods
    Invoke-CimMethod -InputObject $m -MethodName WmiSetBrightness -Arguments @{Timeout=0; Brightness=[byte][int]$want} | Out-Null
  }
  (Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness | Select-Object -First 1).CurrentBrightness
} catch { Write-Output 'unsupported'; exit 3 }
"""


def _run_powershell(script: str, env_extra: dict) -> tuple[int, str]:
    env = dict(os.environ, **env_extra)
    try:
        out = subprocess.run([winplat.powershell_exe(), "-NoProfile", "-NonInteractive",
                              "-ExecutionPolicy", "Bypass", "-Command", script],
                             capture_output=True, text=True, timeout=15, env=env,
                             creationflags=winplat.no_window_flag())
    except (OSError, subprocess.TimeoutExpired):
        return -1, ""
    return out.returncode, out.stdout.strip()


def brightness(level: Optional[int] = None, change: Optional[int] = None) -> int:
    if not winplat.IS_WINDOWS:
        raise ToolError("I can only work the brightness on Windows, sir.")
    want = None
    if change is not None and level is None:
        code, out = _run_powershell(_BRIGHTNESS_SCRIPT, {"AUVREN_BRIGHTNESS": ""})
        if code != 0 or not out.strip().isdigit():
            raise ToolError("This screen won't let me change its brightness, sir — "
                            "an external monitor usually doesn't.")
        level = int(out.strip()) + change
    if level is not None:
        want = str(max(0, min(100, int(level))))
    code, out = _run_powershell(_BRIGHTNESS_SCRIPT, {"AUVREN_BRIGHTNESS": want or ""})
    last = out.strip().splitlines()[-1] if out.strip() else ""
    if code != 0 or not last.isdigit():
        raise ToolError("This screen won't let me change its brightness, sir — "
                        "an external monitor usually doesn't.")
    return int(last)


# ── system info ─────────────────────────────────────────────────────────────

@dataclass
class SysInfo:
    battery: Optional[int] = None         # percent, None = no battery
    plugged_in: Optional[bool] = None
    memory_used: Optional[float] = None   # GB
    memory_total: Optional[float] = None
    cpu: Optional[int] = None             # percent over a short sample
    disk_free: Optional[float] = None     # GB on the system drive
    disk_total: Optional[float] = None
    uptime_hours: Optional[float] = None


def _win_sysinfo(info: SysInfo) -> None:
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32")

    class POWER(ctypes.Structure):
        _fields_ = [("ACLineStatus", ctypes.c_ubyte), ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", wintypes.DWORD), ("BatteryFullLifeTime", wintypes.DWORD)]
    p = POWER()
    if k32.GetSystemPowerStatus(ctypes.byref(p)):
        if p.BatteryFlag != 128 and p.BatteryLifePercent <= 100:     # 128: no battery
            info.battery = p.BatteryLifePercent
        if p.ACLineStatus in (0, 1):
            info.plugged_in = p.ACLineStatus == 1

    class MEM(ctypes.Structure):
        _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    m = MEM()
    m.dwLength = ctypes.sizeof(MEM)
    if k32.GlobalMemoryStatusEx(ctypes.byref(m)):
        info.memory_total = m.ullTotalPhys / 2**30
        info.memory_used = (m.ullTotalPhys - m.ullAvailPhys) / 2**30

    def times():
        idle, kern, user = (wintypes.FILETIME() for _ in range(3))
        k32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user))
        f = lambda t: (t.dwHighDateTime << 32) | t.dwLowDateTime   # noqa: E731
        return f(idle), f(kern) + f(user)          # kernel time includes idle
    i1, t1 = times()
    time.sleep(0.25)
    i2, t2 = times()
    if t2 > t1:
        info.cpu = round(100 * (1 - (i2 - i1) / (t2 - t1)))
    k32.GetTickCount64.restype = ctypes.c_ulonglong
    info.uptime_hours = k32.GetTickCount64() / 3_600_000


def system_info() -> SysInfo:
    info = SysInfo()
    if winplat.IS_WINDOWS:
        _win_sysinfo(info)
    drive = Path(os.environ.get("SystemDrive", "C:") + "\\") if winplat.IS_WINDOWS else Path("/")
    try:
        du = shutil.disk_usage(drive)
        info.disk_free, info.disk_total = du.free / 2**30, du.total / 2**30
    except OSError:
        pass
    return info


def describe(info: SysInfo) -> str:
    """Facts for the brain to put into one spoken sentence."""
    parts = []
    if info.battery is not None:
        state = "" if info.plugged_in is None else (" and charging" if info.plugged_in
                                                     else " on battery")
        parts.append(f"battery {info.battery}%{state}")
    elif info.plugged_in:
        parts.append("on mains power (no battery)")
    if info.cpu is not None:
        parts.append(f"CPU {info.cpu}% busy")
    if info.memory_total:
        parts.append(f"memory {info.memory_used:.1f} of {info.memory_total:.0f} GB in use")
    if info.disk_total:
        parts.append(f"{info.disk_free:.0f} GB free of {info.disk_total:.0f} GB on the system drive")
    if info.uptime_hours is not None:
        h = info.uptime_hours
        parts.append(f"up {h / 24:.1f} days" if h >= 48 else f"up {h:.1f} hours")
    return "; ".join(parts) or "nothing I could read"


# ── opening apps, folders and documents ─────────────────────────────────────

DOCUMENT_SUFFIXES = frozenset("""
.pdf .txt .md .rtf .doc .docx .odt .xls .xlsx .csv .ods .ppt .pptx .odp
.png .jpg .jpeg .gif .bmp .webp .svg .mp3 .wav .m4a .flac .ogg .mp4 .mkv .avi
.mov .webm .epub .html .htm .json .xml .java .py .c .cpp .h .js .ts .ipynb
""".split())


def allowed_folders() -> list[Path]:
    raw = (os.getenv("AUVREN_FOLDERS") or "").strip()
    if raw:
        return [Path(p.strip()).expanduser() for p in raw.split(os.pathsep) if p.strip()]
    home = Path.home()
    found = [home / d for d in ("Documents", "Desktop", "Downloads", "Pictures", "Music", "Videos")]
    found += [Path(p) for p in (os.getenv("NOTES_DIRS") or "").split(os.pathsep) if p.strip()]
    return found


def _inside(path: Path, roots: list[Path]) -> bool:
    try:
        real = path.resolve(strict=True)
    except OSError:
        return False
    for root in roots:
        try:
            real.relative_to(root.resolve())
            return True
        except (OSError, ValueError):
            continue
    return False


def _words(s: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", s.lower())


def _score(name: str, query: str) -> float:
    """How well a file or shortcut name matches what was said. 0 = not at all."""
    n, q = _words(name), _words(query)
    if not q or not n:
        return 0.0
    if n == q:
        return 3.0
    joined, qj = "".join(n), "".join(q)
    if joined.startswith(qj):
        return 2.0
    hits = sum(1 for w in q if any(x.startswith(w) for x in n))
    return hits / len(q) if hits == len(q) else 0.0


def find_path(name: str, want_dir: bool, roots: Optional[list[Path]] = None,
              max_depth: int = 4, max_entries: int = 20000) -> Optional[Path]:
    """The best match for a spoken file or folder name inside the allowed
    folders. Shallow and bounded: it is a voice command, not a disk index."""
    roots = [r for r in (roots if roots is not None else allowed_folders()) if r.is_dir()]
    best, best_score, seen = None, 0.0, 0
    for root in roots:
        if want_dir and _score(root.name, name) > best_score:
            best, best_score = root, _score(root.name, name)
        stack = [(root, 0)]
        while stack and seen < max_entries:
            folder, depth = stack.pop()
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            for e in entries:
                seen += 1
                if e.name.startswith((".", "~$")):
                    continue
                is_dir = e.is_dir(follow_symlinks=False)
                if is_dir and depth < max_depth:
                    stack.append((Path(e.path), depth + 1))
                if is_dir != want_dir:
                    continue
                stem = e.name if is_dir else Path(e.name).stem
                s = _score(stem, name)
                if s > best_score:
                    best, best_score = Path(e.path), s
    return best


def _explorer(target: Path) -> None:
    """Hand a folder or a document to Explorer — exec'd directly, never a shell."""
    subprocess.Popen([_explorer_exe(), str(target)], creationflags=winplat.no_window_flag())


def _explorer_exe() -> str:
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
    return str(Path(windir) / "explorer.exe")


def open_path(name: str, kind: str) -> Path:
    """Open a folder or a document the user named. Returns what was opened."""
    if not winplat.IS_WINDOWS:
        raise ToolError("I can only open things on Windows, sir.")
    want_dir = kind == "folder"
    roots = allowed_folders()
    found = find_path(name, want_dir, roots)
    if found is None or not _inside(found, roots):
        raise ToolError(f"I couldn't find a {kind} called that in your folders, sir.")
    if not want_dir and found.suffix.lower() not in DOCUMENT_SUFFIXES:
        raise ToolError("That's a program or a script, sir, not a document — I don't "
                        "open those, because opening one runs it.")
    if winplat.is_reparse_point(found):
        raise ToolError("That one is a link to somewhere else, sir, so I've left it.")
    _explorer(found)
    return found


def start_menu_dirs() -> list[Path]:
    dirs = []
    for var in ("APPDATA", "ProgramData"):
        base = os.environ.get(var)
        if base:
            dirs.append(Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs")
    return dirs


def find_app(name: str, dirs: Optional[list[Path]] = None) -> Optional[Path]:
    """A Start-menu shortcut whose name matches. Uninstallers never match."""
    best, best_score = None, 0.0
    for d in (dirs if dirs is not None else start_menu_dirs()):
        if not d.is_dir():
            continue
        for lnk in d.rglob("*.lnk"):
            stem = lnk.stem
            if re.search(r"uninstall|remove|readme|help|documentation", stem, re.I):
                continue
            s = _score(stem, name)
            if s > best_score or (s == best_score and best is not None
                                  and len(stem) < len(best.stem)):
                if s > 0:
                    best, best_score = lnk, s
    return best


def open_app(name: str) -> str:
    if not winplat.IS_WINDOWS:
        raise ToolError("I can only open apps on Windows, sir.")
    lnk = find_app(name)
    if lnk is None:
        raise ToolError("I couldn't find an app by that name in your Start menu, sir.")
    _explorer(lnk)                     # Explorer resolves the shortcut as a click would
    return lnk.stem


def clean_snippet(text: str, limit: int = 300) -> str:
    return html.unescape(text)[:limit]
