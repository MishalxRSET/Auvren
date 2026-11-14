"""Auvren.exe: double-click it and everything starts.

    Auvren.exe                    start Auvren (background server, tray,
                                  hotkey, wake word) and open his window;
                                  if he is already running, just open it
    Auvren.exe --background       start without opening the window (what
                                  Start-with-Windows runs)
    auvren-cli.exe --setup speech     download the speech model, list mics
    auvren-cli.exe --setup voice      download Piper and its voice
    auvren-cli.exe --setup wakeword   check the "Hey Auvren" engine
    auvren-cli.exe --setup phone      find your Telegram id
    auvren-cli.exe --setup browser    install the browser read_page uses
    auvren-cli.exe --quit             stop a running Auvren cleanly (the
                                      installer runs this before an upgrade)
    auvren-cli.exe --helper NAME ...  internal: a helper program

From source the same works as `python auvren_app.py ...`.

Packed, it first points JARVIS_DATA_DIR and JARVIS_ENV_FILE at
%LOCALAPPDATA%\\Auvren (the install folder is read-only) and, on the very
first run, copies .env.example there as .env for you to edit.
"""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import app_paths

PORT = int(os.getenv("JARVIS_PORT") or 8340)


def _prepare_home() -> None:
    if not app_paths.FROZEN:
        return
    home = app_paths.user_home()
    (home / "data").mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("JARVIS_DATA_DIR", str(home / "data"))
    env_file = home / ".env"
    os.environ.setdefault("JARVIS_ENV_FILE", str(env_file))
    example = app_paths.bundle_dir() / ".env.example"
    if not env_file.exists() and example.exists():
        shutil.copyfile(example, env_file)


def _already_running(port: int = PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _open_window() -> int:
    """Auvren is already up: open (another) window on him."""
    import asyncio
    import actions
    import data_paths
    url = f"http://127.0.0.1:{PORT}/"
    result = asyncio.run(actions.open_app_window(url, str(data_paths.data_dir() / "app-window")))
    return 0 if result.get("success") else 1


def _quit(timeout: float = 20.0) -> int:
    """Ask a running Auvren to shut down cleanly, and wait until it has.

    0: it was not running, or it has stopped. 1: it could not be asked, or
    it is still up after `timeout` seconds (the installer then ends it).
    """
    if not _already_running():
        return 0
    import urllib.request
    import data_paths
    try:
        token = data_paths.tool_token_path().read_text(encoding="utf-8").strip()
        request = urllib.request.Request(
            f"http://127.0.0.1:{PORT}/api/quit", data=b"", method="POST",
            headers={"Authorization": f"Bearer {token}"})
        urllib.request.urlopen(request, timeout=5).read()
    except (OSError, ValueError) as e:
        print(f"could not ask Auvren to quit: {e}", file=sys.stderr)
        return 1
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _already_running():
            return 0
        time.sleep(0.25)
    print(f"Auvren was still running after {timeout:.0f}s", file=sys.stderr)
    return 1


def _helper(name: str, rest: list[str]) -> int:
    if name == "console-keys":
        import console_keys
        return console_keys.main(rest)
    if name == "mcp":
        import jarvis_mcp
        jarvis_mcp.main()
        return 0
    print(f"unknown helper {name!r}", file=sys.stderr)
    return 2


def _setup(what: str) -> int:
    if what == "speech":
        import stt
        return stt.setup()
    if what == "wakeword":
        import wakeword
        return wakeword.setup()
    if what == "phone":
        import asyncio
        _load_env()
        import phone
        return asyncio.run(phone._setup())
    if what == "voice":
        import winplat
        script = app_paths.bundle_dir() / "scripts" / "get_piper.ps1"
        code = subprocess.run([winplat.powershell_exe(), "-NoProfile", "-ExecutionPolicy",
                               "Bypass", "-File", str(script)]).returncode
        if code != 0:
            _hold_the_window(f"The voice was not installed (exit {code}). The reason "
                             "is above; run `auvren-cli --setup voice` to try again.")
        return code
    if what == "browser":
        from playwright._impl._driver import compute_driver_executable
        driver = compute_driver_executable()
        argv = list(driver) if isinstance(driver, (tuple, list)) else [str(driver)]
        return subprocess.run([*argv, "install", "chromium"]).returncode
    print("usage: auvren-cli --setup speech|voice|wakeword|phone|browser", file=sys.stderr)
    return 2


def _hold_the_window(message: str) -> None:
    """Say why a setup step failed, and keep the console open to read it.
    The installer runs `--setup voice` in a console of its own, which
    otherwise closes the moment the step fails, error and all."""
    print(f"\n{message}", file=sys.stderr)
    try:
        if sys.stdin is not None and sys.stdin.isatty():
            input("Press Enter to close this window.")
    except (EOFError, OSError):
        pass


def _load_env() -> None:
    path = os.getenv("JARVIS_ENV_FILE")
    if path and Path(path).exists():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def _give_a_windowed_app_somewhere_to_write() -> None:
    """Auvren.exe has no console: sys.stdout and sys.stderr are None, and the
    first log line written before the log file is set up raises inside
    `logging`. Point both at the log folder before anything is imported."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    base = Path(os.getenv("JARVIS_DATA_DIR") or (app_paths.SOURCE_DIR / "data")) / "logs"
    try:
        base.mkdir(parents=True, exist_ok=True)
        stream = open(base / "auvren.out", "a", encoding="utf-8", buffering=1)
    except OSError:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def _serve(open_window: bool) -> int:
    _give_a_windowed_app_somewhere_to_write()
    if open_window:
        os.environ["AUVREN_OPEN_ON_START"] = "1"
    import runpy
    sys.argv = ["server.py", "--background", "--port", str(PORT)]
    runpy.run_module("server", run_name="__main__")
    return 0


def main(argv: list[str]) -> int:
    _prepare_home()
    if argv[:1] == ["--helper"] and len(argv) >= 2:
        return _helper(argv[1], argv[2:])
    if argv[:1] == ["--setup"] and len(argv) == 2:
        return _setup(argv[1])
    if argv == ["--quit"]:
        return _quit()
    background = "--background" in argv
    if _already_running():
        return 0 if background else _open_window()
    return _serve(open_window=not background)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
