"""Three shared model tiers, scoped to the current provider connection."""

from hashlib import sha256
import os

from .settings import CONNECTIONS, ArvexError, shared_settings


MODEL_TIERS = ("fast", "balanced", "advanced")


def openai_key(data):
    return (os.environ.get("OPENAI_API_KEY", "").strip()
            or data.get("credentials", {}).get("openai_api_key", "").strip())


def connection_key(data):
    if account := data.get("claude_account"):
        return "claude_account:" + account
    if profile := data.get("claude_profile"):
        return "claude:" + profile
    if account := data.get("chatgpt_account"):
        return "chatgpt:" + account
    if name := data.get("endpoint"):
        return "endpoint:" + name
    # Token changes must not silently reuse another connection's assignments.
    return "openai:" + sha256(openai_key(data).encode()).hexdigest()[:16]


def validate_model_tiers(tiers):
    if (not isinstance(tiers, dict) or set(tiers) != set(MODEL_TIERS)
            or any(not isinstance(value, str) or not value.strip() for value in tiers.values())):
        raise ArvexError("Choose a model for each tier: fast, balanced, advanced.")
    return {tier: tiers[tier].strip() for tier in MODEL_TIERS}


def default_model(directory, data=None):
    data = shared_settings(directory) if data is None else data
    if data.get("claude_account"):
        from .claude_account import DEFAULT_MODEL
        return data.get("claude_account_model", DEFAULT_MODEL)
    if data.get("claude_profile"):
        from .claude import DEFAULT_MODEL
        return data.get("claude_model", DEFAULT_MODEL)
    if account := data.get("chatgpt_account"):
        from .chatgpt import account_record
        return account_record(directory, account).get("model")
    if name := data.get("endpoint"):
        from .endpoints import endpoint_record
        return endpoint_record(data, name)["model"]
    return data["model"]


def model_tiers(directory, data=None, *, fallback=None):
    data = shared_settings(directory) if data is None else data
    connections = data.get("model_tiers", {})
    if not isinstance(connections, dict):
        raise ArvexError("Shared model_tiers must contain assignments for each connection.")
    configured = connections.get(connection_key(data))
    if configured is not None:
        return validate_model_tiers(configured)
    # Existing connections retain their default until the user assigns all three tiers.
    fallback = default_model(directory, data) if fallback is None else fallback
    return dict.fromkeys(MODEL_TIERS, fallback)


def uses_custom_model(agent_data, data):
    if "model_tier" in agent_data:
        return False
    return agent_data.get("model_source") == "agent" or (
        "model_source" not in agent_data and not any(data.get(key) for key in CONNECTIONS))


def selected_model(directory, agent_data, data=None, *, fallback=None):
    data = shared_settings(directory) if data is None else data
    if uses_custom_model(agent_data, data):
        return agent_data["model"]
    tier = agent_data.get("model_tier", "balanced")
    if tier not in MODEL_TIERS:
        raise ArvexError("Choose a model tier: fast, balanced, advanced.")
    return model_tiers(directory, data, fallback=fallback)[tier]
