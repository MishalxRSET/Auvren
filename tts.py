"""
tts.py — speech synthesis, one call per sentence chunk.

Two engines, chosen by `TTS_ENGINE`:

* **piper** (the default) — offline and free. `piper.exe` from the Piper
  release, plus one voice: an `.onnx` model with its `.onnx.json` config
  beside it. Each chunk is one Piper process: the text goes in on STDIN,
  never on the command line, and a WAV comes back through a temp file. The
  browser decodes WAV as readily as MP3 (`decodeAudioData`), so nothing
  downstream changes.
* **fish** — Fish Audio's hosted voices: online, paid, needs `FISH_API_KEY`.
  The response is streamed so time-to-first-byte can be measured; the chunk
  is returned whole because the browser decodes one complete file per chunk.

Unset, the engine is Piper when Piper is installed, else Fish when a Fish key
is set (so an existing setup keeps its voice), else Piper — whose preflight
check then says exactly what is missing.

Piper is kept RUNNING between sentences (`PIPER_PERSISTENT`, default on):
`piper.exe --json-input` reads one JSON line per sentence and writes each to
the WAV file that line names, with the voice loaded once. One process per
sentence (the older way, `PIPER_PERSISTENT=0`, and the fallback) re-loads
the ~60 MB voice every time; on the owner's 8 GB laptop that measured 1-12 s
for a sentence of a few words, against well under a second of synthesis.
A wedged or crashed voice process still costs one sentence, not the voice:
it is killed, that sentence goes through a one-off process, and the next
starts a fresh one. `PIPER_MAX_PARALLEL` bounds how many voice processes
exist at once (each holds a copy of the model).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shutil
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import httpx

import winplat

log = logging.getLogger("jarvis.tts")

FISH_TTS_URL = "https://api.fish.audio/v1/tts"

ENGINE_PIPER = "piper"
ENGINE_FISH = "fish"
ENGINES = (ENGINE_PIPER, ENGINE_FISH)

# A voice chunk is a sentence or two. Anything longer is a bug upstream, and
# Piper's time grows with it; refusing keeps one runaway from holding the mouth.
PIPER_MAX_CHARS = 2000
PIPER_TIMEOUT_SEC = 30.0


@dataclass
class SynthResult:
    audio: bytes
    first_byte_sec: float
    total_sec: float


# --- engine selection --------------------------------------------------------

def piper_dir() -> Path:
    """Where `scripts/get_piper.ps1` installs Piper and its voices."""
    import data_paths
    return data_paths.data_dir() / "piper"


def piper_exe() -> Optional[str]:
    """PIPER_PATH, else `piper` on PATH, else the installed copy. None if absent."""
    configured = (os.getenv("PIPER_PATH") or "").strip().strip('"')
    if configured:
        return configured if Path(configured).is_file() else None
    found = shutil.which("piper")
    if found:
        return found
    for name in ("piper.exe", "piper"):
        local = piper_dir() / "piper" / name
        if local.is_file():
            return str(local)
    return None


def piper_model() -> Optional[str]:
    """PIPER_MODEL, else the one `.onnx` voice installed. None if unresolvable.

    More than one installed voice and no PIPER_MODEL is None, not a guess:
    which voice speaks is the user's choice.
    """
    configured = (os.getenv("PIPER_MODEL") or "").strip().strip('"')
    if configured:
        return configured if Path(configured).is_file() else None
    voices = piper_dir() / "voices"
    found = sorted(voices.glob("*.onnx")) if voices.is_dir() else []
    return str(found[0]) if len(found) == 1 else None


def piper_problem() -> Optional[str]:
    """None if Piper can speak, else what is missing, in a sentence."""
    exe = piper_exe()
    if exe is None:
        if os.getenv("PIPER_PATH"):
            return f"PIPER_PATH points at {os.getenv('PIPER_PATH')}, which is not there."
        return "Piper is not installed (no piper.exe on PATH, PIPER_PATH unset)."
    model = piper_model()
    if model is None:
        if os.getenv("PIPER_MODEL"):
            return f"PIPER_MODEL points at {os.getenv('PIPER_MODEL')}, which is not there."
        return ("No Piper voice chosen: set PIPER_MODEL to a voice's .onnx file, "
                f"or install exactly one into {piper_dir() / 'voices'}.")
    if not Path(model + ".json").is_file():
        return f"The voice's config is missing: {Path(model).name}.json must sit beside it."
    return None


def engine() -> str:
    """The engine this process speaks with. See the module docstring."""
    chosen = (os.getenv("TTS_ENGINE") or "").strip().lower()
    if chosen in ENGINES:
        return chosen
    if piper_problem() is None:
        return ENGINE_PIPER
    if (os.getenv("FISH_API_KEY") or "").strip():
        return ENGINE_FISH
    return ENGINE_PIPER


def voice_problem() -> Optional[str]:
    """None if the selected engine can speak, else why not."""
    if engine() == ENGINE_FISH:
        return None if (os.getenv("FISH_API_KEY") or "").strip() else \
            "TTS_ENGINE is fish but FISH_API_KEY is not set."
    return piper_problem()


# --- Piper -------------------------------------------------------------------

_piper_slots: dict = {}


def _slots() -> asyncio.Semaphore:
    """One semaphore per event loop: a semaphore that has had waiters is
    bound to its loop, and the server and the test suite each run several."""
    loop = asyncio.get_running_loop()
    sem = _piper_slots.get(loop)
    if sem is None:
        try:
            n = max(1, int(os.getenv("PIPER_MAX_PARALLEL", "2")))
        except ValueError:
            n = 2
        _piper_slots.clear()          # drop semaphores of loops that are gone
        sem = _piper_slots[loop] = asyncio.Semaphore(n)
    return sem


def piper_argv(exe: str, model: str, out_path: str) -> list[str]:
    """The command line. Fixed flags and paths only — never the text."""
    return [exe, "--model", model, "--output_file", out_path, *_piper_options()]


def _one_line(text: str) -> bytes:
    """Piper reads STDIN a line at a time and treats each line as its own
    utterance; with --output_file every line overwrites the last. So the
    chunk goes in as exactly one line."""
    return (" ".join(text.split()) + "\n").encode("utf-8")


def _piper_options() -> list[str]:
    """Speaker and speaking-rate flags, validated. Never the text."""
    argv = []
    speaker = (os.getenv("PIPER_SPEAKER") or "").strip()
    if speaker.isdigit():
        argv += ["--speaker", speaker]
    rate = (os.getenv("PIPER_LENGTH_SCALE") or "").strip()
    try:
        if rate and 0.3 <= float(rate) <= 3.0:
            argv += ["--length_scale", rate]
    except ValueError:
        pass
    return argv


def piper_persistent_argv(exe: str, model: str, out_dir: str) -> list[str]:
    """The long-lived voice's command line: JSON lines on stdin, each naming
    its own output file. Fixed flags and paths only — never the text."""
    return [exe, "--model", model, "--json-input", "--output_dir", out_dir, *_piper_options()]


def _json_line(text: str, out: Path) -> bytes:
    """One sentence for the long-lived voice. ASCII-only JSON (`ensure_ascii`),
    whitespace collapsed, so a newline in the text cannot start a second
    request and nothing in it is parsed as anything but the text."""
    return (json.dumps({"text": " ".join(text.split()), "output_file": str(out)})
            + "\n").encode("ascii")


def _whole_wav(data: bytes) -> Optional[bytes]:
    """The WAV if all of it is there, else None. Piper prints a file's path
    BEFORE its stream is closed (main.cpp: the path is written while the
    ofstream is still in scope), so the bytes can lag the line briefly; the
    RIFF size in the header says how many there will be."""
    if len(data) < 44 or data[:4] != b"RIFF":
        return None
    want = int.from_bytes(data[4:8], "little") + 8
    return data[:want] if len(data) >= want else None


class _VoiceGone(Exception):
    """The long-lived voice process died or could not start."""


class _PiperWorker:
    """One running piper.exe with the voice loaded, used by one chunk at a time."""

    def __init__(self, argv_key: tuple, exe: str):
        self.key = argv_key
        self.exe = exe
        self.dir = Path(tempfile.mkdtemp(prefix="auvren-tts-"))
        self.proc = None
        self.n = 0
        self.prev: Optional[Path] = None
        self.err_tail = b""
        self._err_task = None

    async def start(self, model: str) -> None:
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *piper_persistent_argv(self.exe, model, str(self.dir)),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(Path(self.exe).parent),
                creationflags=winplat.no_window_flag(),
            )
        except OSError as e:
            self.close()
            raise _VoiceGone(f"could not start {self.exe}: {e}") from e
        # Piper logs a line per sentence on stderr; drained here so the pipe
        # can never fill and stall it. The tail explains a crash.
        self._err_task = asyncio.ensure_future(self._drain_stderr())

    async def _drain_stderr(self) -> None:
        try:
            while True:
                chunk = await self.proc.stderr.read(4096)
                if not chunk:
                    return
                self.err_tail = (self.err_tail + chunk)[-600:]
        except Exception:
            return

    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def say(self, text: str, timeout: float) -> Optional[bytes]:
        """WAV bytes for one sentence. Raises _VoiceGone if the process died
        (the caller retries one-off), asyncio.TimeoutError if it is wedged."""
        self.n += 1
        out = self.dir / f"{self.n}.wav"
        try:
            self.proc.stdin.write(_json_line(text, out))
            await self.proc.stdin.drain()
        except (OSError, RuntimeError, AttributeError) as e:
            raise _VoiceGone(f"stdin closed: {e}") from e

        async def answer() -> Optional[bytes]:
            line = await self.proc.stdout.readline()
            if not line:
                raise _VoiceGone("exited: " + self.err_tail.decode(errors="replace").strip()[-300:])
            while True:
                try:
                    wav = _whole_wav(out.read_bytes())
                except OSError:
                    wav = None
                if wav is not None:
                    return wav
                if not self.alive():
                    raise _VoiceGone("exited while writing the audio")
                await asyncio.sleep(0.01)
        wav = await asyncio.wait_for(answer(), timeout=timeout)
        # The previous file is surely closed by now (Piper has moved on).
        if self.prev is not None:
            try:
                self.prev.unlink()
            except OSError:
                pass
        self.prev = out
        return wav

    def close(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            try:
                self.proc.kill()
            except Exception:
                pass
        if self._err_task is not None:
            self._err_task.cancel()
        shutil.rmtree(self.dir, ignore_errors=True)


_voices: dict = {"loop": None, "idle": [], "deaths": 0}
_VOICE_DEATHS_BEFORE_GIVING_UP = 3


def _persistent_wanted() -> bool:
    return (os.getenv("PIPER_PERSISTENT", "1").strip().lower() not in ("0", "false", "no", "off")
            and _voices["deaths"] < _VOICE_DEATHS_BEFORE_GIVING_UP)


def close_voices() -> None:
    """Stop every long-lived voice process (server shutdown, a loop change)."""
    for w in _voices["idle"]:
        w.close()
    _voices["idle"] = []


async def _say_persistent(text: str, exe: str, model: str, timeout: float):
    """(wav or None, voice_was_loaded). Raises _VoiceGone for a one-off retry."""
    loop = asyncio.get_running_loop()
    if _voices["loop"] is not loop:
        close_voices()                 # processes of a loop that is gone
        _voices["loop"] = loop
    key = tuple(piper_persistent_argv(exe, model, ""))
    worker = None
    while _voices["idle"]:
        w = _voices["idle"].pop()
        if w.key == key and w.alive():
            worker = w
            break
        w.close()                      # settings changed, or it died idle
    warm = worker is not None
    if worker is None:
        worker = _PiperWorker(key, exe)
        await worker.start(model)
    try:
        wav = await worker.say(text, timeout)
    except asyncio.TimeoutError:
        log.error(f"piper: no audio after {timeout:.0f}s, killing the voice process")
        worker.close()
        return None, warm
    except _VoiceGone:
        worker.close()
        _voices["deaths"] += 1
        raise
    except BaseException:
        worker.close()                 # cancelled mid-sentence: its reply would be stale
        raise
    _voices["deaths"] = 0
    _voices["idle"].append(worker)
    return wav, warm


async def synthesize_piper(text: str, *, exe: Optional[str] = None,
                           model: Optional[str] = None,
                           timeout: float = PIPER_TIMEOUT_SEC) -> Optional[SynthResult]:
    """One chunk through Piper, as WAV bytes. None on any failure; never raises."""
    text = (text or "").strip()
    if not text:
        return None
    if len(text) > PIPER_MAX_CHARS:
        log.warning(f"piper: refusing a {len(text)}-char chunk")
        return None
    exe = exe or piper_exe()
    model = model or piper_model()
    if not exe or not model:
        log.error(f"piper: cannot speak: {piper_problem()}")
        return None

    t0 = time.monotonic()
    if _persistent_wanted():
        async with _slots():
            waited = time.monotonic() - t0
            try:
                wav, warm = await _say_persistent(text, exe, model, timeout)
            except _VoiceGone as e:
                log.warning(f"piper: the voice process failed ({e}); this sentence goes one-off")
            else:
                if wav is None:
                    return None
                elapsed = time.monotonic() - t0
                log.info("piper: %d chars in %.2fs (waited %.2fs for a free voice, synthesis "
                         "%.2fs, %s)", len(text), elapsed, waited, elapsed - waited,
                         "voice already loaded" if warm else "loading the voice")
                return SynthResult(wav, elapsed, elapsed)
    return await _synthesize_piper_once(text, exe, model, timeout, time.monotonic())


async def _synthesize_piper_once(text: str, exe: str, model: str, timeout: float,
                                 t0: float) -> Optional[SynthResult]:
    """One sentence through its own piper.exe (the voice loaded afresh)."""
    workdir = Path(tempfile.mkdtemp(prefix="auvren-tts-"))
    out = workdir / "chunk.wav"
    waited = 0.0
    try:
        async with _slots():
            waited = time.monotonic() - t0
            try:
                proc = await asyncio.create_subprocess_exec(
                    *piper_argv(exe, model, str(out)),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.PIPE,
                    # Piper finds espeak-ng-data and its DLLs beside itself.
                    cwd=str(Path(exe).parent),
                    creationflags=winplat.no_window_flag(),
                )
            except OSError as e:
                log.error(f"piper: could not start {exe}: {e}")
                return None
            try:
                _, stderr = await asyncio.wait_for(proc.communicate(_one_line(text)),
                                                   timeout=timeout)
            except asyncio.TimeoutError:
                log.error(f"piper: no audio after {timeout:.0f}s, killing it")
                try:
                    proc.kill()
                    await proc.communicate()
                except Exception:
                    pass
                return None
        if proc.returncode != 0:
            log.error(f"piper exited {proc.returncode}: "
                      f"{(stderr or b'').decode(errors='replace').strip()[-300:]}")
            return None
        try:
            audio = out.read_bytes()
        except OSError:
            log.error("piper exited cleanly but wrote no audio")
            return None
        if audio[:4] != b"RIFF" or len(audio) <= 44:
            log.error("piper wrote something that is not a WAV with audio in it")
            return None
        elapsed = time.monotonic() - t0
        # A long `waited` is sentences queuing for PIPER_MAX_PARALLEL slots;
        # a long synthesis here is mostly start-up and model load.
        log.info("piper: %d chars in %.2fs (waited %.2fs for a free voice, synthesis %.2fs, "
                 "one-off process)",
                 len(text), elapsed, waited, elapsed - waited)
        return SynthResult(audio, elapsed, elapsed)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def piper_sample_rate(model: str) -> Optional[int]:
    """The voice's sample rate, from its .onnx.json, for diagnostics."""
    try:
        return int(json.loads(Path(model + ".json").read_text("utf-8"))["audio"]["sample_rate"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


# --- Fish Audio --------------------------------------------------------------

async def synthesize_chunk(text: str, *, api_key: str, voice_id: str,
                           client: Optional[httpx.AsyncClient] = None,
                           latency: str = "balanced", timeout: float = 15.0) -> Optional[SynthResult]:
    """One chunk through Fish Audio, as MP3 bytes."""
    text = (text or "").strip()
    if not text or not api_key:
        return None
    own = client is None
    client = client or httpx.AsyncClient(timeout=timeout)
    t0 = time.monotonic()
    first: Optional[float] = None
    buf = bytearray()
    try:
        async with client.stream(
            "POST", FISH_TTS_URL,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"text": text, "reference_id": voice_id, "format": "mp3", "mp3_bitrate": 128, "latency": latency},
            timeout=timeout,
        ) as resp:
            if resp.status_code != 200:
                log.error(f"TTS {resp.status_code} for {text[:40]!r}")
                return None
            async for part in resp.aiter_bytes():
                if first is None:
                    first = time.monotonic() - t0
                buf.extend(part)
    except (httpx.HTTPError, OSError) as e:
        log.error(f"TTS error: {e}")
        return None
    finally:
        if own:
            try:
                await client.aclose()
            except Exception as e:      # never turn a clean None into an exception
                log.debug(f"TTS client close failed: {e}")
    if not buf:
        return None
    return SynthResult(bytes(buf), first if first is not None else 0.0, time.monotonic() - t0)


# --- the one entry point -----------------------------------------------------

# How names are SAID. "Auvren" is OV-ren, /ˈɒvrən/; Piper's phonemizer reads
# the spelling as "oven" (heard back through Whisper as "Hey Oven"), so the
# voice is handed a spelling it says right. Only the audio changes: the text
# the browser shows, the transcript and the brain all keep "Auvren".
_SAY_AS = ((re.compile(r"\bAuvren\b", re.IGNORECASE), "Ovren"),)


def say_as(text: str) -> str:
    for pattern, spoken in _SAY_AS:
        text = pattern.sub(spoken, text)
    return text


async def synthesize(text: str, *, fish_api_key: str = "", fish_voice_id: str = "",
                     client: Optional[httpx.AsyncClient] = None) -> Optional[SynthResult]:
    """Speak one chunk with whichever engine is selected."""
    text = say_as(text)
    if engine() == ENGINE_FISH:
        return await synthesize_chunk(text, api_key=fish_api_key, voice_id=fish_voice_id,
                                      client=client)
    return await synthesize_piper(text)
