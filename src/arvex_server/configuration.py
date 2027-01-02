"""Inspect and edit project-local agent configuration."""

from contextlib import ExitStack
import json
import sys

from filelock import FileLock, Timeout

from .agent import agents_directory, is_agent_directory, load_agent, prepare_agent_templates, read_instructions, validate_name
from .settings import ArvexError, config_directory, read_json, shared_settings, write_json, write_text
from .tools.file_manager import validate_file_access
from .models import MODEL_TIERS, model_tiers, selected_model, uses_custom_model
from arvex_clt.tools.permissions import validate_approval_mode
from .tools.mcp_client import validate_mcp_servers
from .tools.plugins import connected_tools, internet_access
from .skills import available_skills, skill_catalog, skill_instructions
from .channels.catalog import channel_options, disabled_channels, project_channels
from .execution import DEFAULT_CONTEXT_LIMIT
from .workflow import MAX_SUBAGENTS


def configuration(agent):
    """Return agent settings and a credential-free description of effective settings."""
    data = read_json(agent.path / "agent.json")
    shared = shared_settings(agent.config_dir)
    provider = "claude_account" if shared.get("claude_account") else "claude" if shared.get("claude_profile") else "chatgpt" if shared.get("chatgpt_account") else "endpoint" if shared.get("endpoint") else "openai"
    custom = uses_custom_model(data, shared)
    source = "agent" if custom else "shared"
    tiers = model_tiers(agent.config_dir, shared)
    model = selected_model(agent.config_dir, data, shared)
    access = data.get("file_access", "none")
    catalog = skill_catalog(agent)
    skill_ids = [entry["id"] for entry in catalog]
    return {**data, "approval_mode": data.get("approval_mode", "ask"),
            "name": agent.name, "instructions": read_instructions(agent.path, data),
            "config_dir": str(agent.config_dir), "file_access": access,
            "skills": [key for key in data.get("skills", []) if key in skill_ids],
            "active_channel": data.get("active_channel", "terminal"),
            "available_channels": channel_options(project_channels(agent.project)), "disabled_channels": disabled_channels(data),
            "internet_access": internet_access(data),
            "desktop_access": data.get("desktop_access") is True,
            "planning_enabled": data.get("planning_enabled", False),
            "subagents_enabled": data.get("subagents_enabled", True),
            "subagent_access": data.get("subagent_access", "read"),
            "max_subagents": data.get("max_subagents", 3),
            "context_limit": data.get("context_limit", DEFAULT_CONTEXT_LIMIT),
            "max_model_calls": data.get("max_model_calls", 32),
            "tools": connected_tools(data),
            "mcp_servers": data.get("mcp_servers", {}),
            "available_tools": ["filesystem", "terminal"],
            "available_skills": skill_ids, "skill_catalog": catalog,
            "provider": provider, "effective_model": model, "model_source": source,
            "model_tier": None if custom else data.get("model_tier", "balanced"), "model_tiers": tiers}


def update_configuration(agent, **changes):
    """Validate settings together, save atomically, and return a freshly loaded agent."""
    allowed = {"public_properties", "name", "model", "model_source", "model_tier", "instructions", "file_access", "approval_mode", "internet_access", "desktop_access", "skills", "active_channel", "disabled_channels", "config_dir", "tools", "mcp_servers", "planning_enabled", "subagents_enabled", "subagent_access", "max_subagents", "context_limit", "max_model_calls"}
    if changes.keys() - allowed:
        raise ArvexError("Unknown agent setting: " + ", ".join(sorted(changes.keys() - allowed)))
    if "public_properties" in changes:
        from .project_agents import validate_public_properties

        validate_public_properties(changes["public_properties"])
    name = changes.pop("name", agent.name)
    validate_name(name)
    renaming = name != agent.name
    if renaming and agent.packaged:
        raise ArvexError("Package names are stable. Create a new package to use a different name.")
    if renaming and name == "skills":
        raise ArvexError("The name skills is reserved for project skills.")
    try:
        with ExitStack() as locks:
            root = agents_directory(agent.project, create=True)
            locks.enter_context(agent.definition_lock())
            if renaming:
                from .workflow import WorkflowStore, ACTIVE
                if any(task["status"] in ACTIVE for task in WorkflowStore(agent).tasks()):
                    raise ArvexError("Finish or cancel this agent's subagents before renaming it.")
                try:
                    locks.enter_context(agent.chat_lock(timeout=0))
                except Timeout:
                    raise ArvexError("Wait for the current chat turn to finish before renaming this agent.") from None
                destination = root / name
                if (destination.exists() or destination.is_symlink()
                        or is_agent_directory(agent.project / f".{name}")):
                    raise ArvexError(f"An agent named {name} already exists. Choose another name.")
            agent.check_identity()
            if renaming or changes.keys() - {"disabled_channels", "skills"}:
                locks.enter_context(FileLock(agent.state_dir / "telegram.lock", timeout=0, mode=0o600))
            agent = load_agent(agent.name, agent.project)
            path = agent.path / "agent.json"
            original = read_json(path)
            data = {**original, **changes}
            instructions = changes.get("instructions", agent.instructions)
            if "instructions" in changes:
                data.pop("instructions", None)
            if "tools" in changes:
                selected = changes["tools"]
                if (not isinstance(selected, list) or any(not isinstance(name, str) or name not in
                                                        ("filesystem", "terminal") for name in selected)):
                    raise ArvexError("Choose tools from: filesystem, terminal.")
                if "file_access" in changes and ((changes["file_access"] != "none") != ("filesystem" in selected)):
                    raise ArvexError("The tools selection conflicts with file_access.")
                data.pop("tools", None)
                previous_access = original.get("file_access", "none")
                data["file_access"] = (changes.get("file_access") or
                                       (previous_access if previous_access != "none" else "read")) \
                    if "filesystem" in selected else "none"
                data["terminal_access"] = "terminal" in selected
            for key, value in (("model", data["model"]), ("instructions", instructions)):
                if not isinstance(value, str) or not value.strip():
                    raise ArvexError(f"{key} must be a nonempty string.")
            validate_file_access(data.get("file_access", "none"))
            validate_approval_mode(data.get("approval_mode", "ask"))
            for flag in ("planning_enabled", "subagents_enabled", "internet_access", "desktop_access"):
                if flag in changes and not isinstance(changes[flag], bool):
                    raise ArvexError(flag + " must be a boolean.")
            if "subagent_access" in changes:
                validate_file_access(changes["subagent_access"])
            if "max_subagents" in changes and (type(changes["max_subagents"]) is not int or not 1 <= changes["max_subagents"] <= MAX_SUBAGENTS):
                raise ArvexError(f"max_subagents must be between 1 and {MAX_SUBAGENTS}.")
            for key, low, high in (("context_limit", 16_000, 256_000), ("max_model_calls", 1, 32)):
                if key in changes and (type(changes[key]) is not int or not low <= changes[key] <= high):
                    raise ArvexError(f"{key} must be an integer between {low:,} and {high:,}.")
            if "model" in changes:
                data["model"] = data["model"].strip()
                data["model_source"] = "agent"
                data.pop("model_tier", None)
            if "model_source" in changes:
                if changes["model_source"] not in ("shared", "agent"):
                    raise ArvexError("model_source must be shared or agent.")
                data["model_source"] = changes["model_source"]
                if changes["model_source"] == "agent":
                    data.pop("model_tier", None)
                else:
                    data.setdefault("model_tier", "balanced")
            if "model_tier" in changes:
                if changes["model_tier"] not in MODEL_TIERS or "model" in changes or changes.get("model_source") == "agent":
                    raise ArvexError("Choose fast, balanced, or advanced as model_tier, without a custom model.")
                data["model_tier"] = changes["model_tier"]
                data["model_source"] = "shared"
            if "config_dir" in changes:
                directory = config_directory(data["config_dir"])
                if directory == config_directory(agent.project / ".arvex"):
                    data.pop("config_dir")
                else:
                    data["config_dir"] = str(directory)
            if "mcp_servers" in changes:
                validate_mcp_servers(data["mcp_servers"])
            if "skills" in changes:
                selected = data["skills"]
                available = available_skills(agent)
                if (not isinstance(selected, list) or any(not isinstance(name, str) or name not in available
                                                         for name in selected)):
                    raise ArvexError("Choose skills from: " + (", ".join(available) or "none installed"))
                data["skills"] = list(dict.fromkeys(selected))
            if "active_channel" in changes:
                from .channels.telegram import is_paired

                active = data["active_channel"]
                if active not in ("terminal", "telegram"):
                    raise ArvexError("Choose terminal or telegram for active_channel.")
                if active == "telegram" and not is_paired(data.get("channels", {}).get("telegram")):
                    raise ArvexError("First pair Telegram with arvex channel add telegram --agent " + agent.name)
            if "disabled_channels" in changes:
                data["disabled_channels"] = disabled_channels(data)
            if renaming:
                prepare_agent_templates(agent.path, agent.instructions)
                data.pop("name", None)
            instruction_path = agent.path / ("instructions.md" if agent.packaged else "instruction.md")
            previous = None
            if "instructions" in changes:
                if instruction_path.exists():
                    previous = instruction_path.read_text(encoding="utf-8")
                write_text(instruction_path, instructions.rstrip() + "\n")
            try:
                write_json(path, data)
                if renaming:
                    agent.path.rename(destination)
            except OSError:
                if "instructions" in changes:
                    if previous is None:
                        instruction_path.unlink(missing_ok=True)
                    else:
                        write_text(instruction_path, previous)
                if renaming:
                    write_json(path, original)
                raise
    except Timeout:
        raise ArvexError("Stop the Telegram worker before changing agent settings.") from None
    return load_agent(name, agent.project)


def configure_command(agent, args):
    changes = {key: getattr(args, key) for key in
               ("model", "model_tier", "instructions", "file_access", "approval_mode", "internet_access", "desktop_access", "skills", "active_channel", "config_dir", "tools", "planning_enabled", "subagents_enabled", "subagent_access", "max_subagents")
               if getattr(args, key, None) is not None}
    if args.rename is not None:
        changes["name"] = args.rename
    if changes:
        agent = update_configuration(agent, **changes)
    if args.show or args.json or changes or not sys.stdin.isatty():
        print(json.dumps(configuration(agent), ensure_ascii=False, indent=2))
        return
    fields = ["name", "model_tier", "model", "instructions", "file_access", "approval_mode", "skills", "active_channel", "config_dir", "tools", "planning_enabled", "subagents_enabled", "subagent_access", "max_subagents", "internet_access", "desktop_access"]
    while True:
        data = configuration(agent)
        print(f"\nConfiguration for {agent.name} ({agent.path})")
        print(f"LLM: {data['provider']} / {data['effective_model']} ({data['model_source']})")
        print("Tools: " + (", ".join(data["tools"]) or "none"))
        print("External MCP services: " + (", ".join(data["mcp_servers"]) or "none"))
        print("Available skills: " + (", ".join(data["available_skills"]) or "none installed"))
        for index, key in enumerate(fields, 1):
            print(f"  {index}. {key}: {data.get(key)}")
        choice = input("Edit a setting (number or name), or Enter to finish: ").strip()
        if not choice:
            return
        if choice.isdigit() and 1 <= int(choice) <= len(fields):
            choice = fields[int(choice) - 1]
        if choice not in fields:
            print("Choose one of the listed settings.")
            continue
        hint = {"model_tier": "fast/balanced/advanced; balanced is the default",
                "file_access": "none/read/write; controls filesystem tools",
                "approval_mode": "ask/always; hazardous terminal commands always require approval",
                "internet_access": "true/false; enable internet tools and request sandbox networking within local policy",
                "desktop_access": "true/false; let the agent ask to use your desktop through Vexpilot during a chat",
                "skills": "comma-separated local skill names; empty disables all",
                "tools": "comma-separated filesystem, terminal; empty disables all; terminal runs host commands",
                "active_channel": "terminal/telegram"}.get(choice, "Enter to keep current")
        value = input(f"New {choice} ({hint}): ")
        if choice in ("skills", "tools"):
            value = [name.strip() for name in value.split(",") if name.strip()]
        elif choice in ("planning_enabled", "subagents_enabled", "internet_access", "desktop_access") and value.lower() in ("true", "false"):
            value = value.lower() == "true"
        elif choice == "max_subagents" and value.isdigit():
            value = int(value)
        elif not value:
            continue
        try:
            agent = update_configuration(agent, **{choice: value})
            print("Saved.")
        except ArvexError as error:
            print(f"Error: {error}", file=sys.stderr)
