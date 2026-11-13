"""The local brain must keep Ollama's prompt cache warm.

On the owner's laptop (i5-1135G7, 8 GB, qwen3:1.7b on the CPU) the model
reads a prompt at roughly 100 tokens a second. A turn that reuses the cache
reads only what is new (tens of tokens: ~1-3 s); a turn that misses re-reads
the persona, ~2,300 tokens of tools and the whole conversation (~25 s). The
log showed both, alternating. Cause: a "The time is now HH:MM" system
message. Ollama gathers every system message into the one system block at
the top of the prompt (tests/ollama_prompt.py ports `collate` and qwen3's
template), so the clock sat before the tools and changed the prompt's start
every minute.

These tests render each request exactly as Ollama would and measure what the
model would have to re-read, with the clock moving between turns.
"""
import asyncio
import json
import sys
from datetime import datetime as real_datetime
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))
sys.path.insert(0, str(Path(__file__).parent))

import local_brain as lb  # noqa: E402
import ollama_prompt  # noqa: E402

CHARS_PER_TOKEN = 4.0


class Clock:
    minute = 0


@pytest.fixture
def clock(monkeypatch):
    c = Clock()

    class FakeDT(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return real_datetime(2026, 11, 13, 14, 0) + (
                real_datetime(2026, 11, 13, 0, c.minute) - real_datetime(2026, 11, 13, 0, 0))
    monkeypatch.setattr(lb, "datetime", FakeDT)
    return c


class Model:
    """A fake Ollama that renders every request and remembers what its KV
    cache would hold: the last prompt plus the reply it generated."""

    def __init__(self, reply="Very good, sir.", prompt_sec=0.05):
        self.reply = reply
        self.prompt_sec = prompt_sec
        self.held = ""
        self.requests: list[dict] = []     # {kind, body, prompt, fresh}

    def handler(self, request):
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:1.7b"}]})
        body = json.loads(request.content)
        prompt = ollama_prompt.render(body)
        _shared, fresh = ollama_prompt.reuse(self.held, prompt)
        tokens = int(len(prompt) / CHARS_PER_TOKEN)
        final = {"done": True, "prompt_eval_count": tokens, "eval_count": 5,
                 "total_duration": int(2e9), "load_duration": int(1e7),
                 "prompt_eval_duration": int(self.prompt_sec * 1e9),
                 "eval_duration": int(3e8)}
        if not body.get("stream"):
            self.held = prompt
            self.requests.append({"kind": "warm", "body": body, "prompt": prompt, "fresh": fresh})
            return httpx.Response(200, json=final)
        self.held = prompt + self.reply
        self.requests.append({"kind": "turn", "body": body, "prompt": prompt, "fresh": fresh})
        lines = [json.dumps({"message": {"content": self.reply}}), json.dumps(final)]
        return httpx.Response(200, content=("\n".join(lines) + "\n").encode())

    def turns(self):
        return [r for r in self.requests if r["kind"] == "turn"]


def brain_for(model, tmp_path, monkeypatch, **cfg):
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))

    async def run_tool(name, args):
        return {"ok": True, "text": "nothing to report"}
    client = httpx.AsyncClient(transport=httpx.MockTransport(model.handler))
    config = lb.LocalBrainConfig(home=tmp_path, model="qwen3:1.7b", probe_interval=0.01,
                                 keepwarm_idle_sec=0, **cfg)
    return lb.LocalBrain(config, run_tool=run_tool, client=client)


async def converse(brain, clock, n, start=0):
    for i in range(start, start + n):
        clock.minute = i + 1                       # a new minute every turn
        await brain.turn(f"tell me something useful, number {i}")


def test_a_new_minute_no_longer_costs_a_full_re_read(clock, tmp_path, monkeypatch):
    model = Model()
    brain = brain_for(model, tmp_path, monkeypatch, num_ctx=8192)

    async def go():
        assert await brain.start()
        await converse(brain, clock, 8)
        await brain.stop()
    asyncio.run(go())
    turns = model.turns()
    first_prompt_tokens = len(turns[0]["prompt"]) / CHARS_PER_TOKEN
    assert first_prompt_tokens > 1500, "the tools alone are this big; the test needs them"
    for r in turns:
        fresh_tokens = r["fresh"] / CHARS_PER_TOKEN
        assert fresh_tokens < 150, (
            f"re-read {fresh_tokens:.0f} tokens for a one-line question: the cache missed")


def test_every_request_starts_with_the_previous_one(clock, tmp_path, monkeypatch):
    model = Model()
    brain = brain_for(model, tmp_path, monkeypatch, num_ctx=8192)

    async def go():
        assert await brain.start()
        await converse(brain, clock, 5)
        await brain.stop()
    asyncio.run(go())
    bodies = [r["body"]["messages"] for r in model.turns()]
    for before, after in zip(bodies, bodies[1:]):
        assert after[:len(before)] == before
    for msgs in bodies:
        assert [m["role"] for m in msgs].count("system") == 1, (
            "a second system message is hoisted to the top by Ollama and moves the prompt's start")


def test_the_warm_up_caches_what_the_first_turn_starts_with(clock, tmp_path, monkeypatch):
    model = Model()
    brain = brain_for(model, tmp_path, monkeypatch, num_ctx=8192)

    async def go():
        assert await brain.start()
        clock.minute = 7
        await brain.turn("hello")
        await brain.stop()
    asyncio.run(go())
    warm, first = model.requests[0], model.turns()[0]
    assert warm["kind"] == "warm"
    # The warm-up's prompt ends in the template's "assistant, go" marker; the
    # first turn has the user's message there instead. All of the persona
    # and tools before it are shared.
    generation_prompt = "<|im_start|>assistant\n<think>\n\n</think>\n\n"
    shared = ollama_prompt.common_prefix(warm["prompt"], first["prompt"])
    assert shared >= len(warm["prompt"]) - len(generation_prompt), "the warm-up was wasted"
    assert first["fresh"] / CHARS_PER_TOKEN < 50


def test_a_small_context_window_is_trimmed_in_halves_not_every_turn(clock, tmp_path,
                                                                     monkeypatch):
    """At num_ctx 4096 the conversation outgrows the window quickly. Past it,
    Ollama would cut old messages itself on every request (a full re-read
    each time); a message-at-a-time trim would do the same. Halving keeps the
    re-reads rare."""
    model = Model(reply="That is a rather longer answer, sir, " * 3)
    brain = brain_for(model, tmp_path, monkeypatch, num_ctx=4096)

    async def go():
        assert await brain.start()
        await converse(brain, clock, 30)
        await brain.stop()
    asyncio.run(go())
    turns = model.turns()
    for r in turns:
        assert len(r["prompt"]) / CHARS_PER_TOKEN < 4096, "Ollama would have truncated"
    misses = [i for i, r in enumerate(turns) if r["fresh"] / CHARS_PER_TOKEN > 150]
    assert brain.trims >= 1, "30 turns at 4096 must have trimmed"
    assert len(misses) <= brain.trims, "only a trim may cost a re-read of the conversation"
    assert len(misses) <= len(turns) // 4
    for a, b in zip(misses, misses[1:]):
        assert b - a > 1, "trims must not come on consecutive turns"
    hist = brain._history
    assert hist and hist[0]["role"] == "user"


def test_the_latest_turn_survives_a_trim(clock, tmp_path, monkeypatch):
    model = Model(reply="y" * 900)
    brain = brain_for(model, tmp_path, monkeypatch, num_ctx=4096, history_chars=600)

    async def go():
        assert await brain.start()
        await converse(brain, clock, 3)
        await brain.stop()
    asyncio.run(go())
    assert any("number 2" in m.get("content", "") for m in brain._history)


def test_the_turn_reports_where_its_time_went(clock, tmp_path, monkeypatch, caplog):
    model = Model(prompt_sec=0.4)
    brain = brain_for(model, tmp_path, monkeypatch, num_ctx=8192)

    async def go():
        assert await brain.start()
        return await brain.turn("hello")
    with caplog.at_level("INFO", logger="jarvis.local_brain"):
        result = asyncio.run(go())
    assert result.prompt_read_sec == pytest.approx(0.4)
    assert result.queue_sec is not None and result.queue_sec < 1
    line = next(r.getMessage() for r in caplog.records if r.getMessage().startswith("ollama #"))
    assert "read in 0.40s" in line and "queued=" in line and "load=0.01s" in line
    assert "persona + tools =" in "\n".join(r.getMessage() for r in caplog.records)


def test_ollama_timing_separates_waiting_from_working():
    t = lb._ollama_timing({"total_duration": int(30.15e9), "load_duration": int(0.01e9),
                           "prompt_eval_duration": int(0.06e9), "eval_duration": int(0.13e9)})
    assert t["queued_sec"] == pytest.approx(29.95, abs=0.01), (
        "the owner's 30 s outlier: the request waited inside Ollama, it did not compute")
    assert lb._ollama_timing({})["total_sec"] is None


def test_idle_re_warm_when_the_persona_changes(clock, tmp_path, monkeypatch):
    """A new memory changes the persona, which would make the NEXT question
    re-read everything. The keep-warm pays that in idle time instead."""
    model = Model()
    monkeypatch.setenv("JARVIS_DATA_DIR", str(tmp_path / "data"))

    async def run_tool(name, args):
        return {"ok": True, "text": ""}
    client = httpx.AsyncClient(transport=httpx.MockTransport(model.handler))
    config = lb.LocalBrainConfig(home=tmp_path, model="qwen3:1.7b", num_ctx=8192,
                                 keepwarm_idle_sec=3600, keepwarm_check_sec=0.01)
    brain = lb.LocalBrain(config, run_tool=run_tool, client=client)
    persona = {"extra": ""}
    original = brain._system_prompt
    monkeypatch.setattr(brain, "_system_prompt", lambda: original() + persona["extra"])

    async def go():
        assert await brain.start()
        await asyncio.sleep(0.05)
        warms_before = sum(r["kind"] == "warm" for r in model.requests)
        persona["extra"] = "\nA new memory."
        for _ in range(100):
            await asyncio.sleep(0.01)
            if sum(r["kind"] == "warm" for r in model.requests) > warms_before:
                break
        clock.minute = 3
        await brain.turn("hello")
        await brain.stop()
        return warms_before
    warms_before = asyncio.run(go())
    assert sum(r["kind"] == "warm" for r in model.requests) == warms_before + 1, \
        "unchanged persona: no re-warm; changed: exactly one"
    assert model.turns()[0]["fresh"] / CHARS_PER_TOKEN < 50, "the question found it warm"
