"""Running from source, or as the packed Auvren.exe — the one place that knows.

From source nothing changes: data in `<repo>/data`, `.env` in the repo, and
helpers started as `python <script>`.

Packed (PyInstaller, one folder), three things differ:

- **Where things are written.** The install folder is read-only (Program
  Files), so `auvren_app.py` points `JARVIS_DATA_DIR` at
  `%LOCALAPPDATA%\\Auvren\\data` and `JARVIS_ENV_FILE` at
  `%LOCALAPPDATA%\\Auvren\\.env` before anything else is imported. Every
  module already honours those two.
- **Bundled files** (the built page, the wake-word model, `jarvis_home`)
  sit beside the modules inside the bundle, so `Path(__file__).parent`
  still finds them. Nothing to do.
- **Helpers.** `sys.executable` is Auvren.exe, not python, so a helper
  cannot be started as `python script.py`. The bundle has a second, console
  program, `auvren-cli.exe`, and a helper is `auvren-cli.exe --helper
  <name>` (console, because helpers talk over stdin/stdout).
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))
SOURCE_DIR = Path(__file__).resolve().parent
CLI_NAME = "auvren-cli.exe" if sys.platform == "win32" else "auvren-cli"
GUI_NAME = "Auvren.exe" if sys.platform == "win32" else "Auvren"


def bundle_dir() -> Path:
    """Where the bundled files are: PyInstaller's `_internal` folder, or the
    repository. (A packed program's entry script does not live there.)"""
    return Path(getattr(sys, "_MEIPASS", SOURCE_DIR))


def install_dir() -> Path:
    """Where Auvren.exe lives (packed), or the repository (source)."""
    return Path(sys.executable).resolve().parent if FROZEN else SOURCE_DIR


def user_home() -> Path:
    """Where a packed Auvren keeps everything it writes."""
    override = os.getenv("AUVREN_HOME")
    if override:
        return Path(override).expanduser()
    base = os.getenv("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "Auvren"


def helper_argv(name: str, script: str, isolated: bool = True) -> list[str]:
    """The command line that runs one of Auvren's helper programs."""
    if FROZEN:
        return [str(install_dir() / CLI_NAME), "--helper", name]
    argv = [sys.executable]
    if isolated:
        argv.append("-I")
    return argv + [str(SOURCE_DIR / script)]


def restart_argv() -> list[str]:
    """What `/api/restart` re-executes: this same program, same arguments."""
    if FROZEN:
        return [sys.executable, *sys.argv[1:]]
    return [sys.executable, str(SOURCE_DIR / "server.py"), *sys.argv[1:]]


def autostart_command() -> tuple[str, str, str]:
    """(program, arguments, working folder) for the Start-with-Windows shortcut."""
    if FROZEN:
        return str(install_dir() / GUI_NAME), "--background", str(install_dir())
    pythonw = str(Path(sys.executable).with_name("pythonw.exe"))
    return pythonw, f'"{SOURCE_DIR / "server.py"}" --background', str(SOURCE_DIR)


# How to set up an optional part, as the instruction a person can follow.
# Packed, the source commands (`pip install ...`, `scripts\get_piper.ps1`)
# point at things an installed Auvren does not have; auvren-cli does the
# same job there. A Lite build has no on-device speech, wake-word engine or
# PDF reading at all, which no command can add.
_SOURCE_SETUP = {
    "voice": r"Run: powershell -ExecutionPolicy Bypass -File scripts\get_piper.ps1",
    "speech": "Run: pip install -r requirements-stt.txt, then python stt.py --setup",
    "wakeword": "Run: pip install -r requirements-wakeword.txt, then python wakeword.py --setup",
    "phone": "Run: python phone.py --setup",
    "browser": "Run: python -m playwright install chromium",
    "notes": "Run: pip install -r requirements-notes.txt",
}
_PACKED_NEEDS = {"speech": "faster_whisper", "wakeword": "openwakeword", "notes": "fitz"}


def setup_hint(what: str) -> str:
    """The one sentence that tells this install how to set up `what`."""
    if not FROZEN:
        return _SOURCE_SETUP[what]
    module = _PACKED_NEEDS.get(what)
    if module is not None:
        import importlib.util
        if importlib.util.find_spec(module) is None:
            return ("This copy of Auvren is the Lite build, which leaves this out: "
                    "install the full Auvren-Setup to get it.")
        if what == "notes":
            return "Reinstall Auvren: its PDF reader is missing."
    return f'Run: "{install_dir() / CLI_NAME}" --setup {what}'
