"""Inspect and edit project-local agent configuration."""

import json
import sys

from filelock import FileLock, Timeout

from .agent import load_agent, validate_name
from .settings import ArvexError, config_directory, read_json, shared_settings, write_json
from .tools.file_manager import validate_file_access
from .tools.mcp_client import connected_tools


def available_skills(agent):
    """Find local Markdown skills, including NAME/SKILL.md packages."""
    root = agent.path / "skills"
    if root.is_symlink():
        raise ArvexError("The skills directory cannot be a symbolic link.")
    result = {}
    if root.is_dir():
        for path in sorted(root.iterdir()):
            if path.is_symlink():
                continue
            source = path / "SKILL.md" if path.is_dir() else path
            if source.is_file() and not source.is_symlink() and source.suffix == ".md":
                result[path.name] = source
    return result


def skill_instructions(agent):
    selected = read_json(agent.path / "agent.json").get("skills", [])
    if not isinstance(selected, list) or any(not isinstance(name, str) for name in selected):
        raise ArvexError("The agent's skills must be a list of local skill names.")
    available = available_skills(agent)
    sections = []
    for name in selected:
        if name not in available:
            raise ArvexError(f"Skill {name!r} is missing from {agent.path / 'skills'}.")
        sections.append(f"\nSkill {name}:\n" + available[name].read_text(encoding="utf-8"))
    return "".join(sections)


def configuration(agent):
    """Return agent settings and a credential-free description of effective settings."""
    data = read_json(agent.path / "agent.json")
    shared = shared_settings(agent.config_dir)
    provider, model = "openai", data["model"]
    source = "agent"
    if shared.get("claude_profile"):
        from .claude import DEFAULT_MODEL

        provider = "claude"
        model = shared.get("claude_model", DEFAULT_MODEL)
        source = "shared"
    elif account := shared.get("chatgpt_account"):
        provider, model, source = "chatgpt", None, "shared"
        try:
            saved = read_json(agent.config_dir / "chatgpt.json")
            model = saved.get("accounts", {}).get(account, {}).get("model")
        except FileNotFoundError:
            pass
    if data.get("model_source") == "agent":
        model, source = data["model"], "agent"
    access = data.get("file_access", "none")
    return {**data, "file_access": access, "skills": data.get("skills", []),
            "active_channel": data.get("active_channel", "terminal"),
            "tools": connected_tools(data),
            "mcp_servers": {
                name: {"transport": "stdio", "command": "arvex",
                       "args": ["mcp", name, "--agent", agent.name], "cwd": str(agent.path.parent),
                       "tools": (["list_directory", "read_file"] + (["write_file"] if access == "write" else [])
                                 if name == "filesystem" else ["run_command"])}
                for name in connected_tools(data)
            },
            "available_tools": ["filesystem", "terminal"],
            "available_skills": list(available_skills(agent)),
            "provider": provider, "effective_model": model, "model_source": source}


def update_configuration(agent, **changes):
    """Validate settings together, save atomically, and return a freshly loaded agent."""
    allowed = {"name", "model", "instructions", "file_access", "skills", "active_channel", "config_dir", "tools"}
    if changes.keys() - allowed:
        raise ArvexError("Unknown agent setting: " + ", ".join(sorted(changes.keys() - allowed)))
    try:
        with FileLock(agent.path / "telegram.lock", timeout=0, mode=0o600):
            path = agent.path / "agent.json"
            original = read_json(path)
            data = {**original, **changes}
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
            validate_name(data["name"])
            for key in ("model", "instructions"):
                if not isinstance(data[key], str) or not data[key].strip():
                    raise ArvexError(f"{key} must be a nonempty string.")
            validate_file_access(data.get("file_access", "none"))
            if "model" in changes:
                data["model"] = data["model"].strip()
                data["model_source"] = "agent"
            if "config_dir" in changes:
                data["config_dir"] = str(config_directory(data["config_dir"]))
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
            destination = agent.path.parent / f".{data['name']}"
            if destination != agent.path and (destination.exists() or destination.is_symlink()):
                raise ArvexError(f"{destination} already exists. Choose another agent name.")
            write_json(path, data)
            if destination != agent.path:
                try:
                    agent.path.rename(destination)
                except OSError:
                    write_json(path, original)
                    raise
    except Timeout:
        raise ArvexError("Stop the Telegram worker before changing agent settings.") from None
    return load_agent(data["name"], agent.path.parent)


def configure_command(agent, args):
    changes = {key: getattr(args, key) for key in
               ("model", "instructions", "file_access", "skills", "active_channel", "config_dir", "tools")
               if getattr(args, key) is not None}
    if args.rename is not None:
        changes["name"] = args.rename
    if changes:
        agent = update_configuration(agent, **changes)
    if args.show or args.json or changes or not sys.stdin.isatty():
        print(json.dumps(configuration(agent), ensure_ascii=False, indent=2))
        return
    fields = ["name", "model", "instructions", "file_access", "skills", "active_channel", "config_dir", "tools"]
    while True:
        data = configuration(agent)
        print(f"\nConfiguration for {agent.name} ({agent.path})")
        print(f"LLM: {data['provider']} / {data['effective_model']} ({data['model_source']})")
        print("Tools: " + (", ".join(data["tools"]) or "none"))
        for name, server in data["mcp_servers"].items():
            print(f"  {name} (MCP stdio): {', '.join(server['tools'])}")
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
        hint = {"file_access": "none/read/write; controls filesystem tools",
                "skills": "comma-separated local skill names; empty disables all",
                "tools": "comma-separated filesystem, terminal; empty disables all; terminal runs host commands",
                "active_channel": "terminal/telegram"}.get(choice, "Enter to keep current")
        value = input(f"New {choice} ({hint}): ")
        if choice in ("skills", "tools"):
            value = [name.strip() for name in value.split(",") if name.strip()]
        elif not value:
            continue
        try:
            agent = update_configuration(agent, **{choice: value})
            print("Saved.")
        except ArvexError as error:
            print(f"Error: {error}", file=sys.stderr)
