"""Shared settings and credentials kept outside project agent directories."""

import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from arvex_clt import ArvexError


DEFAULT_MODEL = "gpt-4.1-mini"


def config_directory(directory=None):
    return (Path(directory).expanduser() if directory is not None else Path.cwd() / ".arvex").resolve()


def read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        raise ArvexError(f"Invalid JSON configuration in {path}.") from None
    if not isinstance(data, dict):
        raise ArvexError(f"Expected a JSON object in {path}.")
    return data


def write_json(path, data):
    write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def write_text(path, text):
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(text)
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def shared_settings(directory):
    try:
        data = read_json(directory / "config.json")
    except FileNotFoundError:
        return {"model": DEFAULT_MODEL, "credentials": {}}
    if not isinstance(data.get("credentials"), dict) or not isinstance(data.get("model"), str):
        raise ArvexError(f"Invalid shared settings in {directory / 'config.json'}.")
    return data


CONNECTIONS = ("claude_account", "claude_profile", "chatgpt_account", "endpoint")


def activate_connection(data, key=None, value=None):
    """Select one connection; without a key, the OpenAI API key applies."""
    for name in CONNECTIONS:
        data.pop(name, None)
    if key is not None:
        data[key] = value


def setup(directory: str | Path | None = None, *, api_key: str | None = None,
          model: str | None = None, openai: bool | None = None, claude: bool = False,
          account: str = "default", reconnect: bool = False, claude_account: bool = False) -> Path:
    """Prepare the shared config directory and record any credentials supplied."""
    for name, value in (("API key", api_key), ("Model name", model)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ArvexError(f"{name} must be a nonempty string.")
    if sum((bool(openai), bool(claude), bool(claude_account), api_key is not None)) > 1:
        raise ArvexError("Choose one of ChatGPT, Claude account, Claude Console, or an OpenAI API key.")
    if type(reconnect) is not bool or reconnect and not (openai or claude or claude_account):
        raise ArvexError("Use reconnect only with ChatGPT or Claude sign-in.")
    root = config_directory(directory)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = shared_settings(root)
    if claude_account:
        from .claude_account import DEFAULT_MODEL as ACCOUNT_MODEL, connect
        connect(account, **({"reconnect": True} if reconnect else {}))
        data = shared_settings(root)
        activate_connection(data, "claude_account", account)
        data["claude_account_model"] = model.strip() if model is not None else data.get("claude_account_model", ACCOUNT_MODEL)
        write_json(root / "config.json", data)
        return root
    if claude:
        from .claude import DEFAULT_MODEL as DEFAULT_CLAUDE_MODEL, connect

        connect(account, **({"reconnect": True} if reconnect else {}))
        data = shared_settings(root)
        activate_connection(data, "claude_profile", account)
        data["claude_model"] = model.strip() if model is not None else data.get("claude_model", DEFAULT_CLAUDE_MODEL)
        write_json(root / "config.json", data)
        return root
    if openai:
        from .chatgpt import connect

        connect(root, account, model.strip() if model is not None else None,
                **({"reconnect": True} if reconnect else {}))
        data = shared_settings(root)
        activate_connection(data, "chatgpt_account", account)
        write_json(root / "config.json", data)
        return root
    if api_key is not None or openai is False:
        activate_connection(data)
    if api_key is not None:
        data["credentials"]["openai_api_key"] = api_key.strip()
    if model is not None:
        if name := data.get("endpoint"):
            from .endpoints import endpoint_record
            endpoint_record(data, name)["model"] = model.strip()
        else:
            data["model"] = model.strip()
    write_json(root / "config.json", data)
    return root


def load_credentials(directory: str | Path | None = None) -> dict[str, str]:
    """Load credentials from shared config, with an environment override for OpenAI."""
    credentials = shared_settings(config_directory(directory))["credentials"]
    if any(not isinstance(value, str) for value in credentials.values()):
        raise ArvexError("Credential values must be strings.")
    if key := os.environ.get("OPENAI_API_KEY", "").strip():
        credentials["openai_api_key"] = key
    return credentials
