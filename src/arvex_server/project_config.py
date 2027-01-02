"""Credential-free project settings and models available to the active connection."""

from dataclasses import asdict
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, build_opener

from filelock import FileLock

from .provider import NoRedirect, _json_response
from .models import connection_key, model_tiers as effective_model_tiers, openai_key, validate_model_tiers
from .registry import API_VERSION
from .settings import ArvexError, activate_connection, config_directory, load_credentials, read_json, shared_settings, write_json


def provider_root(project):
    from .agent import is_agent_directory, load_package_agent

    if is_agent_directory(project) and read_json(project / "agent.json").get("schema_version") == API_VERSION:
        return load_package_agent(project).config_dir
    return config_directory(project / ".arvex")


def sandbox_policy_root(project):
    from .agent import is_agent_directory, load_package_agent

    if is_agent_directory(project) and read_json(project / "agent.json").get("schema_version") == API_VERSION:
        return load_package_agent(project).sandbox_policy_directory
    return project


def sandbox_configuration(project):
    from arvex_clt.sandbox import load_config
    return asdict(load_config(sandbox_policy_root(project)))


def update_sandbox_configuration(project, changes):
    from arvex_clt.sandbox import SandboxConfig, load_config
    from arvex_clt.sandbox.review import write_private
    from arvex_clt.tools.file_manager import _open_directory
    project = sandbox_policy_root(project)
    root = project / ".arvex"
    root.mkdir(mode=0o700, exist_ok=True)
    with _open_directory(root), FileLock(root / "sandbox.lock", mode=0o600):
        proposed = {**asdict(load_config(project)), **changes}
        config = SandboxConfig.parse(proposed)
        if len(json.dumps(asdict(config)).encode()) > 64000:
            raise ArvexError("Sandbox configuration must be below 64 KB.")
        write_private(root / "sandbox.json", asdict(config))
    return asdict(config)


def sandbox_changes(project):
    """Change sets of sandboxed agents that the user has not applied yet."""
    from arvex_clt.sandbox.review import describe_changes, saved_bundles
    from .project_directory import work_directory

    directory = work_directory(project)
    if not (directory / ".arvex-sandbox").is_dir():
        return []
    return [{"id": bundle["id"], "state": bundle["state"], "files": describe_changes(directory, bundle)}
            for bundle in reversed(saved_bundles(directory))
            if not bundle["client"] and bundle.get("state") in ("pending", "replaced") and bundle["changes"]][:20]


def review_sandbox_changes(project, session, action):
    """The signed-in workbench user reviewed the listed files, so one decision covers this change set."""
    from arvex_clt.sandbox.review import apply_bundle, discard_bundle, read_bundle, skipped_changes
    from .project_directory import work_directory

    if re.fullmatch(r"[a-f0-9]{32}", session) is None:
        raise ArvexError("Choose a saved sandbox change set.")
    directory = work_directory(project)
    try:
        if action == "discard":
            discard_bundle(directory, session)
            return {"applied": [], "skipped": []}
        skipped = skipped_changes(read_bundle(directory, session))
        return {"applied": apply_bundle(directory, session, confirm=lambda request: True,
                                        policy_directory=sandbox_policy_root(project)), "skipped": skipped}
    except FileNotFoundError:
        raise ArvexError("This sandbox change set is no longer available.") from None


def project_configuration(project):
    root = provider_root(project)
    data = shared_settings(root)
    provider, account, model = "openai", "", data["model"]
    connected = bool(load_credentials(root).get("openai_api_key"))
    if data.get("claude_account"):
        from .claude_account import DEFAULT_MODEL
        provider, account, model = "claude_account", data["claude_account"], data.get("claude_account_model", DEFAULT_MODEL)
        connected = True
    elif data.get("claude_profile"):
        from .claude import DEFAULT_MODEL
        provider, account, model = "claude", data["claude_profile"], data.get("claude_model", DEFAULT_MODEL)
        connected = True
    elif data.get("chatgpt_account"):
        from .chatgpt import account_record
        provider, account = "chatgpt", data["chatgpt_account"]
        record = account_record(root, account)
        model, connected = record.get("model"), bool(record.get("access_token"))
    elif data.get("endpoint"):
        from .endpoints import describe, endpoint_record
        provider, account = "endpoint", data["endpoint"]
        endpoint = describe(account, endpoint_record(data, account))
        model, connected = endpoint["model"], True
    tiers = effective_model_tiers(root, data, fallback=model)
    return {**({"endpoint": endpoint} if provider == "endpoint" else {}),
            "provider": provider, "account": account, "model": tiers["balanced"],
            "model_tiers": tiers, "default_model_tier": "balanced", "connected": connected,
            "theme": data.get("theme", "light"),
            "config_dir": str(root), "available_tools": ["filesystem", "terminal"]}


def update_project_configuration(project, *, model=None, model_tiers=None, api_key=None, provider=None, account=None, theme=None):
    root = provider_root(project)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if theme is not None and theme not in ("light", "dark"):
        raise ArvexError("Choose light or dark for the workbench theme.")
    for key, value in (("model", model), ("API key", api_key), ("account", account)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            raise ArvexError(f"{key} must be a nonempty string.")
    if model_tiers is not None:
        model_tiers = validate_model_tiers(model_tiers)
        if model is not None:
            raise ArvexError("Choose model_tiers or a legacy default model, not both.")
    with FileLock(root / ".lock", mode=0o600):
        data = shared_settings(root)
        if theme is not None:
            data["theme"] = theme
        if all(value is None for value in (model, model_tiers, api_key, provider, account)):
            write_json(root / "config.json", data)
            return project_configuration(project)
        current = project_configuration(project)
        provider = provider or current["provider"]
        if provider not in ("openai", "chatgpt", "claude", "claude_account", "endpoint"):
            raise ArvexError("Choose openai, chatgpt, claude_account, claude (Console), or endpoint (another LLM API or local model).")
        if api_key is not None and provider != "openai":
            raise ArvexError("API keys here are for the OpenAI API connection. Reconnect another service to change its key.")
        if provider == "chatgpt":
            from .chatgpt import account_record, set_model
            selected = account or data.get("chatgpt_account") or "default"
            record = account_record(root, selected)
            if not record:
                raise ArvexError("Connect this ChatGPT account in General settings, or run arvex setup --openai " + selected)
            if model is not None:
                # Preserve credentials during model edits and serialize with token refresh.
                from .chatgpt import _available_models, credentials
                token, _ = credentials(root, selected)
                if model.strip() not in _available_models(token):
                    raise ArvexError("That model is unavailable for this ChatGPT connection.")
                set_model(root, selected, model.strip())
            activate_connection(data, "chatgpt_account", selected)
        elif provider == "claude":
            selected = account or data.get("claude_profile") or "default"
            from .claude import _access_token, DEFAULT_MODEL
            _access_token(selected)
            activate_connection(data, "claude_profile", selected)
            data["claude_model"] = model.strip() if model else data.get("claude_model", DEFAULT_MODEL)
        elif provider == "claude_account":
            from .claude_account import account_status, DEFAULT_MODEL
            selected = account or data.get("claude_account") or "default"
            if not account_status(selected)["ready"]:
                raise ArvexError("Connect your Claude account in General settings first.")
            activate_connection(data, "claude_account", selected)
            data["claude_account_model"] = model.strip() if model else data.get("claude_account_model", DEFAULT_MODEL)
        elif provider == "endpoint":
            from .endpoints import endpoint_record
            selected = account or data.get("endpoint")
            if not selected:
                raise ArvexError("Choose a saved LLM connection, or connect a new one in General settings.")
            record = endpoint_record(data, selected)
            # Portable agents follow the same everyday model as the Balanced tier.
            if chosen := model or (model_tiers or {}).get("balanced"):
                record["model"] = chosen.strip()
            activate_connection(data, "endpoint", selected)
        else:
            activate_connection(data)
            if api_key is not None:
                data["credentials"]["openai_api_key"] = api_key.strip()
            if model is not None:
                data["model"] = model.strip()
        configured = dict(data.get("model_tiers", {}))
        key = connection_key(data)
        if model_tiers is not None and provider == "endpoint":
            # Servers may accept models that they do not list.
            configured[key] = model_tiers
        elif model_tiers is not None:
            available = available_models(root, settings=data)["models"]
            unavailable = sorted(set(model_tiers.values()) - set(available))
            if unavailable:
                raise ArvexError("These models are unavailable to the current connection: " + ", ".join(unavailable))
            configured[key] = model_tiers
        elif model is not None and key in configured:
            configured[key] = {**configured[key], "balanced": model.strip()}
        if configured:
            data["model_tiers"] = configured
        write_json(root / "config.json", data)
    return project_configuration(project)


def available_models(directory, *, settings=None):
    data = shared_settings(directory) if settings is None else settings
    if account := data.get("claude_account"):
        from .claude_account import account_status, MODEL_ALIASES
        if not account_status(account)["ready"]:
            raise ArvexError("Reconnect your Claude account in General settings.")
        return {"provider": "claude_account", "models": list(MODEL_ALIASES), "discovery": "runtime_aliases",
                "note": "Claude Code model aliases; access and usage limits depend on your Claude plan. No Console API discovery is used."}
    if name := data.get("endpoint"):
        from .endpoints import endpoint_key, endpoint_record, list_models
        record = endpoint_record(data, name)
        models = list_models(record, endpoint_key(data, name, record))
        return {"provider": "endpoint", "models": sorted(models if models is not None else [record["model"]]), "custom": True,
                **({"note": "This server does not list its models. Type a model ID."} if models is None else {})}
    if profile := data.get("claude_profile"):
        from .claude import _access_token
        provider, token = "claude", _access_token(profile)
        url = "https://api.anthropic.com/v1/models?limit=100"
        headers = {"Authorization": "Bearer " + token, "anthropic-version": "2026-10-21"}
    elif account := data.get("chatgpt_account"):
        from .chatgpt import _available_models, credentials
        token, _ = credentials(directory, account)
        return {"provider": "chatgpt", "models": sorted(set(_available_models(token)))}
    else:
        provider = "openai"
        token = openai_key(data)
        if not token:
            raise ArvexError("Connect an LLM in General settings or run arvex setup first.")
        url = "https://api.openai.com/v1/models"
        headers = {"Authorization": "Bearer " + token}
    models = []
    try:
        while True:
            with build_opener(NoRedirect).open(Request(url, headers=headers), timeout=20) as response:
                result = _json_response(response)
            records = result.get("data")
            if not isinstance(records, list):
                raise ArvexError("The provider returned an invalid model list.")
            models.extend(item["id"] for item in records if isinstance(item, dict) and isinstance(item.get("id"), str))
            if provider != "claude" or not result.get("has_more"):
                break
            cursor = result.get("last_id")
            if not cursor or len(models) > 10_000:
                raise ArvexError("The provider returned invalid model pagination.")
            url = "https://api.anthropic.com/v1/models?" + urlencode({"limit": 100, "after_id": cursor})
    except HTTPError as error:
        error.close()
        raise ArvexError(f"Could not list models for the current {provider} connection (HTTP {error.code}).") from None
    except (URLError, OSError, ValueError):
        raise ArvexError(f"Could not retrieve models for the current {provider} connection.") from None
    return {"provider": provider, "models": sorted(set(models))}
