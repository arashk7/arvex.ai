"""Portable package manifests and a user-private, atomically published registry."""

import ast
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from shutil import copyfile, rmtree
import stat
from tempfile import TemporaryDirectory
from threading import Lock
import tomllib
from uuid import uuid4
import zipfile

from filelock import FileLock

from .settings import ArvexError, DEFAULT_MODEL, read_json, write_json, write_text


API_VERSION = 1
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}")
ID = re.compile(r"[a-f0-9]{32}")
VERSION = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")
ENTRY = re.compile(r"([A-Za-z][A-Za-z0-9_.]*):([A-Za-z][A-Za-z0-9_]*)")
PERMISSIONS = ("filesystem", "network", "subprocess", "external_actions")
CAPABILITIES = ("before_run", "input", "harness", "context", "retrieve", "rerank", "route", "tool_action", "tool",
                "output", "after_run", "observe", "evaluate", "workflow_node")
RESOURCES = ("knowledge", "workflows", "workflow", "loops", "context", "guardrails", "evals", "skills", "components", "plugins", "tools")
MAX_FILE = 16 * 1024 * 1024
STARTER = "# Instructions\n\n## Goal\n\nDescribe what this agent should accomplish.\n\n## Constraints\n\nState the boundaries it must follow.\n\n## Completion criteria\n\nDescribe how to verify the result.\n"


def registry_path():
    configured = os.environ.get("ARVEX_REGISTRY")
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return (Path(configured).expanduser() if configured else base / "arvex").absolute()


def private_directory(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ArvexError(f"Arvex storage must be an owned directory with mode 0700: {path}")
    return path


def valid_name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ArvexError("Use a name with 1–48 letters, digits, hyphens, or underscores.")
    return value


def version_tuple(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ArvexError("Use a version in MAJOR.MINOR.PATCH form.")
    return tuple(map(int, value.split(".")))


def manifest_kind(directory):
    found = [kind for kind in ("agent", "plugin") if (directory / f"{kind}.json").exists()
             or (directory / f"{kind}.json").is_symlink()]
    if len(found) > 1:
        raise ArvexError("Ambiguous package. The directory contains both agent.json and plugin.json.")
    if not found:
        raise ArvexError("Missing manifest. Create an agent or plugin in this directory first.")
    return found[0]


def regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        raise ArvexError(f"Missing package file: {path.name}") from None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > MAX_FILE:
        raise ArvexError(f"Package file must be a regular file of at most 16 MiB: {path.name}")
    return path


def resource_files(root):
    if not root.exists() and not root.is_symlink():
        return []
    if root.is_symlink() or not root.is_dir():
        raise ArvexError(f"Package resource must be a directory: {root.name}")
    result = []
    for directory, subdirectories, files in os.walk(root, followlinks=False):
        subdirectories[:] = sorted(name for name in subdirectories if name != "__pycache__" and not name.startswith("."))
        for name in subdirectories:
            if (Path(directory) / name).is_symlink():
                raise ArvexError(f"Package resources cannot contain symbolic links: {name}")
        for name in sorted(files):
            if not name.startswith(".") and not name.endswith((".pyc", ".pyo")):
                result.append(regular(Path(directory) / name))
    return result


def validate_agent(data):
    from .agent_resources import validate_references

    validate_references(data)
    plugins = data.get("plugins")
    if type(data.get("schema_version")) is not int or data["schema_version"] != API_VERSION:
        raise ArvexError(f"Incompatible agent schema version. Expected {API_VERSION}.")
    if not isinstance(data.get("id"), str) or not ID.fullmatch(data["id"]):
        raise ArvexError("agent.json needs a stable 32-character hexadecimal ID.")
    valid_name(data.get("name"))
    version_tuple(data.get("version"))
    model = data.get("model")
    if not isinstance(model, str) or not model.strip() or len(model) > 200:
        raise ArvexError("Specify the model in agent.json.")
    for field, low, high in (("max_model_calls", 1, 32), ("context_limit", 16_000, 256_000), ("timeout_seconds", 10, 240)):
        value = data.get(field)
        if type(value) is not int or not low <= value <= high:
            raise ArvexError(f"{field} must be an integer between {low:,} and {high:,}.")
    if type(data.get("persistent_memory", True)) is not bool:
        raise ArvexError("persistent_memory must be a boolean.")
    secrets = data.get("secret_refs", {})
    if (not isinstance(secrets, dict) or set(secrets) - {"openai_api_key"} or any(
            not isinstance(value, str) or not re.fullmatch(r"env:[A-Za-z_][A-Za-z0-9_]{0,127}", value)
            for value in secrets.values())):
        raise ArvexError("Secret references use env:NAME; OpenAI API keys use the openai_api_key entry.")
    if (not isinstance(plugins, dict) or len(plugins) > 16 or any(
            not isinstance(item, dict) or set(item) - {"version", "settings"}
            or not isinstance(item.get("settings", {}), dict) for item in plugins.values())):
        raise ArvexError("plugins must map up to 16 installed names to a version and settings object.")
    for name, item in plugins.items():
        valid_name(name)
        version_tuple(item.get("version"))
    if "max_cost_usd" in data or "pricing" in data:
        pricing = data.get("pricing")
        limit = data.get("max_cost_usd", 1000)
        if (type(limit) not in (int, float) or not 0 < limit <= 1000 or not isinstance(pricing, dict) or
                any(type(pricing.get(field)) not in (int, float) or not 0 <= pricing[field] <= 10000
                    for field in ("input_per_million", "output_per_million"))):
            raise ArvexError("A cost limit requires max_cost_usd and explicit input/output pricing per million tokens.")
    return data


def plugin_files(directory, data):
    if type(data.get("api_version")) is not int or data["api_version"] != API_VERSION:
        raise ArvexError(f"Incompatible plugin API version. Expected {API_VERSION}.")
    if data.get("id") != data.get("name"):
        raise ArvexError("plugin.json id and name must match.")
    capabilities, entries = data.get("capabilities"), data.get("entry_points")
    if (not isinstance(capabilities, list) or not capabilities or len(capabilities) > len(CAPABILITIES)
            or any(not isinstance(value, str) or value not in CAPABILITIES for value in capabilities)
            or len(set(capabilities)) != len(capabilities) or not isinstance(entries, dict) or set(entries) != set(capabilities)):
        raise ArvexError("Declare one supported entry point for each plugin capability.")
    for reference in entries.values():
        match = ENTRY.fullmatch(reference) if isinstance(reference, str) else None
        if match is None or any(not part.isidentifier() for part in match[1].split(".")):
            raise ArvexError("Plugin entry points use package.module:function syntax.")
        module = directory / "src" / Path(*match[1].split("."))
        source = regular(module.with_suffix(".py") if module.with_suffix(".py").exists() else module / "__init__.py")
        try:
            parsed = ast.parse(source.read_bytes(), filename=source.name)
        except (SyntaxError, ValueError):
            raise ArvexError(f"Invalid Python source for entry point {reference}.") from None
        if not any(isinstance(node, ast.FunctionDef) and node.name == match[2] for node in parsed.body):
            raise ArvexError(f"Plugin entry point {reference} must name a top-level synchronous function.")
    permissions = data.get("permissions")
    if not isinstance(permissions, dict) or set(permissions) != set(PERMISSIONS) or any(type(value) is not bool for value in permissions.values()):
        raise ArvexError("Declare filesystem, network, subprocess, and external_actions permissions as booleans.")
    dependencies = data.get("dependencies")
    if not isinstance(dependencies, list) or len(dependencies) > 16:
        raise ArvexError("Declare dependencies as a list of bundled pure-Python wheel filenames.")
    wheels = []
    for filename in dependencies:
        if not isinstance(filename, str) or not re.fullmatch(r"[A-Za-z0-9_.+-]+-none-any\.whl", filename):
            raise ArvexError("Plugin dependencies must be bundled pure-Python wheels in vendor/.")
        wheel = regular(directory / "vendor" / filename)
        try:
            with zipfile.ZipFile(wheel) as archive:
                if sum(member.file_size for member in archive.infolist()) > MAX_FILE:
                    raise ArvexError(f"Plugin wheel exceeds the expanded size limit: {filename}")
        except zipfile.BadZipFile:
            raise ArvexError(f"Invalid plugin wheel: {filename}") from None
        wheels.append(wheel)
    if (directory / "src").is_symlink() or (directory / "vendor").is_symlink():
        raise ArvexError("Plugin source and dependency directories cannot be symbolic links.")
    tools = data.get("tools", {})
    if "tool" in capabilities and (not isinstance(tools, dict) or not tools or len(tools) > 16):
        raise ArvexError("A tool plugin must declare 1–16 tools in plugin.json.")
    if not isinstance(tools, dict):
        raise ArvexError("Plugin tools must be an object.")
    for name, spec in tools.items():
        valid_name(name)
        if not isinstance(spec, dict) or not isinstance(spec.get("description"), str) or not isinstance(spec.get("inputSchema"), dict):
            raise ArvexError(f"Tool {name} needs a description and inputSchema.")
    if "workflow_node" in capabilities:
        from arvex.workflow_definition import validate_plugin_nodes

        validate_plugin_nodes(data.get("workflow_nodes"))
    project = regular(directory / "pyproject.toml")
    try:
        metadata = tomllib.loads(project.read_text(encoding="utf-8")).get("project", {})
    except (ValueError, UnicodeError):
        raise ArvexError("Plugin pyproject.toml must contain valid UTF-8 TOML.") from None
    if not isinstance(metadata, dict) or metadata.get("version") != data["version"]:
        raise ArvexError("The version in pyproject.toml must match plugin.json.")
    return [project, *resource_files(directory / "src"), *wheels,
            *([regular(directory / "example-config.json")] if (directory / "example-config.json").exists() else [])]


def package(directory, expected=None):
    kind = manifest_kind(directory)
    if expected and kind != expected:
        raise ArvexError(f"Expected a {expected} package here.")
    manifest = regular(directory / f"{kind}.json")
    data = read_json(manifest)
    valid_name(data.get("name"))
    version_tuple(data.get("version"))
    if kind == "agent":
        from .studio import component_entries, component_path, validate_arguments, validate_source
        from .agent_resources import context, guardrails
        from .loop_plan import read_graph as read_loop

        validate_agent(data)
        validate_arguments(data.get("arguments", {}))
        context(directory, data)
        guardrails(directory, data)
        read_loop(directory, data=data)
        for component in component_entries(directory, data):
            validate_source(regular(component_path(directory, component["id"])).read_text(encoding="utf-8"))
        instructions = regular(directory / "instructions.md")
        if not instructions.read_text(encoding="utf-8").strip():
            raise ArvexError("instructions.md must contain instructions.")
        resources = [instructions, *(file for folder in RESOURCES for file in resource_files(directory / folder))]
        if (directory / "workflows" / "default.json").exists():
            from .agent_graph import migrate_graph, validate_graph
            validate_graph(migrate_graph(read_json(directory / "workflows" / "default.json")))
    else:
        resources = plugin_files(directory, data)
    files = [manifest, *resources]
    if len(files) > 512 or sum(file.stat().st_size for file in files) > 64 * 1024 * 1024:
        raise ArvexError("A package may contain up to 512 files and 64 MiB of resources.")
    return kind, data, files


def scaffold_agent(directory, name, instructions=STARTER):
    from .agent_resources import DEFAULTS, scaffold_resources

    directory = Path(directory).expanduser().resolve(strict=True)
    valid_name(name)
    if not instructions.strip() or len(instructions.encode()) > MAX_FILE:
        raise ArvexError("Provide nonempty agent instructions of at most 16 MiB.")
    data = {"schema_version": API_VERSION, "id": uuid4().hex, "name": name, "version": "0.1.0",
            "model": DEFAULT_MODEL, "model_source": "agent", "max_model_calls": 16,
            "context_limit": 64_000, "timeout_seconds": 240, "persistent_memory": True,
            "file_access": "none", "approval_mode": "ask", "subagents_enabled": False, "plugins": {}, "resources": DEFAULTS}
    scaffold(directory, {"instructions.md": instructions.rstrip() + "\n", "agent.json": data, **scaffold_resources()})
    return directory


def scaffold_plugin(directory, name):
    directory = Path(directory).expanduser().resolve(strict=True)
    valid_name(name)
    module = "arvex_" + name.replace("-", "_").lower()
    manifest = {"id": name, "name": name, "version": "0.1.0", "api_version": API_VERSION,
                "capabilities": ["tool"], "entry_points": {"tool": f"{module}:call"}, "dependencies": [],
                "permissions": dict.fromkeys(PERMISSIONS, False),
                "tools": {"rank": {"description": "Rank supplied source titles by the number of matching query words.",
                    "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}, "sources": {
                        "type": "array", "maxItems": 50, "items": {"type": "string"}}},
                        "required": ["query", "sources"], "additionalProperties": False}}}}
    scaffold(directory, {"plugin.json": manifest, "example-config.json": {"limit": 5},
        f"src/{module}/__init__.py": '''"""Rank caller-supplied source titles without host access."""
import re
from arvex.plugin import Request


def call(request: Request):
    arguments = request["payload"]["arguments"]
    words = set(re.findall(r"\\w+", arguments["query"].lower()))
    ranked = sorted(arguments["sources"], key=lambda title: -len(words & set(re.findall(r"\\w+", title.lower()))))
    cap = min(50, max(1, int(request["settings"].get("limit", 5))))
    return ranked[:cap]
''', "pyproject.toml": f'[build-system]\nrequires = ["setuptools>=68"]\nbuild-backend = "setuptools.build_meta"\n\n'
        f'[project]\nname = "{name.replace("_", "-")}"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n\n'
        '[tool.setuptools.packages.find]\nwhere = ["src"]\n'})
    return directory


def scaffold(directory, files):
    with FileLock(directory / ".arvex-scaffold.lock", mode=0o600):
        reserved = ["agent.json", "plugin.json", *files]
        for relative in dict.fromkeys(reserved):
            path = directory / relative
            if path.exists() or path.is_symlink() or any(parent.is_symlink() for parent in path.parents if parent != directory):
                raise ArvexError(f"Refusing to overwrite {relative}.")
        written = []
        try:
            for relative, value in files.items():
                path = directory / relative
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with path.open("x", encoding="utf-8") as stream:
                    written.append(path)
                    stream.write(json.dumps(value, indent=2) + "\n" if isinstance(value, dict) else value)
        except BaseException:
            for path in reversed(written):
                path.unlink()
            raise


class Registry:
    def __init__(self, path=None):
        self.path = registry_path() if path is None else Path(path)

    def entries(self):
        try:
            path = self.path / "registry.json"
            if path.is_symlink():
                raise ArvexError("The registry index cannot be a symbolic link.")
            return read_json(path)
        except FileNotFoundError:
            return {"agent": {}, "plugin": {}}

    def locate(self, kind, name, version=None):
        valid_name(name)
        entry = self.entries()[kind].get(name)
        if not entry:
            raise ArvexError(f"No installed {kind} named {name}.")
        version = version or entry["active"]
        version_tuple(version)
        generation = entry["versions"].get(version)
        if not generation or not ID.fullmatch(generation):
            raise ArvexError(f"No installed version {version} of {kind} {name}.")
        path = self.path / "packages" / kind / name / generation
        if path.is_symlink() or not path.is_dir():
            raise ArvexError(f"Installed {kind} {name} is missing from the registry.")
        return path

    def _check_plugin_dependencies(self, data):
        for name, binding in data.get("plugins", {}).items():
            dependency = self.locate("plugin", name, binding["version"])
            _, manifest, _ = package(dependency, expected="plugin")
            check_activation(manifest)

    def activate_agent_version(self, name, version, validator):
        valid_name(name)
        version_tuple(version)
        private_directory(self.path)
        with FileLock(self.path / "registry.lock", mode=0o600):
            registry = self.entries()
            path = self.locate("agent", name, version)
            _, manifest, _ = validator(path)
            entry = registry["agent"][name]
            if (manifest["name"], manifest["version"], manifest["id"]) != (name, version, entry["id"]):
                raise ArvexError("The installed definition no longer matches its registry record.")
            self._check_plugin_dependencies(manifest)
            entry["active"] = version
            write_json(self.path / "registry.json", registry)

    def install(self, directory, *, upgrade=False, replace=False, validator=None):
        kind, data, files = (validator or package)(directory)
        name, version = data["name"], data["version"]
        private_directory(self.path)
        with FileLock(self.path / "registry.lock", mode=0o600):
            registry = self.entries()
            existing = registry[kind].get(name)
            if existing:
                if kind == "agent" and existing["id"] != data["id"]:
                    raise ArvexError(f"Installed agent {name} has a different stable ID. Rename the source package.")
                if version == existing["active"] and not replace:
                    raise ArvexError(f"{name} {version} is already installed. Use --replace to replace that version.")
                if version != existing["active"] and not upgrade and not replace:
                    raise ArvexError(f"{name} is already installed. Use --upgrade for a newer version or --replace.")
                if upgrade and version_tuple(version) <= version_tuple(existing["active"]):
                    raise ArvexError("--upgrade requires a higher package version.")
            if kind == "agent" and any(item["id"] == data["id"] for key, item in registry[kind].items() if key != name):
                raise ArvexError("This agent ID is already registered under another name.")
            staging = private_directory(self.path / "staging")
            with TemporaryDirectory(dir=staging) as temporary:
                candidate = Path(temporary) / "definition"
                candidate.mkdir(mode=0o700)
                for file in files:
                    destination = candidate / file.relative_to(directory)
                    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    copyfile(file, destination)
                    destination.chmod(0o600)
                _, confirmed, _ = validator(candidate) if validator else package(candidate, expected=kind)
                if confirmed != data:
                    raise ArvexError("The source manifest changed during installation. Try again.")
                if kind == "agent":
                    self._check_plugin_dependencies(confirmed)
                target = self.path / "packages" / kind / name / uuid4().hex
                private_directory(target.parent)
                candidate.rename(target)
                entry = existing or {"id": data["id"], "versions": {}}
                entry["active"] = version
                entry["versions"][version] = target.name
                registry[kind][name] = entry
                try:
                    write_json(self.path / "registry.json", registry)
                except OSError:
                    rmtree(target)
                    raise
        return kind, name, version


def check_activation(data):
    if any(data["permissions"].values()):
        raise ArvexError("This plugin requests ambient permissions. The isolated worker supports data-only plugins.")


def set_plugin(agent, name, *, version=None, settings=None, enabled):
    if not agent.packaged:
        raise ArvexError("Plugin activation requires an agent with a versioned agent.json manifest.")
    valid_name(name)
    if enabled:
        path = Registry().locate("plugin", name, version)
        _, plugin, _ = package(path, expected="plugin")
        check_activation(plugin)
        if settings is not None and not isinstance(settings, dict):
            raise ArvexError("Plugin settings must be a JSON object.")
    with agent.definition_lock():
        agent.check_identity()
        path = agent.path / "agent.json"
        data = read_json(path)
        active = data["plugins"]
        if enabled:
            active[name] = {"version": plugin["version"], "settings": settings if settings is not None else active.get(name, {}).get("settings", {})}
        else:
            active.pop(name, None)
        write_json(path, validate_agent(data))
    return active


_ephemeral = None
_ephemeral_lock = Lock()


def runtime_directory(directory, identifier, *, persistent):
    global _ephemeral
    root = registry_path()
    installed = root / "packages" / "agent"
    if installed in directory.parents:
        workspace = "installed"
    else:
        workspace = sha256(os.fsencode(directory)).hexdigest()[:32]
    if persistent:
        return private_directory(root) / "runtime" / workspace / identifier
    with _ephemeral_lock:
        if _ephemeral is None:
            _ephemeral = TemporaryDirectory(prefix="arvex-volatile-")
        return Path(_ephemeral.name) / workspace / identifier
