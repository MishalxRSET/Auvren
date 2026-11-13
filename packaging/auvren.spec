# PyInstaller spec for Auvren.exe — build with packaging/build.ps1, not by hand.
#
# One folder (onedir), two programs sharing it:
#   Auvren.exe       windowed: double-click to start everything
#   auvren-cli.exe   console: --setup commands, and the helpers Auvren starts
#                    for itself (the brain's tool bridge, the key helper),
#                    which talk over stdin/stdout
#
# The optional parts (on-device speech, the wake-word engine, the tray, PDF
# reading, voice notes, read_page's browser driver) are bundled when they
# are installed in the build environment and simply absent when not — the
# app already says what is missing for each.
import importlib.util
import os
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

ROOT = Path(SPECPATH).parent

datas = [
    (str(ROOT / "frontend" / "dist"), "frontend/dist"),
    (str(ROOT / "models" / "wakeword"), "models/wakeword"),
    (str(ROOT / "jarvis_home"), "jarvis_home"),
    (str(ROOT / ".env.example"), "."),
    (str(ROOT / "scripts" / "get_piper.ps1"), "scripts"),
]
binaries = []
hiddenimports = [
    # Every module of Auvren's own: server imports most of them, but some
    # are only ever reached by name (uvicorn's "server:app", the helpers).
    *[p.stem for p in ROOT.glob("*.py") if p.stem not in ("conftest",)],
    # ...and its packages (folders with an __init__.py), bar the tests.
    *[m for d in ROOT.iterdir()
      if (d / "__init__.py").exists() and d.name != "tests"
      for m in collect_submodules(d.name)],
    *collect_submodules("uvicorn"),
]

# Two tiers, because collect_all is the expensive hammer: it copies a
# package's whole directory as data on top of what the import analysis
# already brings, which costs build time and megabytes.
#
# These need it: model and asset files their own code loads by path
# (faster_whisper's assets, openwakeword's models, playwright's driver),
# or no reliable PyInstaller hook.
for package in ("faster_whisper", "ctranslate2", "openwakeword",
                "pymupdf", "fitz", "playwright"):
    if importlib.util.find_spec(package) is not None:
        d, b, h = collect_all(package)
        datas += d
        binaries += b
        hiddenimports += h

# These have maintained PyInstaller hooks that collect their binaries and
# data already; only their submodules are named, so a backend chosen at
# run time (pystray's _win32, PIL's plugins, sounddevice's bindings) is
# not missed by the static analysis.
for package in ("numpy", "PIL", "av", "onnxruntime", "sounddevice", "pystray"):
    if importlib.util.find_spec(package) is not None:
        hiddenimports += collect_submodules(package)

a = Analysis(
    [str(ROOT / "auvren_app.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "pytest", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)

icon = str(ROOT / "packaging" / "auvren.ico")
icon = icon if os.path.exists(icon) else None

gui = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Auvren",
          console=False, icon=icon, upx=False)
cli = EXE(pyz, a.scripts, [], exclude_binaries=True, name="auvren-cli",
          console=True, icon=icon, upx=False)

coll = COLLECT(gui, cli, a.binaries, a.datas, name="Auvren", upx=False)
