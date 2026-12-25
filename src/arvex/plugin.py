"""Public JSON contract for Arvex plugin API 1."""

from typing import Any, Literal, TypedDict

API_VERSION = 1


class Request(TypedDict):
    api_version: Literal[1]
    stage: str
    settings: dict[str, Any]
    payload: dict[str, Any]
    arguments: dict[str, Any]


class GuardDecision(TypedDict):
    decision: Literal["allow", "deny", "approve"]
