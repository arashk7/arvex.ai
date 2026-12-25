"""Discover reusable definitions and keep deployments separate from their source."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from filelock import FileLock

from .registry import Registry, private_directory, regular, runtime_directory, validate_agent, valid_name
from .settings import ArvexError, read_json, shared_settings, write_json
from .studio import argument_values, validate_arguments


def _index(project):
    root = project / ".arvex"
    path = root / "project-agents.json"
    if root.is_symlink() or path.is_symlink():
        raise ArvexError("Project agent settings cannot be symbolic links.")
    return path


def instances(project):
    try:
        return read_json(_index(project)).get("agents", {})
    except FileNotFoundError:
        return {}


def _folders_file():
    return private_directory(Registry().path) / "agent-folders.json"


def folders():
    try:
        path = _folders_file()
        if path.is_symlink():
            raise ArvexError("The agent folder list cannot be a symbolic link.")
        return read_json(path).get("folders", [])
    except FileNotFoundError:
        return []


def add_folder(value):
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except (ValueError, OSError):
        raise ArvexError("Choose an existing directory containing agent definitions.") from None
    if not path.is_dir():
        raise ArvexError("Choose an existing directory containing agent definitions.")
    index = _folders_file()
    with FileLock(index.with_suffix(".lock"), mode=0o600):
        listed = folders()
        if str(path) not in listed:
            if len(listed) >= 24:
                raise ArvexError("The library supports up to 24 directories.")
            write_json(index, {"folders": [*listed, str(path)]})
    return library()


def definition_record(path, origin, *, key=None):
    manifest = path / "agent.json"
    if path.is_symlink() or not manifest.is_file() or manifest.is_symlink():
        return None
    try:
        data = validate_agent(read_json(regular(manifest)))
        if not regular(path / "instructions.md").is_file():
            return None
    except (ArvexError, OSError):
        return None
    return {"id": key or "local-" + sha256(str(path).encode()).hexdigest()[:32], "definition_id": data["id"],
            "path": str(path), "name": data["name"], "version": data["version"], "origin": origin}


def library():
    registry = Registry()
    records = {}
    for name in sorted(registry.entries()["agent"]):
        try:
            record = definition_record(registry.locate("agent", name), "installed", key="installed-" + name)
        except ArvexError:
            continue
        if record:
            records[record["id"]] = record
    paths = folders()
    seen = {record["path"] for record in records.values()}
    for value in paths:
        root = Path(value)
        if not root.is_dir() or root.is_symlink():
            continue
        children = [root]
        for parent in (root, root / "agents"):
            if not parent.is_dir() or parent.is_symlink():
                continue
            for child in sorted(parent.iterdir())[:250]:
                if child.is_dir() and not child.is_symlink() and not child.name.startswith("."):
                    children.append(child)
        for path in children:
            if str(path) not in seen and (record := definition_record(path, "directory")):
                seen.add(str(path))
                records[record["id"]] = record
    return {"agents": list(records.values()), "folders": paths}


def definition_path(reference):
    if reference["origin"] == "installed":
        target = Registry().locate("agent", reference["name"], reference["version"])
    else:
        target = Path(reference["path"])
    record = definition_record(target, reference["origin"])
    if not record or record["definition_id"] != reference["definition_id"]:
        raise ArvexError("The deployed agent definition is unavailable or has changed identity.")
    return target


def instance_agent(project, alias, item):
    from .agent import load_package_agent

    path = definition_path(item["definition"])
    agent = load_package_agent(path, workspace=project)
    data = read_json(path / "agent.json")
    runtime = runtime_directory(project, item["id"], persistent=data.get("persistent_memory", True))
    project_provider = project / ".arvex"
    if (project_provider / "config.json").is_file():
        agent = replace(agent, config_dir=project_provider)
    return replace(agent, name=alias, package_runtime=runtime, instance=item)


def add_instance(project, source, x, y):
    from .agent import agent_names

    reference = next((record for record in library()["agents"] if record["id"] == source), None)
    if reference is None:
        raise ArvexError("Choose an agent from the library.")
    index = _index(project)
    index.parent.mkdir(mode=0o700, exist_ok=True)
    with FileLock(index.with_suffix(".lock"), mode=0o600):
        loaded = instances(project)
        names = set(agent_names(project))
        name = reference["name"]
        number = 2
        while name in names:
            name = reference["name"][:42] + "-" + str(number)
            number += 1
        item = {"id": uuid4().hex, "definition_id": reference["definition_id"], "definition": reference,
                "arguments": {}, "model": "", "x": x, "y": y}
        loaded[name] = item
        write_json(index, {"agents": loaded})
    return {"name": name, "position": {"x": x, "y": y}}


def properties(agent):
    from .models import model_tiers, selected_model
    from .channels.catalog import channel_options, disabled_channels, project_channels

    data = read_json(agent.path / "agent.json")
    definitions = validate_arguments(data.get("arguments", {})) if agent.packaged else {}
    item = agent.instance or {}
    shared = shared_settings(agent.config_dir)
    model = selected_model(agent.config_dir, data, shared)
    return {"name": agent.name, "definition": data.get("name", agent.name), "instance": bool(agent.instance),
            "arguments": definitions, "values": argument_values(definitions, item.get("arguments")),
            "model": item.get("model", ""), "default_model": model,
            "models": [model] if data.get("max_cost_usd") else list(dict.fromkeys([model, *model_tiers(agent.config_dir, shared).values()])),
            "channels": channel_options(project_channels(agent.project)), "disabled_channels": item.get("disabled_channels", []),
            "definition_disabled_channels": disabled_channels(data)}


def move_instance(agent, *, x, y):
    if not agent.instance:
        raise ArvexError("Only deployed instances have a saved position.")
    index = _index(agent.project)
    with FileLock(index.with_suffix(".lock"), mode=0o600):
        current = instances(agent.project)
        item = current.get(agent.name)
        if not item or item["id"] != agent.instance["id"]:
            raise ArvexError("This project instance has changed.")
        item.update(x=x, y=y)
        write_json(index, {"agents": current})
    return {"x": x, "y": y}


def save_properties(agent, *, model, arguments, disabled_channels=None):
    from .channels.catalog import disabled_channels as validate_disabled

    if not agent.instance:
        raise ArvexError("Add this definition as a project instance to edit public values.")
    index = _index(agent.project)
    with FileLock(index.with_suffix(".lock"), mode=0o600):
        current = instances(agent.project)
        item = current.get(agent.name)
        if not item or item["id"] != agent.instance["id"]:
            raise ArvexError("This project instance has changed.")
        view = properties(agent)
        if model and model not in view["models"]:
            raise ArvexError("Choose a model already configured for the agent.")
        item["arguments"] = argument_values(view["arguments"], arguments, reject_unknown=True)
        item["model"] = model
        if disabled_channels is not None:
            item["disabled_channels"] = validate_disabled({"disabled_channels": disabled_channels})
        write_json(index, {"agents": current})
    return properties(instance_agent(agent.project, agent.name, item))
