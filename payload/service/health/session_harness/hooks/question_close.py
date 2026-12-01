#!/usr/bin/env python3
"""Carry a reminder to review the previous exchange, independent of its wording.

The agent decides whether a question remains unanswered. The hook only reads
transcript structure; it cannot route actions from owner words.
"""
import json
import os
import re

BUDGET_BYTES = 600
EXCERPT_CHARS = 160
MIN_REPLY_CHARS = 12

# ---------------------------------------------------------------------------
# transcript
# ---------------------------------------------------------------------------
def _text_of(content):
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text" and b.get("text"):
                parts.append(b["text"].strip())
        return "\n".join(p for p in parts if p).strip()
    return ""


def _is_tool_result(content):
    return isinstance(content, list) and any(
        isinstance(b, dict) and b.get("type") == "tool_result"
        for b in content)


def turns(transcript_path):
    """[(role, text)] in order: owner messages and assistant TEXT, with tool
    traffic dropped and consecutive assistant texts merged."""
    out = []
    with open(transcript_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                o = json.loads(line)
            except ValueError:
                continue
            kind = o.get("type")
            msg = o.get("message") or {}
            content = msg.get("content")
            if kind == "user":
                if o.get("isMeta") or _is_tool_result(content):
                    continue
                t = _text_of(content)
                if t:
                    out.append(["user", t])
            elif kind == "assistant":
                t = _text_of(content)
                if out and out[-1][0] == "assistant":
                    if t:
                        out[-1][1] = (out[-1][1] + "\n" + t).strip()
                else:
                    out.append(["assistant", t])
    return [tuple(x) for x in out]


def previous_exchange(transcript_path, current_prompt=None):
    """(owner_question_text, assistant_reply_text) for the exchange BEFORE the
    current prompt, or None."""
    seq = turns(transcript_path)
    if seq and seq[-1][0] == "user" and (
            current_prompt is None or seq[-1][1] == (current_prompt or "").strip()):
        seq = seq[:-1]           # the prompt of THIS turn, if already logged
    for i in range(len(seq) - 1, -1, -1):
        if seq[i][0] == "user":
            reply = " ".join(t for r, t in seq[i + 1:] if r == "assistant")
            if i + 1 >= len(seq):
                return None      # never replied to: not an exchange yet
            return seq[i][1], reply
    return None


def compute(hook_input):
    """hook stdin dict -> context string or None. Never raises."""
    try:
        path = (hook_input or {}).get("transcript_path")
        if not path or not os.path.isfile(path):
            return None
        ex = previous_exchange(path, (hook_input or {}).get("prompt"))
        if not ex:
            return None
        return ("[QUESTION-CLOSE] Review the previous owner message and your reply "
                "in the transcript. If it contains an unanswered question, answer it "
                "alongside advancing the session. Interpret it in context; no word "
                "matcher has classified the message or its answer.")
    except Exception:            # noqa: BLE001 -- fail-open
        return None
