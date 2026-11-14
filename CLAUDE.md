# Auvren — Voice AI Assistant for Windows

## Overview
Auvren is a voice-first AI assistant for **Windows**, with a British-butler
persona, built to the owner's "Auvren Build Plan" (local Ollama brain, Piper
voice, wake word). It runs locally, thinks with a local
model under Ollama (or, with `JARVIS_BRAIN=claude`, a Claude Code process),
speaks with Piper, and hands development tasks to Claude Code — every
execution recorded as a *run* and watchable at `/dashboard`.

Some internal identifiers use `jarvis` — module names (`jarvis_mcp.py`,
`jarvis_memory.py`), `JARVIS_*` environment variables, the data layout — and
are kept so an existing `.env` and data folder keep working. User-facing text
says Auvren.

**Windows status.** Phase 1: startup, the run pipeline, session
watching, voice, the dashboard, opening Windows Terminal / Chrome / VS Code,
toast notifications. Phase 2: `screen.py` sees the screen through
`wincapture.py` (GDI + EnumWindows via ctypes, shrunk by `StretchBlt`,
PNG encoded in memory — never on disk); `dialog.py` answers a prompt by
writing one key into the session's CONSOLE (`console_keys.py`, a detached
helper: `AttachConsole(pid)` + `WriteConsoleInputW` — identity by pid, no
window focused); `session_steer.py` writes to the session's inbox, which on
Windows is a named pipe (`\\.\pipe\...`, `winplat.write_pipe`, checked to
be a local pipe before it is opened). The macOS internals stay in those
files for the Mac. CI runs the suite on real Windows and Ubuntu (both
required), and `build-exe` packs Auvren.exe on Windows and checks it starts
and serves its page. What CI cannot see is still unproven: the microphone,
wake word, hotkey, tray, screen capture and console keystrokes have not been
exercised on a real Windows desktop by the author.

## Quick Start
Read `skills/jarvis-setup/SKILL.md` first — it carries setup and debugging
facts (mic-in-Chrome-only, the per-port permission trap, subscription vs. API
key, what an expired login sounds like) that were only learned by hitting
them live, and this walkthrough assumes them. It was written on macOS: its
Accessibility and Terminal.app sections do not apply on Windows.

When a user clones this repo and starts Claude Code, help them:
1. Copy .env.example to .env
2. Install Ollama (ollama.com) and pull the brain's model:
   `ollama pull qwen3:4b` (or set `OLLAMA_MODEL`). Then install Claude Code
   (2.1.224 or newer) and log in with `claude` — coding runs, and the brain
   too with `JARVIS_BRAIN=claude`, use your Claude subscription, not an API
   key
3. Install the voice (Piper, offline, free):
   `powershell -ExecutionPolicy Bypass -File scripts\get_piper.ps1`
   — it downloads piper.exe and the en_GB-alan-medium voice into
   `data\piper\` and speaks a test sentence. Fish Audio is optional
   (`TTS_ENGINE=fish` + `FISH_API_KEY`).
   On Windows npm's `claude.cmd` is refused as a launcher (see `winplat.py`);
   use the native installer (`irm https://claude.ai/install.ps1 | iex`) or set
   `JARVIS_CLAUDE_PATH` to `claude.exe`.
4. Install Python dependencies: pip install -r requirements.txt — and, for
   speech recognition on the laptop, `pip install -r requirements-stt.txt`
   then `python stt.py --setup` (downloads base.en, lists mics)
5. Install the Playwright browser: python -m playwright install chromium
   (`read_page` / `look_at_page` need it)
6. Install frontend dependencies: cd frontend && npm install
7. Generate the SSL certs — see below, they are NOT optional (Git for
   Windows ships `openssl`, in Git Bash):
   `openssl req -x509 -newkey rsa:2048 -keyout key.pem -out cert.pem -days 365 -nodes -subj '/CN=localhost'`
8. Run the backend: python server.py --host 127.0.0.1
9. Run the frontend: cd frontend && npm run dev
10. Open Chrome (mic only works in Chrome) to http://localhost:5173
11. Click to enable audio, then say "Hey Auvren" (OV-ren) and speak

Do not pass `--reload` on Windows: uvicorn's reloader installs an event loop
that cannot start subprocesses, so the brain and every run would fail.
`server.py` ignores the flag there and says so.

**The certs are required for the dev-server workflow**, despite `server.py`
treating them as optional. `server.py` serves HTTPS only when `cert.pem` and
`key.pem` are both beside it, but `frontend/vite.config.ts` hard-codes its
proxy target as `https://localhost:8340`. Measured with a stand-in backend on
8340 and `npx vite`: with a plain-HTTP backend the Vite dev server itself
answers 200 while every proxied `/api` request returns **500**; with an HTTPS
backend the same request returns 200. The page loads either way, which is why
this presents as "the UI is up but nothing works" rather than as an error.

## Architecture
- **Backend**: FastAPI + Python (server.py, ~5800 lines)
- **Frontend**: Vite + TypeScript + Three.js (audio-reactive orb)
- **Communication**: WebSocket (JSON messages + binary audio)
- **AI**: one of two brains, chosen by `JARVIS_BRAIN`:
  - `local` (default) — `local_brain.py`: a local model under Ollama
    (`qwen3:4b` by default), streamed from `/api/chat` over `httpx`. Its
    tools run IN-PROCESS through `server.run_tool_call`, the same gate
    `/internal/tool` uses, so origin/taint/memory-writer rules apply
    unchanged. It is offered only `local_brain.LOCAL_TOOLS` (enforced in
    the brain, not just the prompt), and `CONFIRM_TOOLS` (`spawn_run`,
    `cancel_run`, `create_project`) are never run on the turn the model
    asks: code reads the exact arguments back and the next utterance must
    be a plain yes. Coding work goes to Claude Code via `spawn_run`.
  - `claude` — `brain.py`: a long-lived Claude Code process (Sonnet by
    default) on the user's subscription; no Anthropic API calls on the voice
    path
- **Speech recognition**: Chrome's Web Speech API (`STT_ENGINE=browser`) or
  ON THE LAPTOP (`stt.py`, used automatically once installed): `mic.MicHub`
  opens the microphone once and fans 80 ms frames out to the wake engine and
  `LocalEars` (energy VAD -> `Segmenter` -> faster-whisper base.en int8 on a
  worker thread). Its transcripts enter `_on_final_transcript` — the same
  path, gate, echo filter and brain a browser transcript takes; browser
  transcripts are ignored while it runs. The ears PAUSE while Auvren speaks
  (no echo cancellation on a raw mic), driven by `_voice_emit`'s status
  frames; the wake engine (if any) keeps listening and barges in. Whisper
  is primed (`hotwords`) with "Auvren" and the project names. Optional deps
  in `requirements-stt.txt`; the suite pins `STT_ENGINE=browser`
- **Wake word** (`wakeword.py`, on by default): "Hey Auvren" (OV-ren).
  Auvren is asleep until addressed. `WakeGate` is consulted where transcripts arrive in
  `/ws/voice` — asleep, a final is ignored and an interim never barges in.
  Awake = the wake word's window, OR held while he thinks/speaks (driven by
  the status frames `_voice_emit` sends), OR the follow-up window after he
  finishes, so a confirmation "yes" needs no second wake word. No
  pretrained model exists for "hey auvren", so it is matched in the
  TRANSCRIPT (`strip_wake_phrase`, with the measured mishearings "overn",
  "oven" accepted only after a greeting); the voice says the name via
  `tts.say_as` ("Ovren"). The audio engine (`WakeListener`: openWakeWord on
  the shared mic) runs only for a pretrained name (`WAKE_WORD=hey_jarvis`)
  or a trained `<data>/wakeword/hey_auvren*.onnx`, and is OPTIONAL — `requirements-wakeword.txt`,
  kept out of requirements.txt because it pulls onnxruntime/scipy/sklearn
  (and tflite on Linux). Without it, a transcript that opens with the wake
  phrase still wakes him. The browser gets `wake` frames for the orb
- **Background / summon**: `server.py --background` (run by
  `scripts/install_autostart.ps1` as `pythonw` at sign-in) serves the built
  page over loopback HTTP and logs to `<data>/logs/`. When the wake word (or
  a request) is heard with NO voice client connected, `_summon_app` opens
  Auvren's own window (`actions.open_app_window`: Chrome, else Edge,
  `--app=` on a profile in `<data>/app-window` so
  `--autoplay-policy=no-user-gesture-required` takes effect; loopback URLs
  only), holds the gate open, and keeps a same-breath request. The page
  plays its intro (`frontend/src/intro.ts`, `?summoned=1`) and sends
  `hello`; `_answer_summon` then says "Yes, sir?" or answers the request
- **Tray** (`tray.py`, Windows, optional `requirements-tray.txt`): pystray
  on its own thread (`run_detached`), the icon painted in code with Pillow
  per state (`server._tray_state`: down > muted > thinking/speaking > awake
  > asleep), refreshed from the same status frames, wake events, mute and
  brain-state callbacks. Menu actions run on the tray's thread and are
  handed to the loop; Quit raises SIGINT so uvicorn shuts down cleanly.
  "Start with Windows" writes the same Startup shortcut as
  `install_autostart.ps1` (fixed PowerShell script, paths via env)
- **Notes** (`notes_index.py`): the `search_notes` tool (both brains) over
  NOTES_DIRS — .pdf per page (PyMuPDF, optional `requirements-notes.txt`),
  .pptx per slide and .docx in parts (stdlib zip+XML), .txt/.md. SQLite FTS5
  (BM25) in `<data>/notes.db`, fused (RRF) with Ollama embeddings
  (`nomic-embed-text`) when pulled and numpy is present. Refreshed
  incrementally by a background task (`NOTES_REFRESH_SEC`). Results are
  wrapped untrusted and TAINT the turn ("a document in your notes")
- **Phone** (`phone.py`): a Telegram bot, long-polled (`getUpdates`, the
  laptop only dials out). Obeys ONE account (`TELEGRAM_OWNER_ID`, the id
  Telegram stamps on each message) in a private chat; everyone else is
  ignored silently; forwards are declined. A message becomes
  `brain.turn(origin="user", channel="phone")` — same gate, same taint —
  and the reply (narration before the last tool dropped) goes back as plain
  text. `current_channel == "phone"` makes `steer_session`/`answer_dialog`
  refuse (`PHONE_NEEDS_LAPTOP`: their safety is a read-back spoken at the
  laptop), and a local brain's held "shall I?" is confirmable only on the
  channel it was asked on. Voice notes: PyAV decode + the laptop's
  Whisper. `_away_notify` sends needs-you / run outcomes to the phone when
  no voice client is connected (`TELEGRAM_NOTIFY`). The token is scrubbed
  from the `httpx` logger. NOT offline: Telegram's servers carry it
- **PC tools** (`pc_tools.py`, `reminders.py`; the build plan's Phase 3),
  both brains: `web_search` (DuckDuckGo's HTML page over httpx, stdlib
  parser, no key; wrapped untrusted, taints, and like `read_page` is an
  origin-gated reader that survives taint), `set_volume` (Core Audio
  `IAudioEndpointVolume` via ctypes COM vtables), `set_brightness` (WMI
  through a FIXED PowerShell script, level in an env var; built-in panels
  only), `system_info` (kernel32 + `disk_usage`), `open_app` (Start-menu
  `.lnk` match, uninstallers skipped), `open_folder`/`open_file` (only
  inside `AUVREN_FOLDERS`; documents by extension — a script is refused,
  opening one runs it; reparse points refused; handed to `explorer.exe`
  by argv), `set_timer`/`set_reminder`/`list_reminders`/`cancel_reminder`
  (SQLite `<data>/reminders.db`, polled every 5 s by `_start_reminders`;
  a due one is spoken URGENT, sent to the phone/toast when nobody is at the
  laptop, and one missed while down is said late). All the changers are
  ACTING (user origin, shut on a tainted turn); `what_is_on_screen` is now
  offered to the local brain too
- **Typing** (Phase 5): the page's box sends `{"type":"typed"}` on
  `/ws/voice`; `_on_typed` barges in and hands it to `_handle_utterance` —
  no wake word, no echo filter (typing is deliberate). Replies (audio
  chunks' text, and `text` frames, now tagged with `utt`) are shown under
  it with `textContent`. `/` focuses the box, Esc hushes and blurs it
- **Hotkey** (`hotkey.py`): `RegisterHotKey` on its own message-pumping
  thread, `AUVREN_HOTKEY` (default `ctrl+alt+space`, `off`). Pressed: what
  the wake word does (`_on_hotkey`: barge in, `_wake_up("hotkey")`, or
  summon the window when the wake word is off). A combination another
  program holds is refused and logged, never stolen. The suite pins it off
- **Auvren.exe** (`auvren_app.py`, `app_paths.py`, `packaging/`):
  PyInstaller one-folder, two programs sharing `_internal`: `Auvren.exe`
  (windowed; double-click = start in the background and open the window
  with the intro, `AUVREN_OPEN_ON_START`; already running = just open a
  window; `--background` for Start-with-Windows) and `auvren-cli.exe`
  (console: `--setup speech|voice|wakeword|phone|browser`, and `--helper
  mcp|console-keys`, which is how a packed Auvren starts its own helpers —
  `sys.executable` is no longer python; `app_paths.helper_argv`). Packed,
  data and `.env` live in `%LOCALAPPDATA%\Auvren` (first run copies
  `.env.example`). `packaging/build.ps1` builds it (`-Lite`: without
  the optional speech/wake/tray/PDF deps; `-Dev`: fast iteration — reuses
  the venv and node_modules, no `--clean`, no installer) with timed,
  exit-code-checked stages, a transcript in `packaging/build-logs/`, and a
  smoke test that starts the packed exe and requires its page
  (`-SkipSmoke` skips); with Inno Setup 6 it also makes `Auvren-Setup.exe`
  (per-user, no admin);
  `.github/workflows/build-exe.yml` does the same on a Windows runner and
  smoke-tests the result. Not PySide6: the window is the existing web page
  in Chrome/Edge `--app` mode
- **TTS**: Piper by default (offline; `piper.exe --json-input` kept running
  with the voice loaded, one JSON line per sentence chunk, WAV out; a crash or
  hang costs that sentence a one-off `piper.exe`, `PIPER_PERSISTENT=0` uses
  one-offs always); Fish Audio optional (`tts.py`)
- **System**: Windows Terminal, Chrome/Firefox, VS Code exec'd directly —
  never through `cmd.exe` (`actions.py`); every Win32 seam in `winplat.py`
- **Runs**: every Claude Code execution goes through one recorded pipeline —
  `run_store.py` (SQLite) + `run_executor.py`, surfaced at `/api/runs`,
  `/ws/runs`, and the `/dashboard` UI
- **Internal tool channel**: the brain reaches Auvren's tools (session
  listing, steering, etc.) via a stdio MCP child that forwards
  `tools/call` to `POST /internal/tool` over loopback HTTP, bearing the
  token from `data_paths.ensure_tool_token()`.
- **The web boundary** (`web_auth.py`): one ASGI gate above the router.
  Every WebSocket handshake and every state-changing request must carry
  either an `Origin` Auvren serves from (localhost/127.0.0.1/[::1] on the
  API port or Vite's) or that same tool token. The browser needs no setup —
  it is same-origin through Vite's proxy, so it sends the `Origin` itself.
  There is no CORS: same-origin needs none, and sending none is what stops
  a hostile page reading the GETs that cannot be gated (a same-origin GET
  carries no `Origin` to check). The `Host` header IS checked on every
  request including reads, because DNS rebinding is the way around "no
  CORS". `--host` defaults to `127.0.0.1`; `0.0.0.0` still works and warns,
  and then needs `JARVIS_ALLOWED_ORIGINS`.

## The Run Pipeline
Nothing spawns Claude Code outside `RunExecutor`. Two invariants govern it:

1. **A run always reaches a terminal state.** `succeeded`, `failed`,
   `timed_out`, or `cancelled` — never left stuck in `running` or `queued`.
   Every exit path out of `_drive` writes a terminal status, and callers that
   create a run then hand it off must fail it if they throw before the
   executor takes ownership.
2. **Every state transition is a DB write BEFORE it is a notification.** The
   WebSocket is a cache-invalidation hint, never a source of truth; clients
   reconcile against `/api/runs`.

Two more rules for this area: no new npm or Python dependencies, and the
dashboard never uses `innerHTML` / `insertAdjacentHTML` — it renders
arbitrary LLM and file content, so everything goes through
`createElement` / `textContent`.

## Key Files
- `server.py` — Main server, WebSocket handler, HTTP API, action system
- `local_brain.py` — The default brain: a local Ollama model, the tool
  allowlist, spoken confirmation for consequential tools, auto-recovery
  when Ollama comes up late. Drop-in for `Brain` as far as server.py is
  concerned (same turn/ready/origin/taint surface)
- `brain.py` — The Claude brain (`JARVIS_BRAIN=claude`): one long-lived
  `claude -p` process on the user's Claude subscription, fed over stdin as
  stream-json
- `jarvis_mcp.py` — Stdio MCP server exposing Auvren's tools to the brain;
  forwards `tools/call` to `POST /internal/tool`
- `speech.py` — Sentence splitting and the scheduler that owns every
  utterance Auvren speaks
- `notes_index.py` — Notes/PDF/slide index and search behind `search_notes`
- `phone.py` — The Telegram bridge; `python phone.py --setup` finds your id
- `pc_tools.py` — Web search, volume, brightness, system info, opening apps/files
- `reminders.py` — Timers and reminders (SQLite), and how they are said
- `hotkey.py` — The global hotkey (`RegisterHotKey`)
- `auvren_app.py` — What Auvren.exe runs: start, open, `--setup`, `--helper`
- `app_paths.py` — Source vs packed: data/.env location, helper command lines
- `packaging/` — `auvren.spec` (PyInstaller), `build.ps1`, `auvren.iss` (Inno Setup)
- `mic.py` — `MicHub`: one microphone capture, fanned out to every listener
- `frontend/src/intro.ts` — The intro over the orb; longer when summoned
- `tray.py` — The tray icon: state icons, menu, Start-with-Windows shortcut
- `scripts/install_autostart.ps1` — Background start at Windows sign-in
- `stt.py` — On-device speech recognition: `EnergyVAD`, `Segmenter`,
  `Transcriber` (faster-whisper), `LocalEars`, `python stt.py --setup`
- `models/wakeword/hey_auvren_v0.1.onnx` — The trained "Hey Auvren" model
  (`scripts/train_wakeword.py`; synthetic voices only). Held-out: ~80% recall
  on unseen voices, 0.37 false wakes/hour on the half of openWakeWord's
  validation stream the threshold was not chosen on, 55/60 in a live
  runtime stream with none false. Not trusted alone (`engine_trusted`)
- `scripts/train_wakeword.py` — Retrains it (`requirements-train.txt`)
- `wakeword.py` — The wake word: `WakeGate` (pure window/hold/follow-up
  state), `strip_wake_phrase`, `WakeListener` (openWakeWord on the mic,
  optional deps), `python wakeword.py --setup`
- `tts.py` — Speech synthesis: Piper (default) or Fish Audio, one call per
  sentence chunk; `engine()` says which
- `winplat.py` — Every Win32 seam: `pid_alive` (never `os.kill(pid, 0)`,
  which TERMINATES on Windows), `kill_tree` (`taskkill /T /F`),
  `claude_argv` (resolves npm's `claude.cmd` to the real program, or
  refuses — cmd.exe would re-parse the brain's system prompt), reparse
  points, System32 paths
- `frontend/src/orb.ts` — Three.js particle orb visualization
- `frontend/src/voice.ts` — Web Speech API + audio playback
- `frontend/src/main.ts` — Frontend state machine
- `frontend/src/dashboard/` — The `/dashboard` run monitor (vanilla TS)
- `run_store.py` — SQLite `runs` / `run_events` tables, six-value status enum
- `run_executor.py` — Spawns `claude -p --output-format stream-json` and drives
  each run to a terminal state, streaming its events into the store
- `stream_parser.py` — Pure parsing of the stream-json output (no I/O)
- `builds.py` — The spec/brief/plan pipeline behind real, phased,
  multi-session builds (see "The Run Pipeline" above)
- `specs.py` — The review surface: reads back what Auvren proposed and what a
  build produced
- `projects_view.py` — The Projects tab: a read-only JOIN over runs,
  sessions, plans and the repo, by project
- `session_watch.py` — Watches every Claude Code session on the machine
  (process / conversation / project)
- `session_steer.py` — Sends a message into a running session's inbox (a
  Unix socket on macOS/Linux, a named pipe on Windows)
- `dialog.py` — Answers a permission prompt by sending one keystroke
  (macOS: Terminal.app by tty; Windows: the pid's console via `console_keys.py`)
- `console_keys.py` — The Windows key helper: one key into one console
- `wincapture.py` — Windows screen capture and window list (ctypes, stdlib PNG)
- `notifier.py` — Windows toast fallback (fixed PowerShell script, untrusted
  text only in environment variables) when no browser tab is
  connected to speak through
- `jarvis_memory.py` — Long-term memory: a folder of plain Markdown files the
  user can read and edit directly, not a database
- `usage_store.py` — Tracks the subscription's five-hour / seven-day
  rate-limit usage (there is no spend to report — see brain.py)
- `preflight.py` — First-run environment checks: Ollama and its model (local
  brain), `claude` CLI/login, the voice, cross-session steering (and the
  macOS-only Accessibility/Screen Recording checks off Windows)
- `claude_env.py` — The environment every spawned Claude Code child gets,
  including the `ANTHROPIC_*` scrub
- `actions.py` — System actions: Windows Terminal (PowerShell fallback),
  Chrome/Firefox by their own exe, VS Code as `Code.exe` (Notepad/Explorer
  fallback). Every program exec'd directly with argv, never via `cmd.exe`
- `browser.py` — Playwright. Only the headless half is live (`read_page`,
  `capture_page`, behind `read_page` / `look_at_page`); the headful
  `JarvisBrowser` search/research class is reachable from nothing but
  `tests/test_browser_integration.py`
- `screen.py` — Seeing the screen (Windows: `wincapture.py`; macOS:
  the window list (`osascript`) and one
  downscaled `screencapture` the brain sees as an MCP image block. Captured
  only on a turn the user drove, never persisted, never on a timer
- `repo_read.py` — Cheap, model-free reading of a repository (no `claude`
  subprocess)
- `project_maker.py` — Creates a new project directory from a spoken name,
  path-validated against the projects root
- `work_mode.py` — Vestigial. `is_casual_question` is imported by `server.py`
  and called by nothing; the Haiku-vs-`claude -p` routing it classified for is
  gone. Left in place only because a test pins it
- `data_paths.py` — Single source of truth for where data is written

## Where the author's own notes live
This repository ships nothing personal. Research notes, milestone
verification checklists and this project's own superpowers specs and plans
were moved to `.agents/`, which is ignored in full — do not re-add them, and
do not treat `git log` as their backup.

Note that `docs/superpowers/specs` and `docs/superpowers/plans` are still a
live convention: `builds.py` and `specs.py` create them **inside the projects
Auvren builds**. It is only this repository's own copies that are gone.

## Environment Variables
- `ANTHROPIC_API_KEY` — **read by nothing.** Not asked for in setup, not read
  by any module, and the `anthropic` SDK is not a dependency: Auvren's brain
  and every spawned run go through your Claude Code subscription login.
  `claude_env.child_env()` scrubs every `ANTHROPIC_*` variable from every
  spawned Claude Code child (brain and run pipeline alike) so the CLI can
  never bill an API key instead, and `preflight.py`'s `anthropic_key_leftover`
  check warns you if one is sitting in your `.env` — that is the only place
  the name appears in live code.
- `JARVIS_BRAIN` (optional, default `local`) — `local` (Ollama) or `claude`.
  The test suite pins `claude` in `tests/conftest.py`, so no test talks to a
  real Ollama; local-brain tests build `LocalBrain` against a fake one
- `OLLAMA_MODEL` (default `qwen3:4b`), `OLLAMA_HOST` (default
  `127.0.0.1:11434`; a bind-all `0.0.0.0` is dialled as loopback),
  `OLLAMA_NUM_CTX` (8192), `OLLAMA_KEEP_ALIVE` (`30m`) — the local brain.
  `JARVIS_BRAIN_TURN_TIMEOUT` (300 s) and `JARVIS_BRAIN_WARM_TIMEOUT`
  (900 s): on a CPU the model reads ~100 tokens/s, so start-up warms
  Ollama's prompt cache with the real persona + tools (`_warm`), and the
  local model is sent one-sentence tool descriptions (`_brief`).
  KEEP EVERY REQUEST A PREFIX-EXTENSION OF THE LAST: Ollama hoists every
  system message into the one system block at the top of the prompt
  (`collate` + qwen3's template; ported in `tests/ollama_prompt.py`), so
  anything that varies — a clock — goes on the user's message, never in a
  system message; a clock there cost a ~25 s full re-read on every new
  minute. History is trimmed against `num_ctx` (measured base tokens +
  `turn_reserve_tokens`), by half, so re-reads are rare.
  `JARVIS_BRAIN_KEEPWARM_SEC` (1200; 0 off) re-warms in idle time when
  the persona/tools change or before keep_alive would unload the model.
  Each request logs Ollama's own timings (`ollama #N: … read in …,
  queued=…`); the `latency:` line adds `queue` and `prompt_read`
- `HONORIFIC` (optional, default `sir`) — how Auvren addresses the user
- `NOTES_DIRS` (folders, `os.pathsep`-separated; unset = search_notes off,
  the suite unsets it), `NOTES_EMBED_MODEL` (`nomic-embed-text`),
  `NOTES_REFRESH_SEC` (300)
- `AUVREN_FOLDERS` (folders `open_folder`/`open_file` may reach,
  `os.pathsep`-separated; default Documents, Desktop, Downloads, Pictures,
  Music, Videos and NOTES_DIRS)
- `AUVREN_HOTKEY` (default `ctrl+alt+space`; `off`; the suite pins `off`)
- `AUVREN_HOME` (packed app only: where data and `.env` go; default
  `%LOCALAPPDATA%\Auvren`)
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_OWNER_ID` (both needed; unset = no
  phone; the suite unsets them), `TELEGRAM_NOTIFY` (1)
- `STT_ENGINE` (`auto` default: on-device when installed; `local`;
  `browser`), `STT_MODEL` (`base.en`), `STT_LISTEN_WHILE_SPEAKING`,
  `STT_VAD_MIN_RMS` (400), `STT_BEAM_SIZE` (1), `STT_THREADS`,
  `STT_LANGUAGE` (`en`), `MIC_DEVICE` (index or name; `WAKE_DEVICE` is the
  older spelling)
- `AUVREN_TRAY` (default on where installed; the suite pins `0`)
- `AUVREN_SUMMON` (default on; `0` never opens a window on the wake word),
  `AUVREN_APP_URL` (where that window points; default this server's built
  page, else the Vite dev server)
- `WAKE_WORD` (default `hey_auvren`; `off` disables; `hey_jarvis`; or a path to a custom
  `.onnx`), `WAKE_THRESHOLD` (0.5), `WAKE_WINDOW_SEC` (8),
  `WAKE_FOLLOW_UP_SEC` (8), `WAKE_DEVICE` (mic index or name). The suite
  pins `WAKE_WORD=off` in `tests/conftest.py` (the voice tests predate it,
  and no test may open the real microphone)
- `JARVIS_BRAIN_MODEL` (optional, default `sonnet`) — model for the Claude
  brain, always passed explicitly as `--model`
- `JARVIS_BRAIN_AUTOSTART` (optional, default `1`) — `0` builds the brain but
  never spawns it (every test sets this)
- `JARVIS_MUTE_MIC_DURING_SPEECH` (optional, default false) — fallback if echo
  rejection is not enough with a given microphone
- `TTS_ENGINE` (optional) — `piper` or `fish`. Unset: Piper if installed,
  else Fish if `FISH_API_KEY` is set, else Piper (and preflight says what is
  missing)
- `PIPER_PATH` / `PIPER_MODEL` (optional) — piper.exe and the voice's
  `.onnx` (its `.onnx.json` must sit beside it). Unset, they are found in
  `<data>\piper\` where `scripts\get_piper.ps1` puts them. Deliberately
  NOT writable through the settings API: `PIPER_PATH` names a program
- `PIPER_LENGTH_SCALE`, `PIPER_SPEAKER`, `PIPER_MAX_PARALLEL` (optional) —
  speaking rate, speaker of a multi-speaker voice, models loaded at once (2)
- `PIPER_PERSISTENT` (default `1`) — keep Piper running between sentences.
  Measured on an 8 GB laptop, a one-off process spent 1-12 s loading the
  voice for a few words. Piper prints a WAV's path before the file is
  closed, so `tts._whole_wav` waits for the RIFF size
- `SPEECH_FIRST_CHUNK_MAX` (optional; 90 with Piper, 160 with Fish) — how
  long a reply's first sentence may grow before speaking starts at a comma.
  Each cut is one more synthesis call: cheap for Piper kept loaded, a round
  trip for Fish. At ~23 characters/s from a CPU model, 90 starts a long
  first sentence ~1.1-1.5 s sooner than 160 (`speech.SentenceSplitter`)
- `FISH_API_KEY` (optional) — Fish Audio TTS, only with `TTS_ENGINE=fish`
- `FISH_VOICE_ID` (optional) — Fish voice model ID
- `USER_NAME` (optional) — Your name for Auvren to use
- `JARVIS_DATA_DIR` (optional) — Where Auvren writes everything: the SQLite
  database, memory Markdown, usage.json, the tool token. Defaults to `data/`
  (`data_paths.py`). Set it to run an isolated instance without touching live
  data — the test suite gives every test a fresh one this way.
- `JARVIS_SKIP_PERMISSIONS` (optional) — Defaults to true; passes
  `--dangerously-skip-permissions` to spawned runs, which have no TTY to
  answer a permission prompt
- `WEATHER_LOCATION_LABEL` / `WEATHER_LATITUDE` / `WEATHER_LONGITUDE` /
  `WEATHER_UNIT` (all optional) — override the auto-detected (public-IP)
  weather location and units
- `JARVIS_ALLOWED_ORIGINS` (optional) — extra origins the web boundary
  accepts, comma-separated. Only needed when the page is opened at an
  address Auvren does not serve from itself (a LAN IP, a tunnel). Their
  host names are also what the `Host` check accepts, so a `.local` or
  tailscale name has to be listed here to work at all
- `JARVIS_DEBUG_DOCS` (optional, default off) — serve `/docs`, `/redoc` and
  `/openapi.json`. That console has a "Try it out" button on every route
- `JARVIS_ENV_FILE` (optional) — where the settings endpoints read and write
  `.env`. Defaults to the repo's own; the test suite redirects it so no test
  can rewrite the developer's real configuration

## Testing
Run the suite as:

```bash
pytest
```

No flags. `pytest.ini` sets `testpaths` and deselects `-m "not browser"`, so a
bare run is the whole suite and touches neither the network nor the screen.

`tests/test_browser_integration.py` is marked `browser` (one `pytestmark` for
the file) because it drives `browser.py`, which launches Chromium with
`headless=False` on purpose and runs live searches. Run those with
`pytest -m browser`; they skip themselves if there is no network.

Everything else uses fakes at the subprocess seam — `piper`, `powershell`,
`taskkill`, `wt`, `claude` (and the macOS `screencapture`/`sips`/`osascript`
still in phase-2 files) are never really invoked; Win32 calls are faked in
`winplat`. The suite runs on Linux or Windows. If you add a test that
needs the network, a real window, or a real `claude`, mark it.

## Conventions
- Auvren personality: British butler, dry wit, economy of language
- Max 1-2 sentences per voice response
- The brain reaches Auvren's capabilities as MCP tools (`jarvis_mcp.py` ->
  `/internal/tool`), not by parsing `[ACTION:X]` tags out of its reply — that
  tag machinery is gone in full, including the last handler (`_execute_browse`),
  which lost its caller with the voice dispatch chain
- Programs are exec'd directly with argv — never `shell=True`, `start`,
  `os.startfile` on a file that could be a script, or a `.cmd`/`.bat` shim
- SQLite for runs, run events and usage (`run_store.py`, `usage_store.py`);
  long-term memory is plain Markdown files instead (`jarvis_memory.py`) —
  the user edits it directly, so it is never a database
