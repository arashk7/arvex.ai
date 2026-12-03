"""Claude Console sign-in and the Messages API adapter."""

import json
import os
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener

from .provider import NoRedirect, STEP_SCHEMA, _json_response
from .settings import ArvexError


DEFAULT_MODEL = "claude-haiku-5-5"


def _ant(action, profile, *, capture=False):
    if not isinstance(profile, str) or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", profile) is None:
        raise ArvexError("Use a Claude profile name of 1–48 letters, digits, underscores, or hyphens.")
    env = os.environ.copy()
    for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL"):
        env.pop(key, None)
    command = ["ant", "auth", action, "--profile", profile]
    if capture:
        command.append("--access-token")
    try:
        result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL if capture else None,
                                capture_output=capture, text=True, timeout=30 if capture else 600)
    except FileNotFoundError:
        raise ArvexError("Install Anthropic's ant CLI and put it on PATH to use Claude Console sign-in.") from None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        raise ArvexError(f"Could not complete the Claude CLI {action} command.") from None
    if result.returncode:
        raise ArvexError(f"Could not authenticate Claude profile {profile}. Run arvex setup --claude {profile}.")
    return result.stdout


def _access_token(profile):
    token = _ant("print-credentials", profile, capture=True).strip()
    if len(token) > 16_384 or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", token) is None:
        raise ArvexError(f"No valid access token for Claude profile {profile}. Run arvex setup --claude {profile}.")
    return token


def connect(profile):
    """Authorize a Claude Console workspace and let Anthropic manage its credentials."""
    _ant("login", profile)
    _access_token(profile)


class ClaudeProvider:
    def __init__(self, model, profile):
        self.model = model
        self._profile = profile

    def step(self, instructions, messages, draft, *, schema=STEP_SCHEMA):
        if draft is not None:
            # Structured output cannot prefill the final assistant message.
            instructions += "\nReview the quoted draft in the last user message against the original request."
            content = messages[-1]["content"] + "\n\nDraft for review (quoted):\n" + json.dumps(draft)
            messages = [*messages[:-1], {"role": "user", "content": content}]
        payload = {
            "model": self.model,
            "max_tokens": 2000,
            "system": instructions,
            "messages": messages,
            "output_config": {"format": {"type": "json_schema", "schema": schema}},
        }
        token = _access_token(self._profile)
        try:
            request = Request("https://api.anthropic.com/v1/messages", data=json.dumps(payload).encode(),
                              headers={"Content-Type": "application/json", "anthropic-version": "2026-10-21",
                                       "Authorization": "Bearer " + token}, method="POST")
            with build_opener(NoRedirect).open(request, timeout=45) as response:
                data = _json_response(response)
        except HTTPError as error:
            error.close()
            if error.code == 401:
                raise ArvexError(
                    f"Claude rejected the connection. Reconnect with arvex setup --claude {self._profile}.") from None
            raise ArvexError(f"Claude request failed (HTTP {error.code}).") from None
        except (URLError, OSError, ValueError):
            raise ArvexError("Could not complete the Claude request.") from None
        try:
            if data["stop_reason"] == "refusal":
                raise ArvexError("Claude declined the request.")
            if data["stop_reason"] != "end_turn":
                raise ArvexError("Claude did not complete its response.")
            result = json.loads("".join(block["text"] for block in data["content"] if block["type"] == "text"))
            if isinstance(result, dict) and isinstance(result.get("status"), str):
                result["status"] = result["status"].lower()
            return result
        except (KeyError, TypeError, ValueError):
            raise ArvexError("Claude returned an invalid response.") from None
