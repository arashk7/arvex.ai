"""Portable agent definitions and the settings shared by both interfaces."""

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from filelock import FileLock, Timeout

from arvex_server import loop_plan
from arvex_server import agent_resources
from arvex_server.context_layout import validate_layout
from arvex_server.registry import Registry, STARTER, regular, resource_files, scaffold, valid_name, version_tuple, ID, private_directory, registry_path
from arvex_server.settings import ArvexError, DEFAULT_MODEL, write_json, write_text
from arvex_server.structured import parse_json

from .tools import AgentTool, load_tools


SCHEMA_VERSION = 2
MIN_STEPS, MAX_STEPS = 1, 100
MIN_TIMEOUT, MAX_TIMEOUT = 10, 1800
DEFAULT_STEPS = 10
INSTRUCTIONS = "instructions.md"
EDITABLE = frozenset({"instructions", "model", "max_steps", "tools", "category", "persistent_memory",
                      "timeout_seconds", "context_layout", "loop", "evaluations", "desktop_access"})
_FIELDS = frozenset({"schema_version", "id", "name", "version", "model", "max_steps", "tools",
                     "persistent_memory", "context_limit", "category", "timeout_seconds", "context_layout", "loop", "evaluations", "resources", "desktop_access"})


def validate_steps(value):
    if type(value) is not int or not MIN_STEPS <= value <= MAX_STEPS:
        raise ArvexError(f"max_steps must be an integer from {MIN_STEPS} to {MAX_STEPS}.")
    return value


def validate_instructions(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 12_000:
        raise ArvexError("instructions.md must contain between 1 and 12,000 characters.")
    return text


def validate_category(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 48 or not value.isprintable():
        raise ArvexError("Enter a category of 1–48 printable characters.")
    return value.strip()


def validate_manifest(data):
    agent_resources.validate_references(data)
    if data.get("schema_version") != SCHEMA_VERSION or type(data.get("schema_version")) is not int:
        raise ArvexError("agent.json must use schema_version 2. To migrate a 0.12.0 agent, create a new agent and copy its instructions and supported resources.")
    if data.keys() - _FIELDS:
        raise ArvexError("Unsupported agent.json fields. Configure credentials through OPENAI_API_KEY or arvex setup.")
    if not isinstance(data.get("id"), str) or not ID.fullmatch(data["id"]):
        raise ArvexError("agent.json needs a stable 32-character hexadecimal id.")
    valid_name(data.get("name"))
    version_tuple(data.get("version"))
    model = data.get("model")
    if (not isinstance(model, str) or not model.strip() or len(model) > 200 or model.startswith("sk-")
            or any(char.isspace() for char in model)):
        raise ArvexError("model must be a nonempty model ID of at most 200 characters, without spaces.")
    validate_steps(data.get("max_steps", DEFAULT_STEPS))
    validate_category(data.get("category", "General"))
    timeout = data.get("timeout_seconds", 240)
    if type(timeout) is not int or not MIN_TIMEOUT <= timeout <= MAX_TIMEOUT:
        raise ArvexError(f"timeout_seconds must be an integer from {MIN_TIMEOUT} to {MAX_TIMEOUT:,}.")
    if "context_layout" in data:
        validate_layout(data["context_layout"])
        if any(volume["kind"] not in ("history", "recall", "knowledge") for volume in data["context_layout"]["volumes"]):
            raise ArvexError("Choose Conversation, Memory recall, or Knowledge as a Context volume.")
    if "loop" in data:
        loop_plan.validate_graph(data["loop"])
    if "evaluations" in data:
        from .studio import validate_cases

        validate_cases(data["evaluations"])
    if type(data.get("persistent_memory", True)) is not bool:
        raise ArvexError("persistent_memory must be true or false.")
    if type(data.get("desktop_access", False)) is not bool:
        raise ArvexError("desktop_access must be true or false.")
    if data.get("desktop_access") and "desktop" in (data.get("tools") or {}):
        raise ArvexError("Rename the registered tool named desktop before you enable desktop control.")
    limit = data.get("context_limit", 64_000)
    if type(limit) is not int or not 16_000 <= limit <= 256_000:
        raise ArvexError("context_limit must be an integer from 16,000 to 256,000.")
    return data


def package_files(directory, data, *, subagent=False):
    validate_manifest(data)
    instructions = regular(directory / INSTRUCTIONS)
    validate_instructions(instructions.read_text(encoding="utf-8"))
    tools = load_tools(directory, data.get("tools", {}))
    delegates = {tool.agent_path for tool in tools.values() if isinstance(tool, AgentTool)}
    if subagent and delegates:
        raise ArvexError("A delegated agent cannot delegate again.")
    templates = []
    for template in sorted(delegates):
        manifest = regular(template / "agent.json")
        try:
            definition = parse_json(manifest.read_text(encoding="utf-8"))
        except (ValueError, RecursionError):
            raise ArvexError("A subagent agent.json must be valid JSON with unique keys.") from None
        if not isinstance(definition, dict):
            raise ArvexError("A subagent agent.json must contain a JSON object.")
        templates.extend([manifest, *package_files(template, definition, subagent=True)])
    layout = agent_resources.context(directory, data)
    if layout and any(volume["kind"] not in ("history", "recall", "knowledge") for volume in layout["volumes"]):
        raise ArvexError("Choose Conversation, Memory recall, or Knowledge as a Context volume.")
    loop_plan.read_graph(directory, data=data)
    agent_resources.guardrails(directory, data)
    return [instructions, *resource_files(directory / "tools"), *resource_files(directory / "knowledge"),
            *(path for folder in ("workflows", "workflow", "loops", "context", "guardrails", "skills", "plugins")
              for path in resource_files(directory / folder)), *templates]


def inspect_package(directory):
    manifest = regular(directory / "agent.json")
    try:
        data = parse_json(manifest.read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        raise ArvexError("agent.json must be valid JSON with unique keys.") from None
    if not isinstance(data, dict):
        raise ArvexError("agent.json must contain a JSON object.")
    files = [manifest, *package_files(directory, data)]
    if len(files) > 512 or sum(file.stat().st_size for file in files) > 64 * 1024 * 1024:
        raise ArvexError("A package may contain up to 512 files and 64 MiB of resources.")
    return "agent", data, files


@dataclass(frozen=True)
class Definition:
    path: Path
    data: dict
    instructions: str
    tools: dict

    @property
    def name(self):
        return self.data["name"]

    @property
    def max_steps(self):
        return self.data.get("max_steps", DEFAULT_STEPS)

    @property
    def loop_graph(self):
        return loop_plan.read_graph(self.path, data=self.data)

    @property
    def context_layout(self):
        return agent_resources.context(self.path, self.data)

    def settings(self):
        editable = {"instructions": self.instructions, "model": self.data["model"], "max_steps": self.max_steps,
                    "tools": self.data.get("tools", {}), "category": self.data.get("category", "General"),
                    "persistent_memory": self.data.get("persistent_memory", True),
                    "timeout_seconds": self.data.get("timeout_seconds", 240),
                    "desktop_access": self.data.get("desktop_access", False),
                    "context_limit": self.data.get("context_limit", 64_000),
                    "context_layout": self.context_layout, "loop": self.loop_graph,
                    "evaluations": self.data.get("evaluations", [])}
        revision = sha256(json.dumps(editable, sort_keys=True).encode()).hexdigest()
        return {"name": self.name, "version": self.data["version"], "path": str(self.path), "revision": revision, **editable}


def definition_lock(directory):
    root = private_directory(registry_path())
    locks = private_directory(root / "definition-locks")
    identifier = sha256(str(directory.resolve()).encode()).hexdigest()
    return FileLock(locks / f"{identifier}.lock", mode=0o600, timeout=5)

def _load(directory):
    _, data, files = inspect_package(directory)
    return Definition(directory, data, files[1].read_text(encoding="utf-8"), load_tools(directory, data.get("tools", {})))


def load_agent(target=None):
    if target is None or isinstance(target, Path) or "/" in target or target in (".", "..") or target.startswith("~"):
        directory = Path("." if target is None else target).expanduser().resolve()
        if not directory.is_dir():
            raise ArvexError(f"Agent directory does not exist: {directory}")
    else:
        directory = Registry().locate("agent", target)
    with definition_lock(directory):
        return _load(directory)


def create_agent(name, directory=Path("."), instructions=None, *, model=DEFAULT_MODEL,
                 category=None, max_steps=None, template=None):
    """Create a blank agent, or start from a template. Explicit settings replace the template's own."""
    from .agent_templates import expand

    valid_name(name)
    settings, starter, files = expand(template, model=model) if template is not None else ({"tools": {}}, STARTER, {})
    instructions = validate_instructions(starter if instructions is None else instructions)
    directory = Path(directory).expanduser().resolve(strict=True)
    data = {"schema_version": SCHEMA_VERSION, "id": uuid4().hex, "name": name, "version": "0.1.0",
            "model": model, "max_steps": DEFAULT_STEPS, "category": "General", **settings,
            **{key: value for key, value in (("max_steps", max_steps), ("category", category)) if value is not None},
            "resources": agent_resources.DEFAULTS}
    data["category"] = validate_category(data["category"])
    validate_manifest(data)
    scaffold(directory, {"agent.json": data, INSTRUCTIONS: instructions.rstrip() + "\n",
                        **agent_resources.scaffold_resources(), **files})
    return directory


def install_agent(directory=Path("."), *, upgrade=False, replace=False):
    directory = Path(directory).expanduser().resolve(strict=True)
    with definition_lock(directory):
        return Registry().install(directory, upgrade=upgrade, replace=replace, validator=inspect_package)


def update_settings(agent, changes, *, revision=None):
    if not isinstance(changes, dict) or changes.keys() - EDITABLE:
        raise ArvexError("The changes contain unsupported agent settings.")
    with definition_lock(agent.path):
        current = _load(agent.path)
        if current.data["id"] != agent.data["id"]:
            raise ArvexError("The agent definition changed identity. Reopen it before saving.")
        if revision is not None and revision != current.settings()["revision"]:
            raise ArvexError("Settings changed since you opened them. Reload before saving.")
        data = {**current.data, **{key: value for key, value in changes.items() if key != "instructions"}}
        instructions = validate_instructions(changes.get("instructions", current.instructions))
        for field in ("context_layout", "loop"):
            if data.get(field) is None:
                data.pop(field, None)
        validate_manifest(data)
        tools = load_tools(agent.path, data.get("tools", {}))
        updates = {}
        if "loop" in changes:
            updates["loop"] = changes["loop"] if changes["loop"] is not None else loop_plan.default_graph()
            data.pop("loop", None)
        if "context_layout" in changes:
            updates["context"] = changes["context_layout"]
            data.pop("context_layout", None)
        changed_text = instructions != current.instructions
        changed_data = data != current.data
        if changed_text:
            write_text(agent.path / INSTRUCTIONS, instructions)
        try:
            if updates:
                data = agent_resources.write_configuration(agent.path, data, updates)
            elif changed_data:
                write_json(agent.path / "agent.json", data)
        except OSError:
            if changed_text:
                write_text(agent.path / INSTRUCTIONS, current.instructions)
            raise
        return Definition(agent.path, data, instructions, tools)


def create_tool(agent, name, *, revision=None):
    """Create and register a starter tool with review required by default."""
    from arvex_server.registry import valid_name

    if not isinstance(name, str):
        raise ArvexError("Enter a tool name.")
    valid_name(name)
    settings = agent.settings()
    if revision is not None and revision != settings["revision"]:
        raise ArvexError("Settings changed since you opened them. Reload before creating a tool.")
    tools = settings["tools"]
    if name in tools:
        raise ArvexError(f"A tool named {name} is already registered.")
    folder = agent.path / "tools"
    if folder.is_symlink():
        raise ArvexError("The tools directory cannot be a symbolic link.")
    folder.mkdir(mode=0o700, exist_ok=True)
    file = folder / (name.replace("-", "_") + ".py")
    source = (Path(__file__).with_name("templates") / "tool.py.tmpl").read_text(encoding="utf-8")
    try:
        stream = file.open("x", encoding="utf-8")
    except FileExistsError:
        raise ArvexError(f"A source file for {name} already exists.") from None
    try:
        with stream:
            stream.write(source)
        spec = {"entry": f"tools/{file.name}:run", "description": "Trim the supplied text.",
                "enabled": True, "approval": "ask",
                "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                               "required": ["text"], "additionalProperties": False}}
        return update_settings(agent, {"tools": {**tools, name: spec}}, revision=settings["revision"])
    except (ArvexError, OSError, Timeout):
        file.unlink(missing_ok=True)
        raise
