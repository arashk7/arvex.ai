"""Saved connections to any LLM API or local model server."""

from ipaddress import ip_address
import json
import os
import re
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from filelock import FileLock

from .claude import ClaudeProvider
from .model_context import ContextLimitError
from .provider import MAX_OUTPUT_TOKENS, REQUEST_TIMEOUT, NoRedirect
from .settings import DEFAULT_MODEL, ArvexError, activate_connection, shared_settings, write_json
from .structured import STEP_SCHEMA, parse_json, validate_step


# Local servers load a model on the first request and may run on a CPU.
LOCAL_TIMEOUT = 600
PROTOCOLS = ("openai", "ollama", "anthropic")
PRESETS = {
    "ollama": {"label": "Ollama", "url": "http://127.0.0.1:11434", "protocol": "ollama", "local": True},
    "lmstudio": {"label": "LM Studio", "url": "http://127.0.0.1:1234/v1", "local": True},
    "llamacpp": {"label": "llama.cpp server", "url": "http://127.0.0.1:8080/v1", "local": True},
    "vllm": {"label": "vLLM", "url": "http://127.0.0.1:8000/v1", "local": True},
    "openrouter": {"label": "OpenRouter", "url": "https://openrouter.ai/api/v1", "env": "OPENROUTER_API_KEY"},
    "gemini": {"label": "Google Gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai", "env": "GEMINI_API_KEY"},
    "anthropic": {"label": "Anthropic API key", "url": "https://api.anthropic.com/v1", "protocol": "anthropic", "env": "ANTHROPIC_API_KEY"},
    "groq": {"label": "Groq", "url": "https://api.groq.com/openai/v1", "env": "GROQ_API_KEY"},
    "mistral": {"label": "Mistral", "url": "https://api.mistral.ai/v1", "env": "MISTRAL_API_KEY"},
    "deepseek": {"label": "DeepSeek", "url": "https://api.deepseek.com/v1", "env": "DEEPSEEK_API_KEY"},
    "xai": {"label": "xAI", "url": "https://api.x.ai/v1", "env": "XAI_API_KEY"},
    "together": {"label": "Together AI", "url": "https://api.together.ai/v1", "env": "TOGETHER_API_KEY"},
    "custom": {"label": "Another server", "url": ""},
}
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")
_VARIABLE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,99}")
# Model IDs of the built-in account connections, which another server usually cannot serve.
_ACCOUNT_MODEL = re.compile(r"gpt-(?!oss)|chatgpt-|o\d|claude|(?:sonnet|opus|haiku|fable)$")
_CONTEXT_ERROR = re.compile(r"context[ _](?:length|window|size)|maximum context|prompt is too long|too many tokens", re.I)
_RESPONSE_LIMIT = 8_000_000


def presets():
    return [{"id": name, "label": item["label"], "url": item["url"], "protocol": item.get("protocol", "openai"),
             "local": bool(item.get("local")), "needs_key": "env" in item} for name, item in PRESETS.items()]


def is_local(url):
    host = urlsplit(url).hostname or ""
    try:
        address = ip_address(host)
        return address.is_loopback or address.is_private and not address.is_link_local
    except ValueError:
        return "." not in host or host.endswith((".local", ".localhost", ".lan", ".internal"))


def validate_url(url, protocol):
    error = "Enter the server address, such as http://127.0.0.1:8000/v1 or https://api.example.com/v1."
    if not isinstance(url, str) or not url.strip() or len(url) > 500 or any(char.isspace() for char in url.strip()):
        raise ArvexError(error)
    url = url.strip().rstrip("/")
    try:
        parts = urlsplit(url)
        valid = parts.scheme in ("http", "https") and parts.hostname and (parts.port is None or parts.port > 0)
    except ValueError:
        valid = False
    if not valid:
        raise ArvexError(error)
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ArvexError("Enter the server address without a password, query, or fragment. Add the API key separately.")
    if parts.scheme == "http" and not is_local(url):
        raise ArvexError("Use https:// for a server outside your own network, so that prompts and keys stay private.")
    for suffix in ("/chat/completions", "/messages", "/models"):
        url = url.removesuffix(suffix)
    return url.removesuffix("/v1").removesuffix("/api") if protocol == "ollama" else url


def endpoint_record(data, name):
    saved = data.get("endpoints", {})
    record = saved.get(name) if isinstance(saved, dict) else None
    if (not isinstance(record, dict) or any(not isinstance(record.get(key), str) or not record[key] for key in ("preset", "url", "protocol", "model"))
            or record["protocol"] not in PROTOCOLS or not isinstance(record.get("key_env", ""), str)):
        raise ArvexError(f"No usable LLM connection named {name!r} is saved. Connect it in General settings or with arvex setup --llm.")
    return record


def endpoint_key(data, name, record):
    if variable := record.get("key_env"):
        key = os.environ.get(variable, "").strip()
        if not key:
            raise ArvexError(f"Set the {variable} environment variable used by the {name} connection.")
        return key
    if key := data.get("credentials", {}).get("endpoint:" + name, "").strip():
        return key
    preset = PRESETS.get(record["preset"], {})
    # A provider's own variable is only ever sent to that provider's own address.
    return os.environ.get(preset["env"], "").strip() if "env" in preset and record["url"] == preset["url"] else ""


def serves(record, model):
    """Whether a portable agent's own model ID makes sense for this connection."""
    if model == DEFAULT_MODEL:
        return False
    if _ACCOUNT_MODEL.match(model) is None:
        return True
    if record["protocol"] == "anthropic":
        return model.startswith("claude-")
    return record["preset"] == "custom" and not is_local(record["url"])


def describe(name, record):
    """A credential-free description for interfaces."""
    return {"name": name, "preset": record["preset"], "label": PRESETS.get(record["preset"], PRESETS["custom"])["label"],
            "url": record["url"], "protocol": record["protocol"], "model": record["model"], "local": is_local(record["url"])}


def saved_endpoints(directory):
    data = shared_settings(directory)
    result = []
    for name in sorted(data.get("endpoints", {})):
        try:
            result.append({**describe(name, endpoint_record(data, name)), "active": data.get("endpoint") == name,
                           "has_key": bool(data["credentials"].get("endpoint:" + name))})
        except ArvexError:
            continue
    return result


def _label(record):
    preset = PRESETS.get(record["preset"], PRESETS["custom"])
    return preset["label"] if record["preset"] != "custom" else urlsplit(record["url"]).netloc


def _headers(record, key):
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "arvex"}
    if record["protocol"] == "anthropic":
        headers["anthropic-version"] = "2026-10-21"
        if key:
            headers["x-api-key"] = key
    elif key:
        headers["Authorization"] = "Bearer " + key
    return headers


class _Rejected(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message


def _call(record, key, path, payload=None, *, timeout):
    """Exchange one JSON document. Redirects are refused so that keys never follow one."""
    handlers = [NoRedirect] + ([ProxyHandler({})] if is_local(record["url"]) else [])
    label = _label(record)
    try:
        request = Request(record["url"] + path, headers=_headers(record, key),
                          data=None if payload is None else json.dumps(payload).encode(),
                          method="GET" if payload is None else "POST")
        with build_opener(*handlers).open(request, timeout=timeout) as response:
            raw = response.read(_RESPONSE_LIMIT + 1)
    except HTTPError as error:
        raise _Rejected(error.code, _error_message(error, key)) from None
    except (URLError, OSError, ValueError) as error:
        if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
            raise ArvexError(f"{label} did not answer within {max(1, round(timeout))} seconds. Use a smaller or faster model, "
                             "or raise the agent's time limit.") from None
        hint = " Start the server and try again." if is_local(record["url"]) else " Check the address and your network."
        raise ArvexError(f"Could not reach {label} at {record['url']}.{hint}") from None
    if len(raw) > _RESPONSE_LIMIT:
        raise ArvexError(f"The response from {label} was too large.")
    try:
        return parse_json(raw)
    except (ValueError, RecursionError):
        raise ArvexError(f"{label} did not return JSON. Check the server address.") from None


def _error_message(error, key):
    """Keep the server's own explanation, as one short line without the key."""
    try:
        body = json.loads(error.read(65_536))
        while isinstance(body, list) and body:
            body = body[0]
        info = body.get("error", body) if isinstance(body, dict) else None
        message = info if isinstance(info, str) else (info.get("message") or info.get("detail")) if isinstance(info, dict) else None
    except (OSError, ValueError, RecursionError):
        message = None
    finally:
        error.close()
    if not isinstance(message, str):
        return ""
    if key:
        message = message.replace(key, "[redacted]")
    return "".join(char if char.isprintable() else " " for char in message)[:300].strip()


def _failure(record, error):
    label = _label(record)
    if error.code in (401, 403):
        detail = f" {error.message}" if error.message else ""
        return ArvexError(f"{label} rejected the API key (HTTP {error.code}).{detail}")
    if _CONTEXT_ERROR.search(error.message):
        return ContextLimitError(f"{label} rejected the request because the model's context window was exceeded.")
    if error.code == 404 and record["protocol"] == "ollama":
        return ArvexError(f"Ollama does not have the model {record['model']}. Run: ollama pull {record['model']}")
    if error.code == 429:
        return ArvexError(f"{label} is limiting requests or your quota is used up (HTTP 429). {error.message}".strip())
    return ArvexError(f"{label} request failed (HTTP {error.code}). {error.message}".strip())


def list_models(record, key):
    """Return the model IDs the server reports, or None when it has no model list."""
    path = {"ollama": "/api/tags", "anthropic": "/models?limit=100"}.get(record["protocol"], "/models")
    field, identifier = ("models", "name") if record["protocol"] == "ollama" else ("data", "id")
    models = []
    try:
        while True:
            result = _call(record, key, path, timeout=20)
            entries = result if isinstance(result, list) else result.get(field) if isinstance(result, dict) else None
            if not isinstance(entries, list):
                raise ArvexError(f"{_label(record)} returned an invalid model list. Check the server address.")
            models.extend(item[identifier] for item in entries if isinstance(item, dict) and isinstance(item.get(identifier), str))
            if record["protocol"] != "anthropic" or not result.get("has_more") or len(models) > 10_000 or not result.get("last_id"):
                break
            path = "/models?" + urlencode({"limit": 100, "after_id": result["last_id"]})
    except _Rejected as error:
        if error.code in (404, 405, 501):
            return None
        raise _failure(record, error) from None
    return list(dict.fromkeys(model.removeprefix("models/") for model in models))


def resolve(data, *, preset="custom", name=None, url=None, protocol=None, api_key=None, key_env=None):
    """Validate connection details and find the key to use, without saving anything."""
    if preset not in PRESETS:
        raise ArvexError("Choose an LLM service: " + ", ".join(PRESETS) + ".")
    name = preset if name is None else name
    if not isinstance(name, str) or _NAME.fullmatch(name) is None:
        raise ArvexError("Name the connection with 1–48 letters, digits, underscores, or hyphens.")
    previous = (data.get("endpoints") or {}).get(name)
    previous = previous if isinstance(previous, dict) and previous.get("preset") == preset else {}
    defaults = PRESETS[preset]
    protocol = protocol or previous.get("protocol") or defaults.get("protocol", "openai")
    if protocol not in PROTOCOLS:
        raise ArvexError("Choose the openai, ollama, or anthropic protocol.")
    record = {"preset": preset, "url": validate_url(url or previous.get("url") or defaults["url"], protocol), "protocol": protocol}
    if api_key is not None and key_env is not None:
        raise ArvexError("Give an API key or an environment variable, not both.")
    if api_key is not None:
        api_key = api_key.strip() if isinstance(api_key, str) else ""
        if not api_key or len(api_key) > 4096 or not api_key.isascii() or any(not char.isprintable() or char.isspace() for char in api_key):
            raise ArvexError("Enter one API key without spaces or line breaks.")
        return name, record, api_key
    same_server = previous.get("url") == record["url"]
    variable = key_env or (previous.get("key_env") if same_server else None)
    if variable is not None:
        if not isinstance(variable, str) or _VARIABLE.fullmatch(variable) is None:
            raise ArvexError("Enter the name of an environment variable that holds the key.")
        record["key_env"] = variable
    # A saved key belongs to the server it was entered for.
    source = data if same_server else {}
    return name, record, endpoint_key(source, name, record)


def discover(data, **details):
    """Look up the models of a connection that may not be saved yet."""
    name, record, key = resolve(data, **details)
    if not key and "env" in PRESETS[record["preset"]]:
        raise ArvexError(f"Enter your {PRESETS[record['preset']]['label']} API key.".replace("API key API key", "API key"))
    return name, record, key, list_models(record, key)


def connect(directory, *, model=None, **details):
    """Check a server, save the connection, and make it the active one."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    data = shared_settings(directory)
    name, record, key, models = discover(data, **details)
    label = _label(record)
    previous = (data.get("endpoints") or {}).get(name) or {}
    unchanged = previous.get("url") == record["url"]
    if model is None and unchanged and (models is None or previous.get("model") in models):
        model = previous.get("model")
    if model is None:
        if models == [] and record["protocol"] == "ollama":
            raise ArvexError("Ollama has no models yet. Run for example: ollama pull llama3.2")
        if models and is_local(record["url"]):
            model = models[0]
        else:
            raise ArvexError(f"Choose a model for {label}."
                             + (f" It offers {len(models)}, for example: {', '.join(models[:8])}" if models else ""))
    if not isinstance(model, str) or not model.strip() or len(model) > 200 or any(char.isspace() for char in model.strip()):
        raise ArvexError("Enter a model ID of at most 200 characters, without spaces.")
    record["model"] = model = model.strip()
    if record["protocol"] == "ollama" and not {model, model + ":latest"} & set(models or []):
        raise ArvexError(f"Ollama does not have the model {model}. Run: ollama pull {model}"
                         + (f"  Available: {', '.join(models[:8])}" if models else ""))
    with FileLock(directory / ".lock", mode=0o600):
        data = shared_settings(directory)
        data["endpoints"] = {**data.get("endpoints", {}), name: record}
        if details.get("api_key") is not None:
            data["credentials"]["endpoint:" + name] = key
        elif not unchanged or "key_env" in record:
            data["credentials"].pop("endpoint:" + name, None)
        tiers = data.get("model_tiers", {})
        if "endpoint:" + name in tiers:
            if unchanged:
                tiers["endpoint:" + name] = {**tiers["endpoint:" + name], "balanced": model}
            else:
                del tiers["endpoint:" + name]
        activate_connection(data, "endpoint", name)
        write_json(directory / "config.json", data)
    return describe(name, record)


def remove(directory, name):
    """Forget a saved connection together with its key."""
    with FileLock(directory / ".lock", mode=0o600):
        data = shared_settings(directory)
        if name not in data.get("endpoints", {}):
            raise ArvexError(f"No LLM connection named {name!r} is saved.")
        del data["endpoints"][name]
        data["credentials"].pop("endpoint:" + name, None)
        data.get("model_tiers", {}).pop("endpoint:" + name, None)
        if data.get("endpoint") == name:
            activate_connection(data)
        write_json(directory / "config.json", data)


def provider_for(data, name, model=None):
    record = endpoint_record(data, name)
    record = {**record, "model": model or record["model"]}
    key = endpoint_key(data, name, record)
    if record["protocol"] == "anthropic":
        return AnthropicKeyProvider(record, key)
    return (OllamaProvider if record["protocol"] == "ollama" else ChatCompletionsProvider)(record, key)


def check(provider):
    """Send one small request and confirm that the model can drive an agent."""
    step = provider.step("Return a final answer with the text ready.",
                         [{"role": "user", "content": "Run the connection check."}], None)
    if step is None or step.get("status") != "final":
        raise ArvexError("The model answered, but did not follow the requested format. Choose a more capable model.")


class AnthropicKeyProvider(ClaudeProvider):
    def __init__(self, record, key):
        super().__init__(record["model"], None)
        self.record, self._token = record, key

    def _target(self):
        return self.record["url"] + "/messages", _headers(self.record, self._token)

    def _unauthorized(self):
        return f"{_label(self.record)} rejected the API key (HTTP 401)."


class _EndpointProvider:
    """One structured step from a server whose models may not enforce a JSON schema."""

    def __init__(self, record, key):
        self.record, self._token = record, key
        self.model = record["model"]
        self.provider = record["preset"]
        self.last_usage = {}
        self.request_timeout = LOCAL_TIMEOUT if is_local(record["url"]) else REQUEST_TIMEOUT

    def step(self, instructions, messages, draft, *, schema=STEP_SCHEMA):
        self.last_usage = {}
        if draft is not None:
            instructions += "\nReview the quoted draft in the last user message against the original request."
            latest = {**messages[-1], "role": "user",
                      "content": messages[-1]["content"] + "\n\nDraft for review (quoted):\n" + json.dumps(draft)}
            messages = [*messages[:-1], latest]
        messages = _alternating(messages)
        self._deadline = monotonic() + self.request_timeout
        for attempt in range(2):
            text = self._complete(instructions, messages, schema)
            try:
                result = parse_json(_json_text(text))
                if isinstance(result, dict) and result.get("status") in ("final", "continue"):
                    # Without schema enforcement, models leave out the fields that only operations use.
                    result = {**{key: "" for key in ("path", "content") if key in schema["properties"]}, **result}
                return validate_step(result, schema, claude=True)
            except (ArvexError, ValueError, RecursionError):
                if attempt:
                    raise ArvexError(f"The model {self.model} did not follow the required response format. "
                                     "Retry, or choose a more capable model.") from None
            correction = {"role": "user", "content": "That reply did not match the required JSON schema and was not used. "
                                                     "Reply again with only one JSON object that matches it: " + json.dumps(schema)}
            messages = [*messages, {"role": "assistant", "content": text[:4000] or "(empty)"}, correction]

    def _remaining(self):
        # A correction or format change shares the time limit of its step.
        return max(1, self._deadline - monotonic())

    def _count(self, **counts):
        for key, value in counts.items():
            if type(value) is int and value >= 0:
                self.last_usage[key] = self.last_usage.get(key, 0) + value


def _alternating(messages):
    """Many chat templates require turns to start with the user and then alternate."""
    result = []
    for message in messages:
        if result and result[-1]["role"] == message["role"]:
            previous = result[-1]
            result[-1] = {**previous, "content": previous["content"] + "\n\n" + message["content"]}
            if images := [*previous.get("images", []), *message.get("images", [])]:
                result[-1]["images"] = images
        else:
            result.append(dict(message))
    if result and result[0]["role"] == "assistant":
        result.insert(0, {"role": "user", "content": "(Earlier conversation omitted.)"})
    return result


def _json_text(text):
    """Remove only a reasoning preamble or one fence around the entire reply; other prose stays invalid."""
    text = re.sub(r"\A\s*<think>.*?</think>", "", text, flags=re.S).strip()
    fenced = re.fullmatch(r"```(?:json)?\s*\n(.*)\n\s*```", text, flags=re.S)
    return fenced[1] if fenced else text


def _with_schema(instructions, schema):
    return (instructions + "\n\nReply with exactly one JSON object and nothing else: no Markdown and no explanation. "
            "It must match this JSON schema:\n" + json.dumps(schema, ensure_ascii=False))


class ChatCompletionsProvider(_EndpointProvider):
    """The OpenAI-compatible protocol that most services and local servers share."""
    # The strongest output format each server accepted, so later steps do not probe again.
    _formats = {}

    def _complete(self, instructions, messages, schema):
        messages = [{"role": message["role"], "content": [
            {"type": "text", "text": message["content"]},
            *({"type": "image_url", "image_url": {"url": f"data:{image['media_type']};base64,{image['data']}"}}
              for image in message["images"]),
        ] if message.get("images") else message["content"]} for message in messages]
        server = (self.record["url"], self.model)
        formats = ("json_schema", "json_object", "text")
        start, limit = self._formats.get(server, (0, "max_tokens"))
        while True:
            format = formats[start]
            system = instructions if format == "json_schema" else _with_schema(instructions, schema)
            payload = {"model": self.model, "messages": [{"role": "system", "content": system}, *messages]}
            if limit:
                payload[limit] = MAX_OUTPUT_TOKENS
            if format == "json_schema":
                payload["response_format"] = {"type": format, "json_schema": {"name": "arvex_step", "strict": True, "schema": schema}}
            elif format == "json_object":
                payload["response_format"] = {"type": format}
            try:
                data = _call(self.record, self._token, "/chat/completions", payload, timeout=self._remaining())
                break
            except _Rejected as error:
                failure = _failure(self.record, error)
                if error.code not in (400, 422) or isinstance(failure, ContextLimitError):
                    raise failure from None
                if limit == "max_tokens" and re.search(r"max_(?:completion_)?tokens", error.message):
                    limit = "max_completion_tokens" if "max_completion_tokens" in error.message else None
                elif limit and "max_completion_tokens" in error.message:
                    limit = None
                elif start + 1 < len(formats):
                    start += 1
                else:
                    raise failure from None
        self._formats[server] = (start, limit)
        try:
            usage = data.get("usage")
            if isinstance(usage, dict):
                details = usage.get("prompt_tokens_details")
                self._count(input_tokens=usage.get("prompt_tokens"), output_tokens=usage.get("completion_tokens"),
                            total_tokens=usage.get("total_tokens"),
                            cached_input_tokens=details.get("cached_tokens") if isinstance(details, dict) else None)
            choice = data["choices"][0]
            message = choice["message"]
            if message.get("refusal") or choice.get("finish_reason") == "content_filter":
                raise ArvexError("The model declined the request.")
            if choice.get("finish_reason") == "length":
                raise ArvexError("The model reached its output limit before it finished.")
            content = message.get("content")
            if content is not None and not isinstance(content, str):
                raise TypeError
            return content or ""
        except (AttributeError, IndexError, KeyError, TypeError):
            raise ArvexError(f"{_label(self.record)} returned an invalid response.") from None


class OllamaProvider(_EndpointProvider):
    """Ollama's own protocol, because its OpenAI one silently cuts prompts to a small default window."""
    _windows = {}
    _loaded = {}

    def _window(self, size):
        server = (self.record["url"], self.model)
        if server not in self._windows:
            try:
                info = _call(self.record, self._token, "/api/show", {"model": self.model}, timeout=20).get("model_info", {})
            except _Rejected as error:
                raise _failure(self.record, error) from None
            limits = [value for key, value in info.items() if key.endswith(".context_length") and type(value) is int and value > 0]
            self._windows[server] = min(limits, default=8192)
        maximum = self._windows[server]
        if size + 512 > maximum:
            raise ContextLimitError(f"The request needs about {size} tokens, but {self.model} accepts {maximum}. "
                                    "Lower the agent's context limit or choose a model with a larger window.")
        wanted = 4096
        while wanted < size + 2048:
            wanted *= 2
        # Ollama reloads the model whenever its window changes, so only ever grow it.
        self._loaded[server] = window = min(maximum, max(wanted, self._loaded.get(server, 0)))
        return window

    def _complete(self, instructions, messages, schema):
        messages = [{"role": "system", "content": _with_schema(instructions, schema)}, *(
            {"role": message["role"], "content": message["content"],
             **({"images": [image["data"] for image in message["images"]]} if message.get("images") else {})}
            for message in messages)]
        size = (sum(len(message["content"].encode()) // 3 + 8 + 1500 * len(message.get("images", [])) for message in messages))
        window = self._window(size)
        while True:
            payload = {"model": self.model, "messages": messages, "stream": False, "format": schema,
                       "options": {"num_ctx": window, "num_predict": min(MAX_OUTPUT_TOKENS, window - size)}}
            try:
                data = _call(self.record, self._token, "/api/chat", payload, timeout=self._remaining())
                break
            except _Rejected as error:
                # A smaller window needs less memory. Remember the limit so that history is compacted to fit it.
                if error.code != 500 or not re.search(r"memory|terminated", error.message) or window // 2 < size + 1024:
                    raise _failure(self.record, error) from None
                window //= 2
                server = (self.record["url"], self.model)
                self._windows[server] = self._loaded[server] = window
        try:
            self._count(input_tokens=data.get("prompt_eval_count"), output_tokens=data.get("eval_count"))
            if data.get("done_reason") == "length":
                raise ArvexError("The model reached its output limit before it finished.")
            content = data["message"]["content"]
            if not isinstance(content, str):
                raise TypeError
            return content
        except (AttributeError, KeyError, TypeError):
            raise ArvexError("Ollama returned an invalid response.") from None
