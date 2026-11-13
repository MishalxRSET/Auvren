"""Auvren on your phone: a Telegram bot that is a second mouth and ear.

Text Auvren (or send a voice note) from anywhere; he answers in the chat,
with the same brain, the same tools and the same gate as the laptop. When
nobody is at the laptop, what he would have said out loud — a run failed, a
session wants you — goes to the phone instead.

Why Telegram: the bot is driven by LONG POLLING (`getUpdates`), so the
laptop only ever dials out. No public address, no port forwarding, no
webhook, nothing listening on the internet. WhatsApp's API cannot be used
that way (it needs a public webhook, and a Meta business account), so it is
not offered.

**Who may talk to him.** A bot is public: anyone who finds its name can
message it. So exactly ONE Telegram account is obeyed — `TELEGRAM_OWNER_ID`,
the numeric user id, which Telegram itself stamps on every message and a
sender cannot forge — and only in a private chat. Everyone else is ignored
in silence (not even "go away", which would confirm someone is home). With
no owner set the bridge does not answer anybody; `python phone.py --setup`
finds your id.

**Forwarded messages are not your words.** A forward is someone else's text
that you passed along; acting on it would let anyone who can get a message
to you steer Auvren. He declines and asks what you want done with it.

**Privacy.** Unlike the rest of Auvren this is NOT offline: what you send
and what he replies pass through Telegram's servers (bot chats are not
end-to-end encrypted). It is off unless you set it up.

The token is part of every Bot API URL, and httpx logs request URLs, so a
filter scrubs it from the `httpx` logger (`_RedactToken`).
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import sys
from dataclasses import dataclass
from typing import Awaitable, Callable, Optional

import httpx

log = logging.getLogger("jarvis.phone")

API = "https://api.telegram.org"
POLL_SEC = 50                  # Telegram holds a getUpdates open this long
MAX_MESSAGE = 4000             # Telegram's limit is 4096 characters
MAX_VOICE_SEC = 120            # longer notes are declined, not transcribed
RETRY_SEC = (2, 5, 15, 30, 60)

NOT_YOUR_WORDS = ("That's a forwarded message, sir — I don't act on other "
                  "people's words. Tell me what you'd like done with it.")
TEXT_ONLY = "I can read text and voice notes, sir — nothing else yet."


def token() -> str:
    return (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()


def owner_id() -> Optional[int]:
    raw = (os.getenv("TELEGRAM_OWNER_ID") or "").strip()
    return int(raw) if raw.lstrip("-").isdigit() else None


def configured() -> bool:
    return bool(token()) and owner_id() is not None


def problem() -> Optional[str]:
    """Why the bridge would not run, as a sentence — or None."""
    if not token():
        return "TELEGRAM_BOT_TOKEN is not set (make a bot with @BotFather)"
    if owner_id() is None:
        return "TELEGRAM_OWNER_ID is not set — run: python phone.py --setup"
    return None


def notify_enabled() -> bool:
    return (os.getenv("TELEGRAM_NOTIFY") or "1").strip().lower() not in ("0", "false", "no", "off")


class _RedactToken(logging.Filter):
    def __init__(self, secret: str):
        super().__init__()
        self.secret = secret

    def filter(self, record: logging.LogRecord) -> bool:
        if self.secret:
            msg = record.getMessage()
            if self.secret in msg:
                record.msg, record.args = msg.replace(self.secret, "<token>"), ()
        return True


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    """Telegram-sized pieces, broken at a paragraph, line or space if possible."""
    text = text.strip()
    pieces = []
    while len(text) > limit:
        cut = max(text.rfind(sep, 0, limit) for sep in ("\n\n", "\n", " "))
        if cut < limit // 2:
            cut = limit
        pieces.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        pieces.append(text)
    return pieces


@dataclass
class Incoming:
    """What an update means, decided before anything acts on it."""
    kind: str                  # "text", "voice", "forwarded", "other", "ignore"
    chat_id: int = 0
    text: str = ""
    file_id: str = ""
    duration: int = 0


def classify(update: dict, owner: Optional[int]) -> Incoming:
    """The whole access rule, as a pure function.

    `ignore` for anything not a private message from the owner — including
    edits, channel posts, group messages and everyone else's DMs."""
    msg = update.get("message")
    if not isinstance(msg, dict) or owner is None:
        return Incoming("ignore")
    sender = (msg.get("from") or {}).get("id")
    chat = msg.get("chat") or {}
    if sender != owner or chat.get("type") != "private" or chat.get("id") != owner:
        return Incoming("ignore")
    if (msg.get("from") or {}).get("is_bot"):
        return Incoming("ignore")
    if any(k in msg for k in ("forward_origin", "forward_from", "forward_from_chat",
                              "forward_sender_name", "forward_date")):
        return Incoming("forwarded", chat_id=owner)
    if isinstance(msg.get("text"), str) and msg["text"].strip():
        return Incoming("text", chat_id=owner, text=msg["text"].strip())
    voice = msg.get("voice") or msg.get("audio")
    if isinstance(voice, dict) and voice.get("file_id"):
        return Incoming("voice", chat_id=owner, file_id=str(voice["file_id"]),
                        duration=int(voice.get("duration") or 0))
    return Incoming("other", chat_id=owner)


def decode_voice(data: bytes, rate: int = 16000) -> bytes:
    """A Telegram voice note (Ogg/Opus) to 16 kHz mono 16-bit PCM.

    PyAV, which faster-whisper already depends on, reads Opus. Its own
    `decode_audio` is not used: it passes PyAV a keyword that newer PyAV
    releases dropped (measured: av 15 + faster-whisper 1.1 raises
    TypeError), so the decode is done here with calls both versions have."""
    import av
    chunks = []
    with av.open(io.BytesIO(data), mode="r") as container:
        stream = next(s for s in container.streams if s.type == "audio")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=rate)
        for frame in container.decode(stream):
            for out in resampler.resample(frame):
                chunks.append(bytes(out.planes[0])[:out.samples * 2])
        for out in resampler.resample(None):
            chunks.append(bytes(out.planes[0])[:out.samples * 2])
    return b"".join(chunks)


def transcribe_ogg(transcriber, data: bytes, vocabulary=()) -> str:
    """A voice note through the laptop's Whisper (`stt.Transcriber`)."""
    return transcriber(decode_voice(data), vocabulary)


Handler = Callable[[str], Awaitable[str]]


class TelegramBridge:
    def __init__(self, bot_token: str, owner: int, on_message: Handler, *,
                 transcribe: Optional[Callable[[bytes], str]] = None,
                 client: Optional[httpx.AsyncClient] = None):
        self._token = bot_token
        self.owner = owner
        self._on_message = on_message
        self._transcribe = transcribe
        self._client = client or httpx.AsyncClient(timeout=POLL_SEC + 15)
        self._offset: Optional[int] = None
        self._stopping = False
        self.username: Optional[str] = None
        self.handled = 0
        self._filter = _RedactToken(bot_token)
        logging.getLogger("httpx").addFilter(self._filter)

    # ── the Bot API ──────────────────────────────────────────────────
    def _url(self, method: str) -> str:
        return f"{API}/bot{self._token}/{method}"

    async def _call(self, method: str, http_timeout: Optional[float] = None, **params):
        # `timeout` is a Bot API parameter (getUpdates' long-poll), so the
        # HTTP deadline has its own name.
        r = await self._client.post(self._url(method), json=params,
                                    timeout=http_timeout or 30)
        body = r.json()
        if not body.get("ok"):
            raise RuntimeError(f"Telegram {method}: {body.get('description', r.status_code)}")
        return body.get("result")

    async def send(self, text: str, chat_id: Optional[int] = None) -> bool:
        """Plain text only — no parse_mode, so nothing in a reply is markup."""
        ok = True
        for piece in split_message(text):
            try:
                await self._call("sendMessage", chat_id=chat_id or self.owner, text=piece,
                                 disable_web_page_preview=True)
            except Exception as e:
                log.warning(f"phone: sending failed: {e}")
                ok = False
        return ok

    async def notify(self, line: str) -> None:
        """Something he would have said aloud to an empty room. Never raises."""
        try:
            await self.send(line)
        except Exception as e:
            log.warning(f"phone: notification failed: {e}")

    async def _download(self, file_id: str) -> bytes:
        info = await self._call("getFile", file_id=file_id)
        path = (info or {}).get("file_path")
        if not path:
            raise RuntimeError("no file path")
        r = await self._client.get(f"{API}/file/bot{self._token}/{path}", timeout=60)
        r.raise_for_status()
        return r.content

    async def _typing(self) -> None:
        try:
            await self._call("sendChatAction", chat_id=self.owner, action="typing")
        except Exception:
            pass

    # ── one update ───────────────────────────────────────────────────
    async def handle(self, update: dict) -> None:
        inc = classify(update, self.owner)
        if inc.kind == "ignore":
            return
        if inc.kind == "forwarded":
            await self.send(NOT_YOUR_WORDS)
            return
        if inc.kind == "other":
            await self.send(TEXT_ONLY)
            return
        text = inc.text
        if inc.kind == "voice":
            if self._transcribe is None:
                await self.send("I can't listen to voice notes here, sir — on-device "
                                "speech recognition isn't installed. Text me instead.")
                return
            if inc.duration > MAX_VOICE_SEC:
                await self.send("That note is a bit long for me, sir — two minutes at most.")
                return
            await self._typing()
            try:
                data = await self._download(inc.file_id)
                text = (await asyncio.to_thread(self._transcribe, data)).strip()
            except Exception as e:
                log.warning(f"phone: voice note failed: {e}")
                await self.send("I couldn't make out that voice note, sir.")
                return
            if not text:
                await self.send("I couldn't make out that voice note, sir.")
                return
            await self.send(f"🎙 “{text}”")
        await self._typing()
        try:
            reply = await self._on_message(text)
        except Exception as e:
            log.error(f"phone: turn failed: {e}", exc_info=True)
            reply = "I lost my train of thought, sir. Say that again?"
        self.handled += 1
        if reply and reply.strip():
            await self.send(reply)

    # ── the loop ─────────────────────────────────────────────────────
    async def run(self) -> None:
        """Poll until stopped. Errors back off and retry; never raises."""
        failures = 0
        try:
            me = await self._call("getMe")
            self.username = (me or {}).get("username")
            log.info(f"phone: Telegram bridge up as @{self.username}")
        except Exception as e:
            log.warning(f"phone: getMe failed ({e}); will keep trying")
        while not self._stopping:
            try:
                params = {"timeout": POLL_SEC, "allowed_updates": ["message"]}
                if self._offset is not None:
                    params["offset"] = self._offset
                updates = await self._call("getUpdates", http_timeout=POLL_SEC + 15, **params)
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                delay = RETRY_SEC[min(failures, len(RETRY_SEC) - 1)]
                failures += 1
                log.warning(f"phone: polling failed ({e}); retrying in {delay}s")
                await asyncio.sleep(delay)
                continue
            if not updates:
                # A long poll that came back empty at once (a proxy cutting it
                # short) must not become a busy loop.
                await asyncio.sleep(0.5)
                continue
            for update in updates:
                uid = update.get("update_id") if isinstance(update, dict) else None
                if isinstance(uid, int):
                    # Acknowledged BEFORE it is handled: a message that crashes
                    # the handler must not be redelivered forever.
                    self._offset = uid + 1
                try:
                    await self.handle(update)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.warning("phone: update failed", exc_info=True)

    async def close(self) -> None:
        self._stopping = True
        logging.getLogger("httpx").removeFilter(self._filter)
        try:
            await self._client.aclose()
        except Exception:
            pass


# ── setup ─────────────────────────────────────────────────────────────

async def _setup() -> int:
    tok = token()
    if not tok:
        print("1. In Telegram, message @BotFather, send /newbot, and follow it.\n"
              "2. Put the token it gives you in .env:  TELEGRAM_BOT_TOKEN=...\n"
              "3. Run this again.")
        return 1
    async with httpx.AsyncClient(timeout=70) as client:
        bridge = TelegramBridge(tok, 0, on_message=None, client=client)   # type: ignore[arg-type]
        try:
            me = await bridge._call("getMe")
        except Exception as e:
            print(f"That token didn't work: {e}")
            return 1
        print(f"Bot: @{me.get('username')}. Now send it any message from YOUR "
              f"Telegram account (waiting up to 2 minutes)...")
        offset = None
        for _ in range(3):
            params = {"timeout": 40, "allowed_updates": ["message"]}
            if offset is not None:
                params["offset"] = offset
            for u in await bridge._call("getUpdates", http_timeout=55, **params) or []:
                offset = u["update_id"] + 1
                msg = u.get("message") or {}
                who = msg.get("from") or {}
                if (msg.get("chat") or {}).get("type") == "private" and who.get("id"):
                    await bridge._call("getUpdates", offset=offset, timeout=0)
                    print(f"\nHeard from {who.get('first_name', '')} "
                          f"(@{who.get('username', '-')}), id {who['id']}.\n"
                          f"If that is you, add this to .env and restart Auvren:\n\n"
                          f"    TELEGRAM_OWNER_ID={who['id']}\n")
                    return 0
        print("Nothing arrived. Send the bot a message and run this again.")
        return 1


if __name__ == "__main__":
    if "--setup" in sys.argv:
        try:
            from dotenv import load_dotenv
            load_dotenv()
        except ImportError:
            pass
        sys.exit(asyncio.run(_setup()))
    print("usage: python phone.py --setup")
