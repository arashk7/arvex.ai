"""Model adapters for the bounded turn loop."""

import json
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .settings import ArvexError
from .execution import usage_counts
from .tools.file_manager import FILE_OPERATIONS


STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["continue", "final"]},
        "text": {"type": "string"},
    },
    "required": ["status", "text"],
    "additionalProperties": False,
}
FILE_STEP_SCHEMA = {
    **STEP_SCHEMA,
    "properties": {
        **STEP_SCHEMA["properties"],
        "status": {"type": "string", "enum": ["continue", "final", *FILE_OPERATIONS]},
        "path": {"type": "string"},
        "content": {"type": "string"},
    },
    "required": ["status", "text", "path", "content"],
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAIProvider:
    def __init__(self, model, token, *, chatgpt=False):
        self.model = model
        self.provider = "chatgpt" if chatgpt else "openai"
        self._token = token
        self._chatgpt = chatgpt

    def step(self, instructions, messages, draft, *, schema=STEP_SCHEMA):
        self.last_usage = {}
        if draft is not None:
            instructions += "\nReview the last assistant message as a draft for the latest user request."
            messages = [*messages, {"role": "assistant", "content": draft}]
        payload = {
            "model": self.model,
            "instructions": instructions,
            "input": messages,
            "store": False,
            "text": {"format": {"type": "json_schema", "name": "arvex_step",
                                "strict": True, "schema": schema}},
        }
        if self._chatgpt:
            payload["stream"] = True
        else:
            payload["max_output_tokens"] = 1000
        try:
            request = Request("https://api.openai.com/v1/responses", data=json.dumps(payload).encode(),
                              headers={"Content-Type": "application/json",
                                       "Authorization": "Bearer " + self._token}, method="POST")
            with build_opener(NoRedirect).open(request, timeout=45) as response:
                data = _completed_stream(response) if self._chatgpt else _json_response(response)
        except HTTPError as error:
            error.close()
            if self._chatgpt and error.code == 401:
                raise ArvexError("OpenAI rejected the ChatGPT connection (HTTP 401). "
                                 "Reconnect your selected account with arvex setup --openai.") from None
            if self._chatgpt and error.code == 429:
                raise ArvexError("ChatGPT plan usage is limited (HTTP 429). Check ChatGPT Settings → Usage.") from None
            raise ArvexError(f"OpenAI request failed (HTTP {error.code}).") from None
        except (URLError, OSError, ValueError):
            raise ArvexError("Could not complete the OpenAI request.") from None
        try:
            self.last_usage = usage_counts(data.get("usage") if isinstance(data, dict) else None)
            if data["status"] != "completed":
                raise ArvexError("The model did not complete its response.")
            parts = [part for item in data["output"] if item["type"] == "message" for part in item["content"]]
            if any(part["type"] == "refusal" for part in parts):
                raise ArvexError("The model declined the request.")
            return json.loads("".join(part["text"] for part in parts if part["type"] == "output_text"))
        except (KeyError, TypeError, ValueError):
            raise ArvexError("The model returned an invalid response.") from None


def _json_response(response):
    raw = response.read(1_000_001)
    if len(raw) > 1_000_000:
        raise ArvexError("The model response was too large.")
    try:
        return json.loads(raw)
    except ValueError:
        raise ArvexError("The model returned an invalid response.") from None


def _completed_stream(response):
    deadline = time.monotonic() + 120
    size = 0
    fields = []
    while line := response.readline(1_000_001):
        size += len(line)
        if len(line) > 1_000_000 or size > 4_000_000 or time.monotonic() >= deadline:
            raise ArvexError("The ChatGPT stream exceeded its size or time limit.")
        if line.startswith(b"data:"):
            fields.append(line[5:].strip())
        elif not line.strip() and fields:
            body = b"\n".join(fields)
            fields.clear()
            try:
                event = json.loads(body)
                kind = event["type"]
                if kind == "response.completed":
                    return event["response"]
                if kind == "response.failed":
                    error = event["response"].get("error") or {}
                    if error.get("code") == "subscription_sharing_usage_limit_exceeded":
                        raise ArvexError("ChatGPT plan usage is limited. Check ChatGPT Settings → Usage.")
                    raise ArvexError("The ChatGPT model request failed.")
                if kind == "error":
                    error = event.get("error") or event
                    if error.get("code") == "subscription_sharing_usage_limit_exceeded":
                        raise ArvexError("ChatGPT Subscription Sharing usage limit reached. Wait for the limit to reset "
                                         "or explicitly select another connection in General settings.")
                    raise ArvexError("The ChatGPT model request failed.")
                if kind == "response.incomplete":
                    raise ArvexError("The ChatGPT model did not complete its response.")
            except (AttributeError, KeyError, TypeError, ValueError):
                raise ArvexError("The ChatGPT stream contained an invalid event.") from None
    raise ArvexError("The ChatGPT stream ended before the response completed.")


class DemoProvider:
    def step(self, instructions, messages, draft):
        if draft is None:
            return {"status": "continue", "text": "Prepare an offline echo of the latest request."}
        return {"status": "final", "text": f"Offline demo: {messages[-1]['content']}"}
