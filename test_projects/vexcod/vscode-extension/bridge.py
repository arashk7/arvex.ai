"""One Arvex turn over a private stdio event stream."""

from dataclasses import replace
from hashlib import sha256
from inspect import signature
import json
import os
from pathlib import Path
import select
import sys
import uuid

from arvex.config import load_agent
from arvex.runtime import run_agent
from arvex_server.settings import ArvexError, shared_settings
from arvex_server.registry import registry_path
from arvex_server.provider import OpenAIProvider


CHECKPOINT = "PROJECT_STATE.md"
REFERENCE_BUDGET = 11_800


def bounded_reference(path, text, budget, *, clipped=False):
    """Keep the reference valid JSON even when its text needs shortening."""
    low, high = 0, len(text)
    entry = None
    while low <= high:
        size = (low + high) // 2
        candidate = {"path": path, "text": text[:size], "truncated": clipped or size < len(text)}
        if len(json.dumps(candidate, ensure_ascii=False)) <= budget:
            entry = candidate
            low = size + 1
        else:
            high = size - 1
    return entry


def workspace_references(workspace, attachments):
    if not isinstance(attachments, list) or len(attachments) > 5 or any(
        not isinstance(item, dict) or not isinstance(item.get("path"), str)
        or not isinstance(item.get("text"), str) for item in attachments
    ):
        raise ArvexError("Attach up to five workspace excerpts with a path and text.")
    checkpoint = workspace / CHECKPOINT
    references = {}
    if not checkpoint.is_symlink() and checkpoint.is_file():
        try:
            with checkpoint.open(encoding="utf-8") as file:
                text = file.read(4_001)
        except (OSError, UnicodeError):
            text = ""
        if text.strip():
            references["project_checkpoint"] = bounded_reference(CHECKPOINT, text[:4000], 3500, clipped=len(text) > 4000)
    if attachments:
        remaining = REFERENCE_BUDGET - len(json.dumps(references, ensure_ascii=False)) - 40
        selected = []
        for index, item in enumerate(attachments):
            entry = bounded_reference(item["path"], item["text"], remaining // (len(attachments) - index) - 2)
            if entry is not None:
                selected.append(entry)
                remaining -= len(json.dumps(entry, ensure_ascii=False)) + 2
            else:
                raise ArvexError("An attached path is too long for the available context.")
        references["editor_context"] = selected
    return json.dumps(references, ensure_ascii=False) if references else None


def send(event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


def main():
    request = json.loads(sys.stdin.readline(128_000))
    agent = load_agent(Path(sys.argv[1]))
    workspace = Path(sys.argv[2]).resolve(strict=True)
    session = str(uuid.UUID(request["session"]))
    mode = request["mode"]
    if mode not in ("plan", "review"):
        raise ValueError("Choose Plan or Review edits.")
    data = {**agent.data, "id": sha256((agent.data["id"] + str(workspace) + session).encode()).hexdigest()[:32]}
    tier = request.get("tier")
    if tier:
        from arvex_server.models import MODEL_TIERS, model_tiers
        if tier not in MODEL_TIERS:
            raise ArvexError("Choose a configured model tier.")
        for directory in (workspace / ".arvex", registry_path() / "provider"):
            settings = shared_settings(directory)
            if settings.get("model_tiers"):
                data["model"] = model_tiers(directory, settings, fallback=data["model"])[tier]
                break
    elif request.get("model"):
        data["model"] = request["model"]
    instructions = agent.instructions
    tools = agent.tools
    if mode == "plan":
        instructions += "\nThe user selected Plan mode. Inspect the project and return a plan. Do not edit or execute commands."
        tools = {key: value for key, value in tools.items() if key in ("list_files", "search_text", "read_file")}
    agent = replace(agent, data=data, instructions=instructions, tools=tools)
    prompt = request["message"]
    if not isinstance(prompt, str):
        raise ArvexError("Enter a text message.")
    attachments = request.get("context", [])
    compacting = prompt.strip() == "/compact"
    if compacting and attachments:
        raise ArvexError("Send /compact without attachments.")
    references = None if compacting else workspace_references(workspace, attachments)
    if mode == "plan" and prompt.startswith("/tool "):
        raise ArvexError("Switch to Review edits to request an explicit tool call.")

    def approve(action, timeout):
        identifier = uuid.uuid4().hex
        send({"type": "approval", "id": identifier, "timeout": timeout, **action})
        if timeout <= 0 or not select.select([sys.stdin], [], [], timeout)[0]:
            return False
        reply = json.loads(sys.stdin.readline(8192) or "{}")
        return reply.get("id") == identifier and reply.get("allow") is True

    def report(event):
        if event["type"] == "run_started":
            # The portable loop runs one agent. Its Python tool processes are not subagents.
            event = {**event, "active_subagents": 0}
        send(event)

    demo = request.get("demo") is True
    provider = None
    api_key = request.get("api_key")
    if not compacting and not demo and api_key:
        if not isinstance(api_key, str) or not api_key.strip():
            raise ArvexError("Enter a valid OpenAI API key from the Vexcod command palette.")
        provider = OpenAIProvider(agent.data["model"], api_key.strip())
    elif not compacting and not demo and not os.environ.get("OPENAI_API_KEY", "").strip():
        for directory in (workspace / ".arvex", registry_path() / "provider"):
            settings = shared_settings(directory)
            if account := settings.get("chatgpt_account"):
                from arvex_server.chatgpt import credentials

                token, model = credentials(directory, account)
                provider = OpenAIProvider(agent.data["model"] if tier or request.get("model") else model, token, chatgpt=True)
                break
            if key := settings.get("credentials", {}).get("openai_api_key"):
                provider = OpenAIProvider(agent.data["model"], key)
                break
    if references and "reference_context" not in signature(run_agent).parameters:
        raise ArvexError("Update Arvex in the Python interpreter configured for Vexcod to use workspace references.")
    options = {"reference_context": references} if references else {}
    result = run_agent(agent, prompt, workspace=workspace, demo=demo, provider=provider,
                       confirm=approve, on_event=report, **options)
    return int(result.status != "completed")


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ArvexError, ImportError, OSError, TypeError, ValueError, KeyError) as error:
        send({"type": "bridge_error", "error": str(error)})
        sys.exit(1)
