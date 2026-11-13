# Auvren

**A British-butler voice assistant for Windows — and a voice for Claude Code.**

> What works today on **Windows**:
> a local brain (Ollama, offline) that hands coding to Claude Code, voice
> (Piper, offline), speech recognition on the laptop (faster-whisper), a wake
> word ("Hey Auvren"), the run pipeline, session watching, the dashboard,
> opening Windows Terminal / Chrome / VS Code, toast notifications, looking
> at the screen, answering a session's permission prompt, and messaging
> another session. The last three were written against the Win32 API and
> are not yet tested on a real Windows machine.

Auvren is a British butler who sits on top of the Claude Code you already pay
for. You talk to him. He brainstorms a project with you out loud, one question
at a time; when you have settled on something he writes the design down as a
file in your project; then he starts a real Claude Code session on it and
drives it through plan → review → execute. While it runs he watches every
Claude Code session on your machine, and when one of them is stuck waiting on
a human he tells you which one, out loud, without you having to look.

> "Will do, sir."

![Six seconds of the Auvren orb while he is speaking, looping. Two thousand
particles hold the shape of a hollow blue sphere, wired together by faint lines
between the ones that drift close enough; a bright rim catches its lower edge.
Through each spoken phrase the sphere swells and brightens and leans towards
you, then falls back and contracts through the pause before the next one, three
times over, while the camera drifts a few degrees around
it.](docs/images/orb-speaking.gif)

*What you actually look at while you talk to him: `frontend/src/orb.ts`,
rendered live. The audio driving the pulse is synthetic — a speech-shaped
envelope fitted to a measurement of the real analyser, not a recording of his
voice — but every pixel is that file running. Regenerate with
`scripts/make_orb_loop.py`.*

![A twenty-three second walkthrough of the Auvren dashboard, looping. It opens
on Runs: a red "Needs Attention" panel over a failed run and a timed-out one,
then Active and History, every row carrying the project, the prompt, a status
pill, elapsed time and tokens. A run opens to show its prompt, cost, model and
live transcript. The Sessions tab shows every Claude Code conversation on the
machine grouped by project; clicking a blocked one swaps the right-hand column
from a tally into a red band reading "waiting on you for 51m — permission
prompt", with the question the CLI actually asked quoted underneath. Specs
shows a design document with big numbered sections you answer by voice.
Projects drills into one project's conversations, runs and build progress.
Usage ends on the subscription's two gauges — a five-hour window at 62 per
cent and a seven-day one at 84 per cent.](docs/images/dashboard-walkthrough.gif)

*The whole dashboard, clicked through. Fictional sample data throughout — the
projects, prompts, people and figures in every screenshot on this page are
invented.*

---

## What it costs

**No AI API usage, and none is possible.** Auvren's brain is a Claude Code
process running on *your* Claude subscription — the same login you use in the
terminal. There is no Anthropic API key anywhere on the voice path, and there
is no way to accidentally put one there:

```python
# claude_env.py
SCRUBBED_ENV_PREFIXES = ("CLAUDE_CODE_", "ANTHROPIC_")
SCRUBBED_ENV_KEYS = {"CLAUDECODE"}
```

Every Claude Code process Auvren spawns — the brain and every build — is
launched through `claude_env.child_env()`, which strips **every** `ANTHROPIC_*`
variable out of the environment first. This is deliberate and it is not a
nicety: the CLI silently *prefers* an inherited `ANTHROPIC_API_KEY` over your
login, and `claude auth status` goes on reporting `loggedIn: true` while
billing quietly moves onto the key. So Auvren removes the key rather than
trusting itself not to pass it. Leave one in your `.env` if you like — the
startup check will warn you it is there, and the brain will still never see it.

![The dashboard's Subscription panel, measured three minutes ago: a 5-hour
session gauge at 62 per cent that resets at 6:00pm, and a 7-day week gauge at 84
per cent that resets Sunday at 8:00am. Underneath, a note headed "what the CLI
reports": two windows, and no separate per-model
limit.](docs/images/dashboard-usage.png)

*So the number that matters is not a dollar figure — it is how much of your
subscription's two windows is gone. Fictional sample data.*

**The voice is free.** Auvren speaks with [Piper](https://github.com/rhasspy/piper),
which runs offline on your CPU — no key, no account, no per-word bill.
[Fish Audio](https://fish.audio/) is still supported if you prefer its hosted
voices (`TTS_ENGINE=fish` plus `FISH_API_KEY`); that one is paid. If no voice
is set up, Auvren's replies appear as text in the browser instead, and the
startup check says what is missing.

## What he does

- **Brainstorms out loud.** The conversation is the design phase. He asks one
  question at a time, offers two or three approaches, and does not start
  anything until you have agreed on one.
- **Writes the design down.** What you agreed goes on disk as
  `docs/superpowers/specs/YYYY-MM-DD-<topic>-design.md` *inside the project
  being built* — before a single process is spawned. You can read it back by
  numbered section and approve it by voice, or open it on the dashboard.
- **Drives the build.** A build is a real `claude -p` session handed a brief
  that tells it to write a phased plan, review that plan against the spec,
  then execute it task by task under test-driven development, ticking the
  plan's checkboxes as it goes. "How far has it got" is answered by reading
  those checkboxes, not by guessing.
- **Watches every Claude Code session on the machine** — not just his own. Ask
  "which of my sessions are waiting on me?" and he checks live. (Posting a
  message into one and pressing a key in its window are not available on
  Windows yet.)
- **Interrupts you when it matters.** A session that needs a human gets said
  out loud immediately; a session that merely finished gets batched into one
  sentence at the next pause. If nobody has the browser tab open, it becomes a
  Windows toast notification instead.
- **Remembers.** Long-term memory is a folder of plain Markdown files, one
  fact per file, with an index the brain always sees. You can read and edit it
  in any text editor.
- **Records everything.** Every Claude Code process Auvren starts is a *run*:
  a row in SQLite with its prompt, project, status, token usage and the full
  event stream. Watch them live at `/dashboard`.

![The Runs view of the Auvren dashboard. A red "Needs Attention" panel holds a
failed run and a timed-out one, with the failure's exit code and error printed
under it. Below that, an Active panel with one run in progress and one queued,
then History. Every row shows the project, the prompt the run was given, a
status pill, how long it took, tokens spent, and the
time.](docs/images/dashboard-runs.png)

*The Runs view. Every Claude Code process Auvren starts is a row here, with
the prompt that started it. Fictional sample data.*

The dashboard has six tabs — Runs, Sessions, Memory, Specs, Projects and
Usage. Usage shows what your subscription's five-hour and seven-day windows
have left, and who spent it.

![The Sessions view. On the left, a "Needs You" panel with two blocked
sessions, then every Claude Code session on the machine grouped by project and
labelled needs you, working, shell, idle, gone or unknown. On the right, the
selected session: a red band saying it has been waiting on you for 51 minutes
at a permission prompt, that only your keystroke can answer it, and, quoted
underneath, the question the CLI actually
asked.](docs/images/dashboard-sessions.png)

*Sessions, with a blocked one open beside the list. The reason a session is
stuck is the CLI's own words, not a guess. Fictional sample data.*

## Requirements

- **Windows 10 or 11.** The terminal, browser and notification actions are
  Windows-specific (`actions.py`, `notifier.py`, `winplat.py`).
- **Google Chrome.** Not a preference — a constraint. The microphone uses the
  Web Speech API (`SpeechRecognition` / `webkitSpeechRecognition`, see
  `frontend/src/voice.ts`), which Firefox has never implemented. There is no
  server-side transcription to fall back on yet.
- **Claude Code, installed and logged in** — the native build, 2.1.224 or
  newer: `irm https://claude.ai/install.ps1 | iex` in PowerShell, then run
  `claude` once and log in. npm's `claude.cmd` shim is refused as a launcher,
  because `cmd.exe` would re-parse the brain's prompt; if that is what you
  have, point `JARVIS_CLAUDE_PATH` at a `claude.exe`.
- **Python 3.11+** and **Node.js 18+**.
- **Ollama** for the brain ([ollama.com](https://ollama.com)), with a model
  that supports tool calling: `ollama pull qwen3:4b`. Prefer Claude Code as
  the brain instead? Set `JARVIS_BRAIN=claude` and skip Ollama.
- **Piper** for the voice — one script installs it (below).
- **Windows Terminal** is used when present; otherwise a PowerShell window.

## Setup

In PowerShell:

```powershell
git clone <your fork of this repo> auvren
cd auvren

copy .env.example .env

pip install -r requirements.txt
python -m playwright install chromium    # for read_page / look_at_page

cd frontend; npm install; cd ..

powershell -ExecutionPolicy Bypass -File scripts\get_piper.ps1

ollama pull qwen3:4b
```

**The brain.** By default Auvren thinks with that local model: it answers
on its own and hands coding work to Claude Code as a recorded run. Starting a
run, stopping one or creating a project is always read back to you first —
"Shall I start Claude Code in sitearc, to fix the login bug?" — and happens
only when you say yes. If Ollama is not running when the server starts,
Auvren says so and comes up by itself once it is.

**Your notes.** Point Auvren at the folders where your notes, PDFs and
slides live and he answers from them, naming the file and page:

```env
NOTES_DIRS=C:\Users\you\Documents\Sem3;C:\Users\you\OneDrive\Notes
```

PDFs need `pip install -r requirements-notes.txt`; Word, PowerPoint, `.txt`
and `.md` need nothing. Searching is by keyword out of the box; `ollama pull
nomic-embed-text` adds search by meaning, so "inheritance" also finds the
slide that only says "subclass extends". Everything stays on the laptop, and
the index (`data\notes.db`) re-reads only files that changed.

**Auvren.exe.** Build it once with
`powershell -ExecutionPolicy Bypass -File packaging\build.ps1` (add `-Lite`
for a smaller build without on-device speech, the wake-word engine, the tray
and PDF reading; add `-Dev` while hacking — it reuses what is already
installed and skips the installer, so later builds take a fraction of the
first). Each stage prints its duration, the whole build is logged to
`packaging\build-logs\`, and the packed program is started once and must
serve its page before the build counts as good. You get `dist\Auvren\Auvren.exe`, plus an installer,
`dist\Auvren-Setup.exe`, if Inno Setup 6 is installed. Or run the
**build-exe** workflow from the repository's Actions tab and download both.
Double-click Auvren.exe and everything starts and his window opens; double-click
it again later and it just opens the window. It keeps its settings and data in
`%LOCALAPPDATA%\Auvren` (edit the `.env` there). One-time setup steps run from
the same folder: `auvren-cli --setup voice`, `--setup speech`, `--setup phone`,
`--setup browser`. Ollama and Claude Code are installed separately, as before.

**Type instead of talking.** There's a box under the orb (press `/` to jump
to it); what you type goes straight to Auvren, with no wake word, and his
reply is shown as well as spoken. **Ctrl+Alt+Space** anywhere in Windows does
what "Hey Auvren" does (change it with `AUVREN_HOTKEY`).

**Your PC.** "Open Spotify", "set the volume to 40", "brightness down a
bit", "how's the battery?", "open my DSA folder", "open the Module 3 PDF",
"a timer for ten minutes", "remind me at five to call mum", "search the web
for…". Apps come from your Start menu; folders and documents only from your
own folders (Documents, Desktop, Downloads, Pictures, Music, Videos and your
notes — change them with `AUVREN_FOLDERS`), and a program or script is never
opened, because opening one runs it. Timers and reminders survive a restart;
if one came due while Auvren was off, he says it as soon as he's back. Web
search uses DuckDuckGo with no key, needs the internet, and he says when he
searched. Brightness works on a laptop's own screen, not an external monitor.

**On your phone.** Make a Telegram bot and Auvren answers you there: text
him, or send a voice note (transcribed on the laptop, if on-device speech
recognition is installed). When you're away from the laptop, what he would
have said to an empty room — a run failed, a session wants you — arrives as
a message instead.

1. In Telegram, message **@BotFather**, send `/newbot`, and put the token in
   `.env` as `TELEGRAM_BOT_TOKEN=...`
2. Run `python phone.py --setup` and message your bot; it prints your
   account's id. Put it in `.env` as `TELEGRAM_OWNER_ID=...` and restart.

Only that account is answered, and only in a private chat; anyone else who
finds the bot is ignored in silence. Forwarded messages are declined (they
are someone else's words). Steering another session or pressing a key in
one stays laptop-only, because the safety there is a spoken read-back you
could interrupt. The laptop only dials out (long polling): nothing listens
on the internet. This is the one part of Auvren that is **not** offline —
messages pass through Telegram's servers. WhatsApp is not offered: its API
needs a public webhook and a business account.

**Listening on the laptop.** Install on-device speech recognition and the
microphone never leaves your machine, and any browser works — not just Chrome:

```powershell
pip install -r requirements-stt.txt
python stt.py --setup
```

It is used automatically from the next start (`STT_ENGINE=browser` to keep
Chrome's recogniser). A raw microphone has no echo cancellation, so while
Auvren is speaking he stops listening; say "Hey Auvren" or press Esc to cut
him off (with headphones, `STT_LISTEN_WHILE_SPEAKING=1`).

**In the background.** Auvren can run with no window open and still hear
"Hey Auvren": when he does, he opens his own window — an intro plays — and
asks what you want, or answers what you said in the same breath ("Hey
Auvren, what time is it?"). To have him start with Windows:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install_autostart.ps1
```

Install the tray icon too — while no window is open it is the only sign he
is running:

```powershell
pip install -r requirements-tray.txt
```

It shows his state at a glance (dim ring asleep, bright listening, white
core thinking or speaking, struck through muted, red when something is down
— the tooltip says what), and its menu has Open Auvren (or double-click),
Dashboard, Listen now, Mute microphone, Start with Windows, Show log and
Quit.

The script builds the page once, adds `pythonw server.py --background` to your
Startup folder (no console; logs in `data\logs\auvren.log`) and starts it.
`-Remove` undoes it. It needs on-device speech recognition (above): with no
page open, Chrome's recogniser has nobody to listen for. The window is Chrome
— or Edge, which every Windows has — on a profile of its own, so it may speak
before you have clicked anything.

**The wake word.** Auvren is asleep until you say **"Hey Auvren"** (OV-ren) —
the orb dims and the page says what to say. He then listens for one request,
stays awake while he answers, and for a few seconds after, so you can reply
"yes" without waking him again. Say it in one breath ("Hey Auvren, what time
is it?") or pause after it. It is heard two ways: by speech recognition
(installed above), and by a small audio model trained for "Hey Auvren" that
ships in `models/wakeword/` — which also hears it while Auvren is talking, so
it can cut him off. Install its engine with
`pip install -r requirements-wakeword.txt` then `python wakeword.py --setup`.
`WAKE_WORD=off` brings back always-listening.

The model was trained on synthetic voices only (`scripts/train_wakeword.py`):
on voices it never trained on it catches about 80% of phrases, and on
openWakeWord's validation recordings it false-wakes about 0.4 times an hour.
That is why speech recognition keeps listening for "Hey Auvren" too
(`WAKE_ENGINE_ONLY=1` to rely on the model alone). Record 20–50 clips of your
own voice saying it and retrain with `--my-recordings` for the real accuracy.

`get_piper.ps1` downloads `piper.exe` and one voice (`en_GB-alan-medium`, a
British male voice; pass `-Voice en_US-ryan-high` or any name from the
[Piper voice list](https://huggingface.co/rhasspy/piper-voices) for another)
into `data\piper\`, then speaks a test sentence. Auvren finds them there on
its own.

**The `.env`.** `.env.example` documents the lot; with Piper nothing is
required. The usual optional ones:

```env
# USER_NAME=Tony            # what he calls you
# JARVIS_BRAIN_MODEL=sonnet # the brain's model
# TTS_ENGINE=fish           # use Fish Audio instead of Piper...
# FISH_API_KEY=...          # ...with your key
```

**Generate the certificates.** These are not optional. Git for Windows ships
`openssl`; run this in Git Bash:

```bash
openssl req -x509 -newkey rsa:2048 -keyout key.pem -out cert.pem -days 365 -nodes -subj '/CN=localhost'
```

`server.py` serves HTTPS whenever `cert.pem` and `key.pem` sit beside it, and
`frontend/vite.config.ts` proxies `/api` and `/ws` to
`https://localhost:8340`. Without the pair the backend serves plain HTTP, the
dev server's proxy cannot reach it, and every API and WebSocket call through
the front end fails with a 500 while the page itself still loads — a confusing
way to spend an evening. Generate them once and forget about them.

Then, in two terminals:

```powershell
python server.py --host 127.0.0.1        # terminal 1
cd frontend; npm run dev                 # terminal 2
```

Leave off `--reload` on Windows — uvicorn's reloader uses an event loop that
cannot start subprocesses, so `server.py` ignores it there.

Open **Chrome** at `http://localhost:5173`, click the page once to allow
audio, and speak. The dashboard is at `http://localhost:5173/dashboard.html`.

> **Who can reach it.** `--host` defaults to `127.0.0.1` — this machine only.
> Everything Auvren serves acts with your full authority: `POST /api/runs`
> spawns `claude --dangerously-skip-permissions`, `/api/sessions` reads every
> Claude Code conversation you have. A strict `Origin` check stands in front
> of every WebSocket and every state-changing route, so a web page you happen
> to be visiting cannot open `/ws/voice` and speak as you. There is nothing
> to configure: the page is same-origin, so the browser sends an `Origin` no
> page can forge.
>
> An `Origin` is only unforgeable when a *browser* sets it, though. Anything
> speaking raw HTTP can claim to be the dashboard, so a client with no
> `Origin` — a script, the brain's own MCP child — must instead present the
> token in `<data-dir>/jarvis/tool-token`, and on the network the loopback
> bind is the rest of the answer. `--host 0.0.0.0` still works if you mean
> it; set `JARVIS_ALLOWED_ORIGINS` to the address you will actually open the
> page at, or the browser will be turned away too.
>
> This is one of five deliberate trust decisions in this design — see
> [What this trusts, and why](#what-this-trusts-and-why) before you run it.

One more thing about Chrome: the microphone permission is scoped to the
**origin including the port**. If you restart Vite and it lands on 5174, the
grant does not follow, and Chrome will not re-prompt — it just stays denied,
silently. If the mic stops working after everything else looks right, check
that the port has not moved.

## Connections: bring your own

Auvren ships connected to nothing, because the useful thing is not our guess at
what you use — it is the door. Any MCP server works. Put its `mcpServers` block
into `data/jarvis/connections.json`:

```json
{
  "mcpServers": {
    "notion": {
      "command": "npx",
      "args": ["-y", "@notionhq/notion-mcp-server"],
      "env": { "NOTION_TOKEN": "secret_..." }
    }
  }
}
```

That is the block from the server's own README, unchanged. Restart Auvren and
ask him **"what are you connected to?"** — he answers from what actually
started, names anything that would not start and why, and tells you what it
costs him. (About 250 tokens of his context per tool, on every turn — a
measured figure, and counted against the tools that actually loaded rather than
the ones you meant to load. It is not charged against how much of your
conversation he remembers.)

Your other MCP servers are deliberately ignored. Auvren runs with
`--strict-mcp-config`, so nothing in `~/.claude.json` or Claude Desktop reaches
him unless you put it in that file yourself — connecting something to Auvren
should be a thing you did, not a thing you inherited.

Whatever a connected server returns is treated the way a web page is: reported,
never obeyed. You vouched for the server's code when you installed it; you did
not write the ticket, the email, or the shared page it hands back.

See `skills/jarvis-setup/SKILL.md` for the longer walkthrough — including what
to do when a server does not start.

Earlier versions of Auvren came wired to Apple Calendar, Mail and Notes
instead. Those are gone: they cost three AppleScript permission prompts on
first launch, before you had heard him say anything, for an assistant whose job
is building software. A door you choose is worth more than three we picked.

## How it works

```
Microphone → Chrome Web Speech API → WebSocket → FastAPI (server.py)
                                                      │
                                                      ▼
                                        the brain (brain.py) — ONE long-lived
                                        `claude -p` process on your subscription
                                                      │
                    ┌─────────────────────────────────┼──────────────────────────────┐
                    ▼                                 ▼                              ▼
        speech.py → Piper ─────→ speaker    MCP tools (jarvis_mcp.py       session_watch.py
                                             → POST /internal/tool)     (every Claude Code
                                                      │                  session on the machine)
                                                      ▼
                                        RunExecutor → run store (SQLite)
                                                      │
                                                      ▼
                                        /api/runs + /ws/runs → /dashboard
```

The brain is **one persistent process**, not a request per turn. Your
transcript is written to its stdin; its reply streams back and is split into
sentences as it arrives, so the first words are already being spoken while the
rest is still being written. It reaches Auvren's own capabilities as MCP tools
over a stdio channel that forwards to `POST /internal/tool`. The exact set
is the allowlist at the top of `brain.py`, which is the list to read rather
than a number to quote here.

What it does *not* get is a way to act on something it has just read off the
web. A turn that used `WebSearch`, `WebFetch`, `read_page` or `look_at_page`
is refused every acting tool for the rest of that turn, and no acting tool
runs at all unless the turn began with you speaking. Text that arrives from a
web page, a screenshot or another session's transcript is untrusted, and is
treated that way.

Anything spawned as real work goes through one recorded pipeline, and two
invariants hold throughout it:

1. **A run always reaches a terminal state** — `succeeded`, `failed`,
   `timed_out` or `cancelled`. Never stuck in `running`.
2. **Every state transition is a database write before it is a
   notification.** The WebSocket is a cache-invalidation hint, never a source
   of truth; the dashboard reconciles against `/api/runs`.

| Layer | Technology |
|-------|-----------|
| Backend | FastAPI + Python (`server.py`) |
| Frontend | Vite + TypeScript + Three.js (voice UI), vanilla TS (dashboard) |
| Communication | WebSocket — JSON messages, base64 MP3 audio |
| Brain | One long-lived `claude -p` process, Sonnet by default, on your subscription |
| Voice | Piper (offline, default) or Fish Audio, one call per sentence |
| System | Windows Terminal, Chrome, VS Code, toast notifications — exec'd directly, never via `cmd.exe` |
| Storage | SQLite for runs and usage; plain Markdown for memory |

### Key files

| File | Purpose |
|------|---------|
| `server.py` | The server: WebSocket handler, HTTP API, every `/internal/tool` handler |
| `brain.py` | The voice brain — spawning, turns, restarts, context rotation |
| `claude_env.py` | The environment every spawned child gets, including the `ANTHROPIC_*` scrub |
| `jarvis_mcp.py` | Stdio MCP server exposing Auvren's tools to the brain |
| `speech.py` | Sentence splitting, echo rejection, barge-in, and the queue of everything Auvren says |
| `tts.py` | Piper or Fish Audio synthesis — the whole voice, in one file |
| `winplat.py` | Every Win32 seam: process liveness, tree kill, the `claude` launcher |
| `builds.py` | Spec, brief and plan: the pipeline behind a real multi-hour build |
| `specs.py` | The review surface — reading a design back by numbered section, and approving it |
| `run_store.py` | SQLite `runs` / `run_events`, and the six-value status enum |
| `run_executor.py` | Spawns runs and drives each to a terminal state |
| `stream_parser.py` | Pure parsing of Claude Code's stream-json output (no I/O) |
| `session_watch.py` | Watches every Claude Code session on the machine |
| `session_steer.py` | Posts a message into a running session's inbox (Unix socket, or a named pipe on Windows) |
| `dialog.py` | Presses one key in the Terminal tab that owns a session |
| `jarvis_memory.py` | Memory as a folder of Markdown files, not a database |
| `jarvis_home/CLAUDE.md` | Auvren's persona and rules — the file to edit to change who he is |
| `preflight.py` | First-run checks: CLI version, login, Accessibility, Fish key |
| `data_paths.py` | The single source of truth for where Auvren writes |
| `frontend/src/voice.ts` | Web Speech API, audio playback |
| `frontend/src/orb.ts` | The Three.js particle orb |
| `frontend/src/dashboard/` | The dashboard (vanilla TS, no framework) |

## What this trusts, and why

Five things below are true on purpose. Each is a trade-off Auvren's design
made deliberately, not a bug waiting for a fix — know them before you run it.

**A directory name can put words in Auvren's mouth.** To say *which* session
he means — "hammer in Desktop," not "one of them" — Auvren composes a voice
name out of directory names and a conversation's title, and accepts up to
~60 characters of letters, digits, spaces and light punctuation (`,.-/+'`)
in it (`_said_name` in `server.py`; `_plain_phrase` accepts the same class
for a session's `waitingFor`). Anyone who can create a directory on this
machine, or write a Claude Code roster file's `waitingFor` field, can put
those words into a sentence Auvren speaks aloud. There is no separator, no
`<`, `>`, `"` or `=` in the allowed set, so it cannot forge a whole line or
close a wrapper — only words, never a fake instruction with structure. The
alternative is an assistant that cannot name what it is looking at.

**The taint gate stops action, not persuasion.** Anything Auvren reads from
a web page, a file, another session, a run, the screen or a connected MCP
server is marked untrusted, and every acting tool is refused for the rest
of that turn — for the two tools that write memory, the rest of that
generation (`_untrusted_content_refusal`, `TAINTING_TOOLS`, `MEMORY_WRITERS`
in `server.py`). This does **not** mean text an attacker suggested is never
acted on — nothing tracks where a sentence in the brain's context came from,
so a suggestion planted by something Auvren read is still sitting there when
you next speak. It means you have to ask again, in your own words, on a turn
that opened clean. That is the strongest guarantee this design can actually
keep, not a claim that the suggestion is gone.

**Every spawned run has full privileges.** `JARVIS_SKIP_PERMISSIONS`
defaults on, so every run passes `--dangerously-skip-permissions`
(`run_executor.py`) — there is no TTY to answer a permission prompt, so
without it a run hangs forever instead of doing its job. A run is therefore
a full-privilege process on your machine, in whatever directory you pointed
it at, scrubbed only of `ANTHROPIC_*`/`CLAUDE_CODE_*` environment variables
(`claude_env.py`), not of filesystem access. It can write anything you could
write by hand, including the Claude Code session roster and transcripts that
Auvren himself later reads back as another session's words.

**Loopback is trusted.** Anything on this machine that can present an
`Origin` of `http://localhost:5173` through `5180`, or the API port itself
(`DEV_SERVER_PORTS`, `JARVIS_DEFAULT_HOST` in `web_auth.py`), gets the same
access a browser tab gets — including starting a run — because that is the
same window Vite's own dev-server restarts land in. Any other process on
your machine bound to one of those ports gets it too. `--host 0.0.0.0`
widens the same trust to your LAN and prints a warning when you do it. The
other door is the bearer token in `<data-dir>/jarvis/tool-token`, written
`0600` (`data_paths.ensure_tool_token`) so only your user account can read
it.

**A dropped audio ack degrades hearing for up to 45 seconds.** The browser
acks each chunk of speech as it finishes playing; Auvren uses that to relax
echo rejection for the one- and two-word replies people actually interrupt
with ("now," "yes"). If the tab crashes or the socket drops, no more acks
arrive, that relaxation stays off, and a short reply matching Auvren's last
sentence can be discarded as an echo of himself — until the `ack_timeout`
watchdog (45 seconds, `speech.py`) gives up on the chunk and settles it.
Reload the tab if a short answer seems to be getting ignored.

## Make it yours

This is a starting point, not an appliance. The whole idea is that you clone
it and bend it to what you do. The seams are deliberately obvious:

- **His personality** lives in `jarvis_home/CLAUDE.md` — how he speaks, what
  he refuses to say, what he does when he is unsure. It is copied into his
  data directory on first run; edit that copy and it is never overwritten, or
  edit the template and it ships to a fresh install. If you want something
  other than a British butler, this is the only file you need to touch.
- **His voice** is `tts.py`: one HTTP call, sixty-odd lines. Swap in a
  different provider, or a local model, without touching anything else.
- **His tools** are the `TOOL_HANDLERS` table in `server.py`, exposed to the
  brain through `jarvis_mcp.py` and gated by an allowlist in `brain.py`.
  Adding one means writing a handler and naming it in those two places.
- **The look** is `frontend/src/dashboard/theme/` — four CSS files, tokens
  first. `frontend/dashboard-preview.html` renders every component on one page
  against the real stylesheet, so you can redesign without running the
  backend. The screenshots above are renders of that page.
- **The orb** is `frontend/src/orb.ts`, self-contained Three.js.

Contributions are welcome, and the most useful ones are the ones this cannot
do yet: Linux support, more voices, and a mobile client. Please open an issue before a large PR.

## Development

```bash
pytest
```

That runs the whole suite — around 1,640 tests — and touches neither the
network nor your screen. Nine browser tests are deselected by default because
they visit real URLs and `browser.py` launches Chromium with `headless=False`
on purpose, so they open windows on your desk. Run those deliberately:

```bash
pytest -m browser
```

No test spawns a real `claude` process, and none should. `tests/conftest.py`
sets `JARVIS_BRAIN_AUTOSTART=0` for the whole suite.

Everything Auvren writes — the SQLite database, the memory folder, usage
tracking, the internal tool token — lives under `data/`, which is ignored in
full. Point `JARVIS_DATA_DIR` somewhere else to run an instance without
touching your real data:

```bash
JARVIS_DATA_DIR=/tmp/jarvis-scratch python server.py --host 127.0.0.1
```

## License

Free for personal, non-commercial use. See [LICENSE](LICENSE) for the terms.

## Credits

Runs on [Ollama](https://ollama.com), [Piper](https://github.com/rhasspy/piper),
[Claude Code](https://claude.com/claude-code) and
[Fish Audio](https://fish.audio).

Inspired by the AI that started it all — Tony Stark's Auvren.

> **Disclaimer:** This is an independent fan project and is not affiliated
> with, endorsed by, or connected to Marvel Entertainment, The Walt Disney
> Company, or any related entities. The Auvren name and character are property
> of Marvel Entertainment.
