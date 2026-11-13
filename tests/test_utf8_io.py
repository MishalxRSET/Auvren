"""Every text file Auvren reads or writes names its encoding.

Without it Python uses the locale's: UTF-8 on Linux and macOS, but cp1252
on a Windows laptop. The first Windows CI run found the cost — `.env.example`
(copied as the packed app's `.env`), the persona, memory files and the
sources themselves hold em dashes and curly quotes, so a read garbles or
raises, and a memory written with a name in Malayalam or Hindi cannot be
written at all. This walks the code, so a new call cannot forget it."""
import ast
from pathlib import Path

ROOT = Path(__file__).parent.parent
MODULES = [p for p in ROOT.glob("*.py")] + list((ROOT / "migrations").glob("*.py"))


def _has_encoding(call: ast.Call, positional_at: int) -> bool:
    if any(k.arg == "encoding" for k in call.keywords):
        return True
    return (len(call.args) > positional_at and isinstance(call.args[positional_at], ast.Constant)
            and isinstance(call.args[positional_at].value, str)
            and call.args[positional_at].value.lower().replace("_", "-") == "utf-8")


def _mode(node) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def offences(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        where = f"{path.name}:{n.lineno}"
        if isinstance(f, ast.Attribute) and f.attr == "read_text" and not _has_encoding(n, 0):
            out.append(f"{where} read_text")
        elif isinstance(f, ast.Attribute) and f.attr == "write_text" and not _has_encoding(n, 1):
            out.append(f"{where} write_text")
        elif isinstance(f, ast.Name) and f.id == "open":
            mode = _mode(n.args[1]) if len(n.args) > 1 else "r"
            mode = next((_mode(k.value) for k in n.keywords if k.arg == "mode"), mode)
            if mode is not None and "b" not in mode and not _has_encoding(n, 3):
                out.append(f"{where} open({mode!r})")
        elif isinstance(f, ast.Attribute) and f.attr == "fdopen":
            # os.fdopen(fd, "w"): the path the first audit missed, and the one
            # that stopped Auvren writing its own persona on Windows.
            mode = _mode(n.args[1]) if len(n.args) > 1 else "r"
            if mode is not None and "b" not in mode and not _has_encoding(n, 3):
                out.append(f"{where} fdopen({mode!r})")
        elif (isinstance(f, ast.Attribute) and f.attr == "open" and n.args
              and _mode(n.args[0]) is not None and set(_mode(n.args[0])) <= set("rwax+t")):
            # pathlib's Path.open("a") — a mode string as the first argument
            if not _has_encoding(n, 3):
                out.append(f"{where} .open({_mode(n.args[0])!r})")
    return out


def test_every_text_read_and_write_names_utf8():
    found = [o for p in MODULES for o in offences(p)]
    assert not found, "name the encoding (encoding=\"utf-8\"):\n" + "\n".join(found)


def test_the_check_catches_what_it_should(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text("from pathlib import Path\n"
                     "Path('a').read_text()\n"
                     "Path('a').write_text('x')\n"
                     "open('a', 'w')\n"
                     "Path('a').open('a')\n"
                     "Path('a').read_text('utf-8')\n"
                     "open('a', 'rb')\n"
                     "gate.open(5)\n"
                     "import os\nos.fdopen(3, 'w')\nos.fdopen(3, 'wb')\n", encoding="utf-8")
    assert [o.split(" ", 1)[1] for o in offences(probe)] == [
        "read_text", "write_text", "open('w')", ".open('a')", "fdopen('w')"]
