"""What Ollama actually feeds qwen3 for a /api/chat body — test-only.

A Python port of the two pieces of Ollama that decide the prompt text:

- `collate()` from ollama/template/template.go (v0.40): every message with
  role "system" is collected and joined into `.System`; consecutive messages
  of one role (bar tools) are merged.
- qwen3's chat template (registry.ollama.ai library/qwen3:1.7b, layer
  application/vnd.ollama.image.template): `.System` and the tool list are
  printed FIRST, in one system block; the message loop has no branch for
  role "system", so a system message's position in the list is ignored.

Ollama reuses its KV cache for the longest common prefix of the token
sequence it already holds, so the question "what does a turn cost" is "how
long is the common prefix of this prompt and the last one (plus what the
model generated after it)". `reuse()` answers it in characters.
"""
from __future__ import annotations

import json


def collate(msgs: list[dict]) -> tuple[str, list[dict]]:
    system: list[str] = []
    collated: list[dict] = []
    for m in msgs:
        if m.get("role") == "system":
            system.append(str(m.get("content", "")))
        if collated and collated[-1]["role"] == m.get("role") and m.get("role") != "tool":
            collated[-1] = dict(collated[-1],
                                content=collated[-1].get("content", "") + "\n\n" + m.get("content", ""))
        else:
            collated.append(dict(m))
    return "\n\n".join(system), collated


def _tool_json(tool: dict) -> str:
    return json.dumps(tool.get("function", tool), separators=(",", ":"))


def render(body: dict) -> str:
    """The prompt text for one /api/chat body, as qwen3's template prints it."""
    system, msgs = collate(body.get("messages") or [])
    tools = body.get("tools") or []
    think_set = "think" in body
    think = bool(body.get("think"))
    last_user = max((i for i, m in enumerate(msgs) if m["role"] == "user"), default=-1)
    out = []
    if system or tools:
        out.append("<|im_start|>system\n")
        if system:
            out.append("\n" + system)
        if tools:
            out.append("\n\n# Tools\n\nYou may call one or more functions to assist with the "
                       "user query.\n\nYou are provided with function signatures within "
                       "<tools></tools> XML tags:\n<tools>")
            for t in tools:
                out.append('\n{"type": "function", "function": ' + _tool_json(t) + "}")
            out.append("\n</tools>\n\nFor each function call, return a json object with "
                       "function name and arguments within <tool_call></tool_call> XML tags:\n"
                       '<tool_call>\n{"name": <function-name>, "arguments": <args-json-object>}\n'
                       "</tool_call>")
        out.append("<|im_end|>\n")
    for i, m in enumerate(msgs):
        last = i == len(msgs) - 1
        role = m["role"]
        if role == "user":
            out.append("<|im_start|>user\n" + str(m.get("content", "")))
            if think_set and i == last_user:
                out.append(" /think" if think else " /no_think")
            out.append("<|im_end|>\n")
        elif role == "assistant":
            out.append("<|im_start|>assistant\n")
            if m.get("content"):
                out.append(str(m["content"]))
            elif m.get("tool_calls"):
                out.append("<tool_call>\n")
                for c in m["tool_calls"]:
                    fn = c.get("function", {})
                    out.append('{"name": "' + str(fn.get("name")) + '", "arguments": '
                               + json.dumps(fn.get("arguments", {})) + "}\n")
                out.append("</tool_call>")
            if not last:
                out.append("<|im_end|>\n")
        elif role == "tool":
            out.append("<|im_start|>user\n<tool_response>\n" + str(m.get("content", ""))
                       + "\n</tool_response><|im_end|>\n")
        # role "system": the template has no branch for it — printed only via .System
        if role != "assistant" and last:
            out.append("<|im_start|>assistant\n")
            if think_set and not think:
                out.append("<think>\n\n</think>\n\n")
    return "".join(out)


def common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def reuse(cached: str, prompt: str) -> tuple[int, int]:
    """(characters Ollama can reuse, characters it must read afresh)."""
    shared = common_prefix(cached, prompt)
    return shared, len(prompt) - shared
