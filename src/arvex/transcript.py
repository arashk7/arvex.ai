"""Shared terminal formatting and the workbench's session transcript."""

from collections import deque
import json
import os
import shlex
from threading import Lock

from .runtime import _redact


def run_event_line(event):
    kind = event["type"]
    if kind == "run_started":
        return f"Model {event['model']} · {event['max_steps']} steps"
    if kind == "model_step":
        return f"Step {event['step']} / {event['limit']}"
    if kind == "context_compacted":
        if "archived_turns" in event:
            count = event["archived_turns"]
            return f"Compacted {count} conversation {'turn' if count == 1 else 'turns'}"
        return f"Context compacted: {event['before_characters']:,} → {event['selected_characters']:,} characters"
    if kind == "tool_call":
        return f"Tool {event['tool']} {json.dumps(event['arguments'], ensure_ascii=False)}"
    if kind == "subagent_started":
        return f"Started subagent {event['subagent']}"
    if kind == "subagent_finished":
        return f"Subagent {event['subagent']} [{event['status']}]"
    if kind == "tool_review":
        return f"Review {event['tool']} [{event['status']}]"
    if kind == "tool_output":
        value = "".join(char for char in event["text"] if char.isprintable() or char in "\n\t")
        return f"Tool {event['tool']} {event['stream']}\n{value.rstrip()}"
    if kind == "tool_result":
        value = event.get("result") if event["status"] == "ok" else event.get("error")
        return f"Tool {event['tool']} {event['status']}: {json.dumps(value, ensure_ascii=False)}"
    if kind == "desktop":
        return ("Answer the desktop's permission dialog to allow control." if event["state"] == "consent"
                else f"Desktop control ended: {event.get('reason', 'done')}")
    if kind == "sandbox_changes":
        count = event["changes"]
        return (f"Sandbox kept {count} changed {'file' if count == 1 else 'files'}. "
                f"Review: arvex sandbox diff {event['session']} · Apply: arvex sandbox apply {event['session']}")
    if kind == "run_stopped":
        return f"Stopped [{event['status']}] {event['reason']} ({event['run_id']})"
    return None


class TerminalLog:
    """Bounded, ordered terminal lines shared by all pages in a workbench."""

    def __init__(self, *, capacity=256, secrets=()):
        self.lines = deque(maxlen=capacity)
        self.sequence = 0
        self.lock = Lock()
        self.secrets = tuple(secret for secret in (*secrets, os.environ.get("OPENAI_API_KEY", "").strip()) if secret)

    def write(self, text, *, kind="output"):
        for secret in self.secrets:
            text = text.replace(secret, "[redacted]")
        text = _redact(text, "")
        if len(text) > 24_000:
            text = text[:24_000] + "\n[Output truncated]"
        with self.lock:
            self.sequence += 1
            self.lines.append({"id": self.sequence, "kind": kind, "text": text})

    def command(self, *args, internal=False):
        self.write(shlex.join(str(arg) for arg in args), kind="operation" if internal else "command")

    def snapshot(self, after=0):
        with self.lock:
            return {"lines": [line for line in self.lines if line["id"] > after],
                    "dropped": bool(self.lines and after < self.lines[0]["id"] - 1)}
