"""scripts/get_piper.ps1 must survive a download that is cut off.

It wrote each download straight to its final name and skips a file that
already exists, so a voice cut off half-way (network drop, laptop asleep)
stayed half a voice for good: Piper failed on it, and running the setup
again never repaired it. Downloads now go to `<name>.part` and are renamed
only once complete.
"""
import http.server
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parent.parent / "scripts" / "get_piper.ps1"


def _script() -> str:
    return SCRIPT.read_text(encoding="utf-8")


def _save_download_function() -> str:
    m = re.search(r"^function Save-Download.*?^}\s*$", _script(), re.S | re.M)
    assert m, "Save-Download is gone from get_piper.ps1"
    return m.group(0)


def test_every_download_goes_through_the_safe_path():
    """No Invoke-WebRequest writes to a final file name directly."""
    body = _script().replace(_save_download_function(), "")
    body = "\n".join(line.split("#", 1)[0] for line in body.splitlines())   # code, not comments
    assert "Invoke-WebRequest" not in body, "a download that bypasses Save-Download"
    assert body.count("Save-Download ") >= 2, "Piper's zip and the voice files"


class _Server(http.server.BaseHTTPRequestHandler):
    PAYLOAD = b"x" * 50_000

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(self.PAYLOAD)))
        self.end_headers()
        if self.path == "/cut":
            self.wfile.write(self.PAYLOAD[:2_000])     # then hang up
            self.wfile.flush()
            self.close_connection = True
            return
        self.wfile.write(self.PAYLOAD)

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _powershell() -> str:
    return shutil.which("powershell") or shutil.which("pwsh") or ""


@pytest.mark.skipif(sys.platform != "win32" or not _powershell(),
                    reason="runs the script's own function in Windows PowerShell")
@pytest.mark.parametrize("path, complete", [("/good", True), ("/cut", False)])
def test_a_cut_off_download_leaves_no_file_behind(server, tmp_path, path, complete):
    dest = tmp_path / "en_GB-alan-medium.onnx"
    ps = ("$ErrorActionPreference = 'Stop'\n" + _save_download_function() + "\n"
          f"try {{ Save-Download '{server}{path}' '{dest}' }} catch {{ exit 7 }}\nexit 0\n")
    r = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", ps],
                       capture_output=True, text=True, timeout=60)
    if complete:
        assert r.returncode == 0, r.stderr
        assert dest.read_bytes() == _Server.PAYLOAD
    else:
        assert r.returncode == 7, "a cut-off download must fail, not succeed"
        assert not dest.exists(), "a half download left under the final name"
    assert not Path(f"{dest}.part").exists() or not complete
