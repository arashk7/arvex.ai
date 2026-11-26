"""Inference adapters cannot execute local actions or select memory audiences."""

import json
import time

from .network import json_request, request
from .oauth import RESOURCE, access_token
from .security import ArasError


class OpenAIProvider:
    def __init__(self, platform, connection, model):
        self.platform, self.connection, self.model = platform, connection, model

    def models(self):
        token = access_token(self.platform, self.connection)
        data = json_request(RESOURCE + "/models", headers={"Authorization": "Bearer " + token})
        return [{"id": m.get("slug", m.get("id")), "name": m.get("display_name", m.get("id"))}
                for m in data.get("models", data.get("data", []))
                if m.get("visibility", "list") == "list"]

    def generate(self, instructions, messages, on_delta=None):
        if not self.model:
            raise ArasError("Choose a model first: ai models, then agent configure aras --model MODEL")
        token = access_token(self.platform, self.connection)
        payload = {"model": self.model, "instructions": instructions,
                   "input": [{"role": m["role"], "content": m["text"]} for m in messages],
                   "store": False, "stream": True}
        # No tools are sent. The model cannot invoke a shell, access files, or call plugins.
        with request(RESOURCE + "/responses", payload, {"Authorization": "Bearer " + token}, timeout=90) as response:
            return consume_stream(response, on_delta)


def consume_stream(response, on_delta=None, max_chars=100000, max_seconds=180):
    pieces, data, count = [], [], 0
    deadline = time.monotonic() + max_seconds
    for line in response:
        if time.monotonic() > deadline:
            raise ArasError("Model response exceeded the time limit.")
        if len(line) > 1_000_000:
            raise ArasError("Model stream event exceeded the size limit.")
        try:
            line = line.decode("utf-8").rstrip("\r\n")
        except UnicodeDecodeError:
            raise ArasError("Model stream contained invalid text.") from None
        if line.startswith("data:"):
            data.append(line[5:].lstrip())
            if sum(map(len, data)) > 1_000_000:
                raise ArasError("Model stream event exceeded the size limit.")
        elif not line and data:
            raw, data = "\n".join(data), []
            if raw == "[DONE]":
                continue
            try:
                event = json.loads(raw)
            except ValueError:
                raise ArasError("Model returned an invalid stream event.") from None
            event_type = event.get("type")
            if event_type == "response.output_text.delta":
                delta = event.get("delta", "")
                count += len(delta)
                if count > max_chars:
                    raise ArasError("Model response exceeded the output limit.")
                pieces.append(delta)
                if on_delta:
                    on_delta(delta)
            elif event_type == "response.completed":
                if not pieces:
                    raise ArasError("Model completed without a text answer.")
                return "".join(pieces)
            elif event_type in {"error", "response.failed", "response.incomplete"}:
                raise ArasError("Model did not complete the response. Check connection and usage limits.")
    raise ArasError("Model stream ended before completion. Partial text was not saved as an answer.")


class DemoProvider:
    """Explicit offline demonstration, never presented as a real AI connection."""
    def generate(self, instructions, messages, on_delta=None):
        text = "[OFFLINE DEMO — no AI request] Received: " + messages[-1]["text"]
        if on_delta:
            on_delta(text)
        return text
