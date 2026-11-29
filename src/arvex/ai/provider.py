"""Model adapters for the bounded turn loop."""

import json
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .settings import ArvexError


STEP_SCHEMA = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["continue", "final"]},
        "text": {"type": "string"},
    },
    "required": ["status", "text"],
    "additionalProperties": False,
}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenAIProvider:
    def __init__(self, model, api_key):
        self.model = model
        self._api_key = api_key

    def step(self, instructions, messages, draft):
        if draft is not None:
            instructions += "\nReview the last assistant message as a draft for the latest user request."
            messages = [*messages, {"role": "assistant", "content": draft}]
        payload = {
            "model": self.model,
            "instructions": instructions,
            "input": messages,
            "store": False,
            "max_output_tokens": 1000,
            "text": {"format": {"type": "json_schema", "name": "arvex_step",
                                "strict": True, "schema": STEP_SCHEMA}},
        }
        request = Request("https://api.openai.com/v1/responses", data=json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json",
                                   "Authorization": "Bearer " + self._api_key}, method="POST")
        try:
            with build_opener(NoRedirect).open(request, timeout=45) as response:
                raw = response.read(1_000_001)
        except HTTPError as error:
            error.close()
            raise ArvexError(f"OpenAI request failed (HTTP {error.code}).") from None
        except (URLError, OSError, ValueError):
            raise ArvexError("Could not complete the OpenAI request.") from None
        if len(raw) > 1_000_000:
            raise ArvexError("The model response was too large.")
        try:
            data = json.loads(raw)
            if data["status"] != "completed":
                raise ArvexError("The model did not complete its response.")
            parts = [part for item in data["output"] if item["type"] == "message" for part in item["content"]]
            if any(part["type"] == "refusal" for part in parts):
                raise ArvexError("The model declined the request.")
            return json.loads("".join(part["text"] for part in parts if part["type"] == "output_text"))
        except (KeyError, TypeError, ValueError):
            raise ArvexError("The model returned an invalid response.") from None


class DemoProvider:
    def step(self, instructions, messages, draft):
        if draft is None:
            return {"status": "continue", "text": "Prepare an offline echo of the latest request."}
        return {"status": "final", "text": f"Offline demo: {messages[-1]['content']}"}
