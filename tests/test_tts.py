import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_sends_balanced_latency_and_assembles_stream():
    import tts
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, content=b"ID3" + b"\x00" * 100)

    async with _client(handler) as c:
        r = await tts.synthesize_chunk("Good evening, sir.", api_key="k", voice_id="v", client=c)
    assert seen["url"] == tts.FISH_TTS_URL
    assert seen["auth"] == "Bearer k"
    assert seen["body"] == {"text": "Good evening, sir.", "reference_id": "v",
                            "format": "mp3", "mp3_bitrate": 128, "latency": "balanced"}
    assert r is not None and r.audio.startswith(b"ID3") and len(r.audio) == 103
    assert r.first_byte_sec >= 0 and r.total_sec >= r.first_byte_sec


@pytest.mark.asyncio
async def test_non_200_returns_none():
    import tts
    async with _client(lambda req: httpx.Response(401, content=b"nope")) as c:
        assert await tts.synthesize_chunk("x", api_key="k", voice_id="v", client=c) is None


@pytest.mark.asyncio
async def test_transport_error_returns_none():
    import tts

    def boom(request):
        raise httpx.ConnectError("down")

    async with _client(boom) as c:
        assert await tts.synthesize_chunk("x", api_key="k", voice_id="v", client=c) is None


@pytest.mark.asyncio
async def test_empty_text_or_missing_key_short_circuits():
    import tts
    calls = []

    async with _client(lambda req: calls.append(1) or httpx.Response(200, content=b"x")) as c:
        assert await tts.synthesize_chunk("   ", api_key="k", voice_id="v", client=c) is None
        assert await tts.synthesize_chunk("hi", api_key="", voice_id="v", client=c) is None
    assert calls == []


# --- Piper ---------------------------------------------------------------------

import asyncio
import io
import os
import stat
import wave

import tts as _tts


def _wav(seconds: float, rate: int = 22050) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return buf.getvalue()


def _install(tmp_path, monkeypatch, *, json_config=True):
    exe = tmp_path / "bin" / "piper.exe"
    exe.parent.mkdir()
    exe.write_text("", encoding="utf-8")
    model = tmp_path / "en_GB-alan-medium.onnx"
    model.write_text("", encoding="utf-8")
    if json_config:
        (tmp_path / "en_GB-alan-medium.onnx.json").write_text(
            json.dumps({"audio": {"sample_rate": 22050}}), encoding="utf-8")
    monkeypatch.setenv("PIPER_PATH", str(exe))
    monkeypatch.setenv("PIPER_MODEL", str(model))
    return str(exe), str(model)


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    monkeypatch.setattr(_tts, "_voices", {"loop": None, "idle": [], "deaths": 0})
    for v in ("TTS_ENGINE", "FISH_API_KEY", "PIPER_PATH", "PIPER_MODEL",
              "PIPER_SPEAKER", "PIPER_LENGTH_SCALE", "PIPER_PERSISTENT"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(_tts.shutil, "which", lambda name: None)


class _FakeProc:
    def __init__(self, out_path, *, rc=0, write=None, hang=False):
        self._out, self.returncode, self._write, self._hang = out_path, None, write, hang
        self._rc = rc
        self.stdin_got = None
        self.killed = False

    async def communicate(self, data=None):
        if data is not None:
            self.stdin_got = data
        if self._hang and not self.killed:
            await asyncio.sleep(999)
        if self._write is not None and self._out:
            Path(self._out).write_bytes(self._write)
        self.returncode = self._rc if not self.killed else -9
        return b"", b"boom" if self._rc else b""

    def kill(self):
        self.killed = True


def _patch_spawn(monkeypatch, **kw):
    """The one-off path (PIPER_PERSISTENT=0): one fake piper.exe per chunk."""
    monkeypatch.setenv("PIPER_PERSISTENT", "0")
    seen = {}

    async def fake_exec(*argv, **kwargs):
        seen["argv"], seen["kwargs"] = argv, kwargs
        out = argv[argv.index("--output_file") + 1]
        seen["proc"] = _FakeProc(out, **kw)
        return seen["proc"]
    monkeypatch.setattr(_tts.asyncio, "create_subprocess_exec", fake_exec)
    return seen


def test_engine_defaults_to_piper_when_installed(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    monkeypatch.setenv("FISH_API_KEY", "k")
    assert _tts.engine() == "piper"


def test_engine_keeps_an_existing_fish_setup_speaking(clean_env, monkeypatch):
    monkeypatch.setenv("FISH_API_KEY", "k")
    assert _tts.engine() == "fish"


def test_engine_with_nothing_is_piper_and_says_what_is_missing(clean_env):
    assert _tts.engine() == "piper"
    assert "not installed" in _tts.voice_problem()


def test_explicit_engine_wins(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    monkeypatch.setenv("TTS_ENGINE", "FISH")
    assert _tts.engine() == "fish"
    assert "FISH_API_KEY" in _tts.voice_problem()


def test_a_voice_without_its_json_config_is_not_ready(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch, json_config=False)
    assert ".onnx.json" in _tts.piper_problem()


def test_the_one_installed_voice_is_found_and_two_are_a_choice(clean_env, tmp_path, monkeypatch):
    voices = tmp_path / "data" / "piper" / "voices"
    voices.mkdir(parents=True)
    (voices / "a.onnx").write_text("", encoding="utf-8")
    assert _tts.piper_model() == str(voices / "a.onnx")
    (voices / "b.onnx").write_text("", encoding="utf-8")
    assert _tts.piper_model() is None, "two voices and no PIPER_MODEL is not a guess"


def test_argv_carries_flags_and_paths_never_text(clean_env, monkeypatch):
    monkeypatch.setenv("PIPER_SPEAKER", "3")
    monkeypatch.setenv("PIPER_LENGTH_SCALE", "1.1")
    argv = _tts.piper_argv("piper.exe", "v.onnx", "out.wav")
    assert argv == ["piper.exe", "--model", "v.onnx", "--output_file", "out.wav",
                    "--speaker", "3", "--length_scale", "1.1"]
    monkeypatch.setenv("PIPER_SPEAKER", "3; calc")
    monkeypatch.setenv("PIPER_LENGTH_SCALE", "--evil")
    assert _tts.piper_argv("p", "m", "o") == ["p", "--model", "m", "--output_file", "o"]


HOSTILE = 'Done, sir." & del /q C:\\* | %PATH% `$(calc)\nsecond line\r\nthird'


@pytest.mark.asyncio
async def test_text_goes_on_stdin_as_one_line_and_never_in_argv(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    seen = _patch_spawn(monkeypatch, write=_wav(1.0))
    r = await _tts.synthesize_piper(HOSTILE)
    assert r is not None and r.audio[:4] == b"RIFF"
    assert all(HOSTILE.split()[0] not in a for a in seen["argv"][1:] if a != seen["argv"][0])
    assert not any("calc" in a or "PATH" in a for a in seen["argv"])
    sent = seen["proc"].stdin_got.decode("utf-8")
    assert sent.count("\n") == 1 and sent.endswith("\n"), "exactly one utterance"
    assert "del /q" in sent and "%PATH%" in sent, "the text itself is untouched"
    assert seen["kwargs"]["cwd"] == str(Path(os.environ["PIPER_PATH"]).parent)


@pytest.mark.asyncio
async def test_the_temp_file_is_always_cleaned_up(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    seen = _patch_spawn(monkeypatch, write=_wav(0.5))
    await _tts.synthesize_piper("Good evening.")
    out = Path(seen["argv"][seen["argv"].index("--output_file") + 1])
    assert not out.parent.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("kw", [{"rc": 1, "write": _wav(1.0)},
                                {"write": b"not a wav at all"},
                                {"write": None}])
async def test_a_failed_synthesis_is_none_not_an_exception(clean_env, tmp_path, monkeypatch, kw):
    _install(tmp_path, monkeypatch)
    _patch_spawn(monkeypatch, **kw)
    assert await _tts.synthesize_piper("Good evening.") is None


@pytest.mark.asyncio
async def test_a_wedged_piper_is_killed(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    seen = _patch_spawn(monkeypatch, hang=True)
    assert await _tts.synthesize_piper("Good evening.", timeout=0.05) is None
    assert seen["proc"].killed


@pytest.mark.asyncio
async def test_a_missing_binary_is_none(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)

    async def boom(*a, **k):
        raise FileNotFoundError("piper.exe")
    monkeypatch.setattr(_tts.asyncio, "create_subprocess_exec", boom)
    assert await _tts.synthesize_piper("Good evening.") is None


@pytest.mark.asyncio
async def test_a_runaway_chunk_is_refused_before_anything_starts(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    seen = _patch_spawn(monkeypatch, write=_wav(1.0))
    assert await _tts.synthesize_piper("x" * (_tts.PIPER_MAX_CHARS + 1)) is None
    assert "argv" not in seen


@pytest.mark.asyncio
async def test_synthesize_dispatches_on_the_engine(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    _patch_spawn(monkeypatch, write=_wav(0.2))
    r = await _tts.synthesize("Hello.", fish_api_key="k", fish_voice_id="v")
    assert r.audio[:4] == b"RIFF", "Piper when installed, even with a Fish key"


@pytest.mark.asyncio
@pytest.mark.skipif(sys.platform == "win32", reason="a shebang stand-in for piper.exe")
async def test_a_real_subprocess_round_trip(clean_env, tmp_path, monkeypatch):
    """A stand-in `piper` run for real: argv, stdin, cwd and the WAV handoff."""
    _, model = _install(tmp_path, monkeypatch)
    fake = tmp_path / "bin" / "piper"
    fake.write_text(
        f"#!{sys.executable}\n"
        "import sys, os, wave\n"
        "a = sys.argv\n"
        "assert a[a.index('--model') + 1].endswith('.onnx')\n"
        "text = sys.stdin.read()\n"
        "assert text.count('\\n') == 1\n"
        "assert os.path.isfile('piper.exe'), 'runs beside itself'\n"
        "with wave.open(a[a.index('--output_file') + 1], 'wb') as w:\n"
        "    w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050)\n"
        "    w.writeframes(b'\\x00\\x00' * 22050 * len(text.split()))\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PIPER_PERSISTENT", "0")
    r = await _tts.synthesize_piper("one two three", exe=str(fake), model=model)
    assert r is not None
    import speech
    assert abs(speech.wav_seconds(r.audio) - 3.0) < 0.01


# --- Piper kept running (PIPER_PERSISTENT, the default) -----------------------

# A stand-in for `piper.exe --json-input`: one JSON line per sentence, the WAV
# written to the line's output_file, the path printed — BEFORE the file is
# complete, as the real one does (main.cpp prints it while its ofstream is
# still open). `STANDIN_CRASH_ON` makes it die on a given text.
_STANDIN = r'''
import json, os, sys, time, wave, io
a = sys.argv
assert "--json-input" in a and a[a.index("--model") + 1].endswith(".onnx")
assert os.path.isfile("piper.exe"), "runs beside itself"
log = open(os.environ["STANDIN_LOG"], "a")
log.write("start\n"); log.flush()
for line in sys.stdin:
    req = json.loads(line)
    text = req["text"]
    log.write(json.dumps(text) + "\n"); log.flush()
    if text == os.environ.get("STANDIN_CRASH_ON"):
        sys.exit(3)
    if text == os.environ.get("STANDIN_HANG_ON"):
        time.sleep(30)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050)
        w.writeframes(b"\x00\x00" * 22050 * len(text.split()))
    data = buf.getvalue()
    f = open(req["output_file"], "wb")
    f.write(data[:100]); f.flush()
    print(req["output_file"], flush=True)       # the path, before the rest
    time.sleep(0.05)
    f.write(data[100:]); f.close()
    sys.stderr.write("[piper] [info] Real-time factor: 0.1\n" * 50); sys.stderr.flush()
'''


def _standin(tmp_path, monkeypatch, **env):
    _, model = _install(tmp_path, monkeypatch)
    fake = tmp_path / "bin" / "piper"
    fake.write_text(f"#!{sys.executable}\n" + _STANDIN, encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "standin.log"
    monkeypatch.setenv("STANDIN_LOG", str(log))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return str(fake), model, log


def _log_lines(log):
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


_posix_only = pytest.mark.skipif(sys.platform == "win32",
                                 reason="a shebang stand-in for piper.exe")


@pytest.mark.asyncio
@_posix_only
async def test_the_voice_is_loaded_once_for_many_sentences(clean_env, tmp_path, monkeypatch, caplog):
    import speech
    exe, model, log = _standin(tmp_path, monkeypatch)
    with caplog.at_level("INFO", logger="jarvis.tts"):
        for words in ("one", "one two", "one two three"):
            r = await _tts.synthesize_piper(words, exe=exe, model=model)
            assert r is not None
            assert abs(speech.wav_seconds(r.audio) - len(words.split())) < 0.01, \
                "the whole WAV, though the path came before the file was complete"
    assert _log_lines(log).count("start") == 1, "one piper.exe for all three sentences"
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("piper:")]
    assert "loading the voice" in lines[0]
    assert all("voice already loaded" in m for m in lines[1:])
    _tts.close_voices()


@pytest.mark.asyncio
@_posix_only
async def test_hostile_text_is_one_json_request_and_never_argv(clean_env, tmp_path, monkeypatch):
    exe, model, log = _standin(tmp_path, monkeypatch)
    seen = {}
    real_exec = asyncio.create_subprocess_exec

    async def spy(*argv, **kw):
        seen["argv"] = argv
        return await real_exec(*argv, **kw)
    monkeypatch.setattr(_tts.asyncio, "create_subprocess_exec", spy)
    assert await _tts.synthesize_piper(HOSTILE, exe=exe, model=model) is not None
    assert not any("calc" in a or "PATH" in a or "del /q" in a for a in seen["argv"])
    got = [json.loads(x) for x in _log_lines(log) if x != "start"]
    assert got == [" ".join(HOSTILE.split())], "exactly one request, the text untouched"
    _tts.close_voices()


@pytest.mark.asyncio
@_posix_only
async def test_a_crash_costs_one_sentence_a_one_off_retry_not_the_voice(clean_env, tmp_path,
                                                                       monkeypatch):
    exe, model, log = _standin(tmp_path, monkeypatch, STANDIN_CRASH_ON="boom now")
    one_off = []
    real_once = _tts._synthesize_piper_once

    async def spy_once(text, *a, **k):
        one_off.append(text)
        return _tts.SynthResult(_wav(0.1), 0.0, 0.0)
    monkeypatch.setattr(_tts, "_synthesize_piper_once", spy_once)
    assert await _tts.synthesize_piper("boom now", exe=exe, model=model) is not None
    assert one_off == ["boom now"], "the crashed sentence is still spoken, one-off"
    monkeypatch.setattr(_tts, "_synthesize_piper_once", real_once)
    r = await _tts.synthesize_piper("and again", exe=exe, model=model)
    assert r is not None
    assert _log_lines(log).count("start") == 2, "a fresh voice process for the next sentence"
    _tts.close_voices()


@pytest.mark.asyncio
@_posix_only
async def test_a_wedged_voice_process_is_killed(clean_env, tmp_path, monkeypatch):
    exe, model, log = _standin(tmp_path, monkeypatch, STANDIN_HANG_ON="stuck")
    assert await _tts.synthesize_piper("stuck", exe=exe, model=model, timeout=0.5) is None
    assert _tts._voices["idle"] == [], "the wedged process is not reused"
    assert await _tts.synthesize_piper("fine", exe=exe, model=model) is not None
    _tts.close_voices()


@pytest.mark.asyncio
async def test_a_voice_that_cannot_start_falls_back_to_one_off(clean_env, tmp_path, monkeypatch):
    _install(tmp_path, monkeypatch)
    calls = []

    async def fake_exec(*argv, **kwargs):
        calls.append(argv)
        if "--json-input" in argv:
            raise OSError("no such program")
        out = argv[argv.index("--output_file") + 1]
        return _FakeProc(out, write=_wav(0.3))
    monkeypatch.setattr(_tts.asyncio, "create_subprocess_exec", fake_exec)
    r = await _tts.synthesize_piper("Good evening.")
    assert r is not None and r.audio[:4] == b"RIFF"
    assert "--json-input" in calls[0] and "--output_file" in calls[1]


def test_persistent_argv_carries_flags_and_paths_never_text(clean_env, monkeypatch):
    monkeypatch.setenv("PIPER_SPEAKER", "3")
    monkeypatch.setenv("PIPER_LENGTH_SCALE", "--evil")
    assert _tts.piper_persistent_argv("p", "m", "d") == [
        "p", "--model", "m", "--json-input", "--output_dir", "d", "--speaker", "3"]


def test_a_json_line_is_one_ascii_line():
    line = _tts._json_line('He said "hi"\nthen — left\r\n', Path("x.wav"))
    assert line.count(b"\n") == 1 and line.endswith(b"\n")
    assert json.loads(line)["text"] == 'He said "hi" then — left'


def test_whole_wav_waits_for_every_byte():
    w = _wav(0.2)
    assert _tts._whole_wav(w) == w
    assert _tts._whole_wav(w[:-1]) is None
    assert _tts._whole_wav(w[:30]) is None
    assert _tts._whole_wav(b"nope" * 20) is None
