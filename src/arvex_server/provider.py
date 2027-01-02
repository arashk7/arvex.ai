"""Model adapters for the bounded turn loop."""

import json
import re
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .settings import ArvexError
from .execution import usage_counts
from .model_context import ContextLimitError
from .structured import FILE_STEP_SCHEMA, STEP_SCHEMA, parse_json, validate_step


# Structured steps carry whole file edits, and reasoning models also spend this budget on thinking.
MAX_OUTPUT_TOKENS = 16_000
REQUEST_TIMEOUT = 180


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAIProvider:
    def __init__(self, model, token, *, chatgpt=False):
        self.model = model
        self.provider = "chatgpt" if chatgpt else "openai"
        self._token = token
        self._chatgpt = chatgpt
        self.request_timeout = REQUEST_TIMEOUT

    def step(self, instructions, messages, draft, *, schema=STEP_SCHEMA):
        self.last_usage = {}
        if draft is not None:
            instructions += "\nReview the last assistant message as a draft for the latest user request."
            messages = [*messages, {"role": "assistant", "content": draft}]
        messages = [
            {"role": message["role"], "content": [
                {"type": "input_text", "text": message["content"]},
                *({"type": "input_image", "image_url": f"data:{image['media_type']};base64,{image['data']}"}
                  for image in message["images"]),
            ]} if message.get("images") else message for message in messages
        ]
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
            payload["max_output_tokens"] = MAX_OUTPUT_TOKENS
        try:
            request = Request("https://api.openai.com/v1/responses", data=json.dumps(payload).encode(),
                              headers={"Content-Type": "application/json",
                                       "Authorization": "Bearer " + self._token}, method="POST")
            with build_opener(NoRedirect).open(request, timeout=self.request_timeout) as response:
                data = _completed_stream(response, schema) if self._chatgpt else _json_response(response)
        except HTTPError as error:
            details = []
            try:
                if error.code == 400:
                    body = json.loads(error.read(8192))
                    info = body.get("error") if isinstance(body, dict) else None
                    if isinstance(info, dict):
                        for field in ("code", "param"):
                            value = info.get(field)
                            if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.\[\]-]{1,80}", value) and value not in self._token:
                                details.append(f"{field}={value}")
            except (OSError, ValueError):
                pass
            finally:
                error.close()
            if self._chatgpt and error.code == 401:
                raise ArvexError("OpenAI rejected the ChatGPT connection (HTTP 401). "
                                 "Reconnect your selected account with arvex setup --openai.") from None
            if self._chatgpt and error.code == 429:
                raise ArvexError("ChatGPT plan usage is limited (HTTP 429). Check ChatGPT Settings → Usage.") from None
            if "code=context_length_exceeded" in details:
                raise ContextLimitError("The model rejected the request because its context window was exceeded.") from None
            suffix = " " + ", ".join(details) + "." if details else ""
            raise ArvexError(f"OpenAI request failed (HTTP {error.code}).{suffix}") from None
        except (URLError, OSError, ValueError):
            raise ArvexError("Could not complete the OpenAI request.") from None
        try:
            self.last_usage = usage_counts(data.get("usage") if isinstance(data, dict) else None)
            if data["status"] != "completed":
                raise ArvexError("The model did not complete its response.")
            message = next((item for item in data["output"] if item["type"] == "message"
                            and (not self._chatgpt or _is_chatgpt_step_message(item, schema))), None)
            if message is None:
                raise ArvexError("The model returned an invalid response.")
            # Each assistant message is a separate step. Later messages may
            # assume the first action already ran and cannot drive this turn.
            parts = message["content"]
            if any(part["type"] == "refusal" for part in parts):
                raise ArvexError("The model declined the request.")
            if self._chatgpt and message.get("phase") == "commentary":
                return _commentary_step(parts, schema)
            return validate_step(parse_json(_message_text(parts)), schema)
        except (KeyError, TypeError, ValueError, RecursionError):
            raise ArvexError("The model returned an invalid response.") from None


def _message_text(parts):
    return "".join(part["text"] for part in parts if part["type"] == "output_text")


def _commentary_step(parts, schema):
    # Progress prose is not an action. Only a complete, schema-valid JSON
    # message can drive the turn; never execute a JSON prefix of other text.
    try:
        return validate_step(parse_json(_message_text(parts)), schema)
    except (ArvexError, ValueError, RecursionError):
        return None


def _is_chatgpt_step_message(message, schema):
    if message.get("phase") != "commentary":
        return True
    parts = message["content"]
    return any(part["type"] == "refusal" for part in parts) or _commentary_step(parts, schema) is not None


def _json_response(response):
    raw = response.read(1_000_001)
    if len(raw) > 1_000_000:
        raise ArvexError("The model response was too large.")
    try:
        return parse_json(raw)
    except (ValueError, RecursionError):
        raise ArvexError("The model returned an invalid response.") from None


def _completed_stream(response, schema=STEP_SCHEMA):
    deadline = time.monotonic() + 120
    size = 0
    fields = []
    first_message = None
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
                event = parse_json(body)
                kind = event["type"]
                if kind == "response.completed":
                    return event["response"]
                if kind == "response.output_item.added" and first_message is not None:
                    # The first completed assistant message is this Arvex step.
                    # Stop before later output can assume the action already ran.
                    return {"status": "completed", "output": [first_message]}
                if kind == "response.output_item.done" and first_message is None:
                    item = event.get("item")
                    if (isinstance(item, dict) and item.get("type") == "message" and item.get("status") == "completed"
                            and _is_chatgpt_step_message(item, schema)):
                        first_message = item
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
            except (AttributeError, KeyError, TypeError, ValueError, RecursionError):
                raise ArvexError("The ChatGPT stream contained an invalid event.") from None
    raise ArvexError("The ChatGPT stream ended before the response completed.")


class DemoProvider:
    def step(self, instructions, messages, draft, *, schema=STEP_SCHEMA):
        latest = messages[-1]["content"]
        supported = schema["properties"]["status"]["enum"]
        action = next((name for name in ("tool", "plugin_tool") if name in supported), None)
        if isinstance(latest, str) and latest.startswith("/tool ") and action:
            _, _, command = latest.partition(" ")
            tool, _, arguments = command.partition(" ")
            return {"status": action, "path": tool, "content": arguments or "{}", "text": ""}
        if isinstance(latest, str) and latest.startswith("Tool result (quoted JSON):"):
            return {"status": "final", "text": "Offline demo: " + latest.split("\n", 1)[-1]}
        if draft is None:
            return {"status": "continue", "text": "Prepare an offline echo of the latest request."}
        return {"status": "final", "text": f"Offline demo: {messages[-1]['content']}"}
