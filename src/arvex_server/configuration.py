"""Inspect and edit project-local agent configuration."""

from contextlib import ExitStack
import json
import sys

from filelock import FileLock, Timeout

from .agent import agents_directory, is_agent_directory, load_agent, prepare_agent_templates, read_instructions, validate_name
from .settings import ArvexError, config_directory, read_json, shared_settings, write_json, write_text
from .tools.file_manager import validate_file_access
from arvex_clt.tools.permissions import validate_approval_mode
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
    template = agent.path / "skill.md"
    if template.is_file() and not template.is_symlink():
        result["skill.md"] = template
    return dict(sorted(result.items()))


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
    elif provider == "openai" and data.get("model_source") == "shared":
        model, source = shared["model"], "shared"
    access = data.get("file_access", "none")
    return {**data, "approval_mode": data.get("approval_mode", "ask"),
            "name": agent.name, "instructions": read_instructions(agent.path, data),
            "config_dir": str(agent.config_dir), "file_access": access, "skills": data.get("skills", []),
            "active_channel": data.get("active_channel", "terminal"),
            "tools": connected_tools(data),
            "mcp_servers": {
                name: {"transport": "stdio", "command": "arvex",
                       "args": ["mcp", name, "--agent", agent.name], "cwd": str(agent.project),
                       "tools": (["list_directory", "read_file"] + (["write_file", "edit_file", "delete_file", "create_directory"] if access == "write" else [])
                                 if name == "filesystem" else ["run_command"])}
                for name in connected_tools(data)
            },
            "available_tools": ["filesystem", "terminal"],
            "available_skills": list(available_skills(agent)),
            "provider": provider, "effective_model": model, "model_source": source}


def update_configuration(agent, **changes):
    """Validate settings together, save atomically, and return a freshly loaded agent."""
    allowed = {"name", "model", "instructions", "file_access", "approval_mode", "skills", "active_channel", "config_dir", "tools"}
    if changes.keys() - allowed:
        raise ArvexError("Unknown agent setting: " + ", ".join(sorted(changes.keys() - allowed)))
    name = changes.pop("name", agent.name)
    validate_name(name)
    renaming = name != agent.name
    try:
        with ExitStack() as locks:
            root = agents_directory(agent.project, create=True)
            locks.enter_context(FileLock(root / ".lock", mode=0o600))
            if renaming:
                try:
                    locks.enter_context(agent.chat_lock(timeout=0))
                except Timeout:
                    raise ArvexError("Wait for the current chat turn to finish before renaming this agent.") from None
                destination = root / name
                if (destination.exists() or destination.is_symlink()
                        or is_agent_directory(agent.project / f".{name}")):
                    raise ArvexError(f"An agent named {name} already exists. Choose another name.")
            agent.check_identity()
            locks.enter_context(FileLock(agent.path / "telegram.lock", timeout=0, mode=0o600))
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
            if "model" in changes:
                data["model"] = data["model"].strip()
                data["model_source"] = "agent"
            if "config_dir" in changes:
                directory = config_directory(data["config_dir"])
                if directory == config_directory(agent.project / ".arvex"):
                    data.pop("config_dir")
                else:
                    data["config_dir"] = str(directory)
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
            if renaming:
                prepare_agent_templates(agent.path, agent.instructions)
                data.pop("name", None)
            instruction_path = agent.path / "instruction.md"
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
               ("model", "instructions", "file_access", "approval_mode", "skills", "active_channel", "config_dir", "tools")
               if getattr(args, key) is not None}
    if args.rename is not None:
        changes["name"] = args.rename
    if changes:
        agent = update_configuration(agent, **changes)
    if args.show or args.json or changes or not sys.stdin.isatty():
        print(json.dumps(configuration(agent), ensure_ascii=False, indent=2))
        return
    fields = ["name", "model", "instructions", "file_access", "approval_mode", "skills", "active_channel", "config_dir", "tools"]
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
                "approval_mode": "ask/always; hazardous terminal commands always require approval",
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
