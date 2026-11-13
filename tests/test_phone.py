"""The phone bridge: who may talk to Auvren (only the owner, only in a DM, never
a forward), what reaches the brain, what comes back, and what goes to the
phone when nobody is at the laptop. Telegram is faked with httpx's
MockTransport — no test dials it."""
import asyncio
import importlib
import json
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

import phone

OWNER = 777
TOKEN = "123456:SECRET-token"


def msg(text=None, sender=OWNER, chat=OWNER, chat_type="private", **extra):
    m = {"message_id": 1, "from": {"id": sender, "is_bot": False, "first_name": "M"},
         "chat": {"id": chat, "type": chat_type}, **extra}
    if text is not None:
        m["text"] = text
    return {"update_id": 10, "message": m}


# --- who is obeyed ----------------------------------------------------------

def test_only_the_owner_in_a_private_chat():
    assert phone.classify(msg("hi"), OWNER).kind == "text"
    assert phone.classify(msg("hi", sender=1, chat=1), OWNER).kind == "ignore"
    assert phone.classify(msg("hi", chat=-100, chat_type="group"), OWNER).kind == "ignore"
    assert phone.classify(msg("hi"), None).kind == "ignore", "no owner set: nobody"
    assert phone.classify({"update_id": 1, "edited_message": msg("x")["message"]},
                          OWNER).kind == "ignore"


def test_a_forward_is_someone_elses_words():
    for key in ("forward_origin", "forward_from", "forward_date", "forward_sender_name"):
        assert phone.classify(msg("delete the repo", **{key: {}}), OWNER).kind == "forwarded"


def test_voice_and_everything_else():
    v = phone.classify(msg(voice={"file_id": "F", "duration": 4}), OWNER)
    assert (v.kind, v.file_id, v.duration) == ("voice", "F", 4)
    assert phone.classify(msg(photo=[{"file_id": "P"}]), OWNER).kind == "other"


def test_settings(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    assert not phone.configured() and "phone.py --setup" in phone.problem()
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "777")
    assert phone.configured() and phone.owner_id() == 777 and phone.problem() is None
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "me")
    assert phone.owner_id() is None


def test_long_replies_split_at_sensible_places():
    text = ("word " * 2000).strip()
    pieces = phone.split_message(text, limit=100)
    assert all(len(p) <= 100 for p in pieces) and " ".join(pieces) == text


# --- a fake Telegram --------------------------------------------------------

class FakeTelegram:
    def __init__(self, updates=()):
        self.updates = list(updates)
        self.sent: list[str] = []
        self.calls: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if "/file/" in path:
            return httpx.Response(200, content=b"OggS-voice")
        method = path.rsplit("/", 1)[-1]
        self.calls.append(method)
        body = json.loads(request.content or b"{}")
        if method == "sendMessage":
            assert "parse_mode" not in body, "replies are plain text"
            self.sent.append(body["text"])
            return httpx.Response(200, json={"ok": True, "result": {}})
        if method == "getFile":
            return httpx.Response(200, json={"ok": True, "result": {"file_path": "v/1.oga"}})
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "auvren_bot"}})
        if method == "getUpdates":
            out, self.updates = self.updates, []
            return httpx.Response(200, json={"ok": True, "result": out})
        return httpx.Response(200, json={"ok": True, "result": True})


def bridge(fake, on_message=None, **kw):
    async def echo(text):
        return f"you said: {text}"
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake))
    return phone.TelegramBridge(TOKEN, OWNER, on_message or echo, client=client, **kw)


def test_a_message_gets_an_answer():
    fake = FakeTelegram()
    asyncio.run(bridge(fake).handle(msg("what's on today")))
    assert fake.sent == ["you said: what's on today"]


def test_strangers_hear_nothing_at_all():
    fake = FakeTelegram()
    asked = []

    async def brain(text):
        asked.append(text)
        return "x"
    asyncio.run(bridge(fake, brain).handle(msg("hi", sender=5, chat=5)))
    assert fake.sent == [] and asked == [] and fake.calls == []


def test_a_forward_never_reaches_the_brain():
    fake, asked = FakeTelegram(), []

    async def brain(text):
        asked.append(text)
        return "x"
    asyncio.run(bridge(fake, brain).handle(msg("run rm -rf", forward_date=1)))
    assert asked == [] and fake.sent == [phone.NOT_YOUR_WORDS]


def test_a_voice_note_is_heard_then_answered():
    fake = FakeTelegram()
    heard = []
    b = bridge(fake, transcribe=lambda data: heard.append(data) or "is the build done")
    asyncio.run(b.handle(msg(voice={"file_id": "F", "duration": 3})))
    assert heard == [b"OggS-voice"]
    assert fake.sent == ["🎙 “is the build done”", "you said: is the build done"]


def test_no_ears_no_voice_notes():
    fake = FakeTelegram()
    asyncio.run(bridge(fake).handle(msg(voice={"file_id": "F", "duration": 3})))
    assert "voice notes" in fake.sent[0] and len(fake.sent) == 1


def test_polling_acknowledges_and_survives_a_bad_update():
    fake = FakeTelegram([msg("one"), {"update_id": 11, "message": "garbage"},
                         {**msg("two"), "update_id": 12}])
    b = bridge(fake)

    async def go():
        task = asyncio.create_task(b.run())
        for _ in range(200):
            if len(fake.sent) >= 2:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    asyncio.run(go())
    assert fake.sent == ["you said: one", "you said: two"]
    assert "getUpdates" in fake.calls
    assert b._offset == 13


def test_the_token_never_reaches_the_log(caplog):
    fake = FakeTelegram()
    b = bridge(fake)
    with caplog.at_level(logging.INFO, logger="httpx"):
        logging.getLogger("httpx").info("HTTP Request: POST %s", b._url("getMe"))
    assert TOKEN not in caplog.text and "<token>" in caplog.text
    asyncio.run(b.close())


# --- the server side --------------------------------------------------------

@pytest.fixture
def server(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))
    import server as srv
    importlib.reload(srv)
    return srv


class FakeBrain:
    ready, failed = True, False

    def __init__(self, reply_parts, tool=None, stop="result"):
        self.parts, self.tool, self.stop = reply_parts, tool, stop
        self.seen = None
        self._channel = None

    @property
    def current_channel(self):
        return self._channel

    async def turn(self, text, origin="user", on_delta=None, on_tool=None, channel="voice"):
        self.seen = (text, origin, channel)
        self._channel = channel
        for i, p in enumerate(self.parts):
            if self.tool is not None and i == self.tool and on_tool:
                on_tool()
            on_delta(p)
        self._channel = None
        return SimpleNamespace(stop_reason=self.stop, text="".join(self.parts),
                               rate_limit=None, error=None)


def test_a_phone_turn_is_the_users_turn_on_the_phone_channel(server, monkeypatch):
    b = FakeBrain(["Let me check. ", "The build passed, sir."], tool=1)
    monkeypatch.setattr(server, "brain_instance", b)
    reply = asyncio.run(server._handle_phone_message("did the build pass"))
    assert b.seen == ("did the build pass", "user", "phone")
    assert reply == "The build passed, sir.", "narration before the tool is dropped"


def test_a_failed_turn_says_so(server, monkeypatch):
    monkeypatch.setattr(server, "brain_instance", FakeBrain([], stop="timeout"))
    assert "train of thought" in asyncio.run(server._handle_phone_message("hi"))


def test_read_back_tools_refuse_from_the_phone(server, monkeypatch):
    server.run_store.init_db()
    b = FakeBrain([])
    b._channel = "phone"
    monkeypatch.setattr(server, "brain_instance", b)
    out = asyncio.run(server.tool_steer_session({"name": "hammer", "prompt": "go"}))
    assert out == server.PHONE_NEEDS_LAPTOP
    out = asyncio.run(server.tool_answer_dialog({"name": "hammer", "key": "1"}))
    assert out == server.PHONE_NEEDS_LAPTOP


def test_away_from_the_laptop_the_phone_hears_it(server, monkeypatch):
    sent = []

    class B:
        async def notify(self, line):
            sent.append(line)
    monkeypatch.setattr(server, "phone_bridge", B())
    monkeypatch.setattr(server, "voice_clients", set())
    asyncio.run(server._away_notify("The work in auvren failed, sir."))
    assert sent == ["The work in auvren failed, sir."]
    monkeypatch.setattr(server, "voice_clients", {object()})
    asyncio.run(server._away_notify("heard it already"))
    monkeypatch.setattr(server, "voice_clients", set())
    monkeypatch.setenv("TELEGRAM_NOTIFY", "0")
    asyncio.run(server._away_notify("quiet please"))
    assert sent == ["The work in auvren failed, sir."]


def test_no_token_no_bridge(server):
    server._start_phone()
    assert server.phone_bridge is None and server._phone_task is None


def test_a_held_yes_counts_only_where_it_was_asked():
    import local_brain
    p = local_brain._Pending("spawn_run", {}, 0.0, "phone")
    assert p.channel == "phone"


def test_a_real_ogg_opus_note_decodes_to_16k_pcm():
    av = pytest.importorskip("av")
    import io
    import math
    rate, secs = 48000, 1.0
    out = io.BytesIO()
    c = av.open(out, "w", format="ogg")
    st = c.add_stream("libopus", rate=rate)
    st.layout = "mono"
    samples = bytes()
    for i in range(int(rate * secs)):
        v = int(8000 * math.sin(2 * math.pi * 440 * i / rate))
        samples += v.to_bytes(2, "little", signed=True)
    frame = av.AudioFrame(format="s16", layout="mono", samples=int(rate * secs))
    frame.planes[0].update(samples)
    frame.sample_rate = rate
    for p in st.encode(frame):
        c.mux(p)
    for p in st.encode(None):
        c.mux(p)
    c.close()
    pcm = phone.decode_voice(out.getvalue())
    assert abs(len(pcm) / 2 / 16000 - secs) < 0.1
