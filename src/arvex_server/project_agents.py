"""Discover reusable definitions and keep deployments separate from their source."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from filelock import FileLock

from .project_directory import canvas_document, canvas_lock, canvas_manifest
from .registry import Registry, private_directory, regular, runtime_directory, validate_agent, valid_name
from .settings import ArvexError, read_json, shared_settings, write_json
from .studio import argument_values, validate_arguments


def instances(project):
    document = canvas_document(canvas_manifest(project))
    if "agents" in document:
        agents = document["agents"]
        if not isinstance(agents, dict):
            raise ArvexError("Canvas agent placements must be an object.")
        return agents
    legacy = project / ".arvex" / "project-agents.json"
    if legacy.parent.is_symlink():
        raise ArvexError("Project agent settings cannot be symbolic links.")
    if legacy.exists() or legacy.is_symlink():
        return read_json(regular(legacy)).get("agents", {})
    return {}


def _write_instances(path, agents):
    write_json(path, {**canvas_document(path), "agents": agents})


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

    reference = next((record for record in library()["agents"] if record["id"] == source), None)
    if reference is None:
        raise ArvexError("Choose an agent from the library.")
    return place_definition(project, reference, x, y)


def place_definition(project, reference, x, y, *, reuse=False):
    from .agent import agent_names

    index = canvas_manifest(project)
    with canvas_lock(index):
        loaded = instances(project)
        if reuse:
            for alias, item in loaded.items():
                previous = item["definition"]
                if previous["definition_id"] == reference["definition_id"] and previous["path"] == reference["path"]:
                    return {"name": alias, "position": {"x": item["x"], "y": item["y"]}}
        names = set(agent_names(project))
        name = reference["name"]
        number = 2
        while name in names:
            name = reference["name"][:42] + "-" + str(number)
            number += 1
        item = {"id": uuid4().hex, "definition_id": reference["definition_id"], "definition": reference,
                "arguments": {}, "model": "", "x": x, "y": y}
        loaded[name] = item
        _write_instances(index, loaded)
    return {"name": name, "position": {"x": x, "y": y}}


PUBLIC_PROPERTIES = ("model", "arguments", "channels")


def validate_public_properties(fields):
    if (not isinstance(fields, list) or any(field not in PUBLIC_PROPERTIES for field in fields)
            or len(fields) != len(set(fields))):
        raise ArvexError("Choose unique Properties fields from model, arguments, and channels.")
    return fields


def properties(agent):
    from .models import model_tiers, selected_model, uses_custom_model
    from .channels.catalog import channel_options, disabled_channels, project_channels

    data = read_json(agent.path / "agent.json")
    exposed = validate_public_properties(data.get("public_properties", list(PUBLIC_PROPERTIES)))
    definitions = validate_arguments(data.get("arguments", {})) if agent.packaged and "arguments" in exposed else {}
    item = agent.instance or {}
    shared = shared_settings(agent.config_dir)
    model = selected_model(agent.config_dir, data, shared)
    tiers = {} if data.get("max_cost_usd") else {tier: value for tier, value in model_tiers(agent.config_dir, shared).items() if value}
    view = {"public_properties": exposed, "name": agent.name, "definition": data.get("name", agent.name), "instance": bool(agent.instance),
            "version": data.get("version"), "category": data.get("category"),
            "arguments": definitions, "values": argument_values(definitions, item.get("arguments")),
            "model": item.get("model", ""), "default_model": model, "model_tiers": tiers,
            "model_tier": item.get("model_tier") if agent.instance else (data.get("model_tier", "balanced") if not uses_custom_model(data, shared) else None),
            "models": [model] if data.get("max_cost_usd") else list(dict.fromkeys([model, *model_tiers(agent.config_dir, shared).values()])),
            "channels": channel_options(project_channels(agent.project)), "disabled_channels": item.get("disabled_channels", []),
            "definition_disabled_channels": disabled_channels(data)}
    if "model" not in exposed:
        view.update(model="", default_model=None, model_tiers={}, model_tier=None, models=[])
    if "channels" not in exposed:
        view.update(channels=[], disabled_channels=[], definition_disabled_channels=[])
    return view


def move_instance(agent, *, x, y):
    if not agent.instance:
        raise ArvexError("Only deployed instances have a saved position.")
    index = canvas_manifest(agent.project)
    with canvas_lock(index):
        current = instances(agent.project)
        item = current.get(agent.name)
        if not item or item["id"] != agent.instance["id"]:
            raise ArvexError("This project instance has changed.")
        item.update(x=x, y=y)
        _write_instances(index, current)
    return {"x": x, "y": y}


def save_properties(agent, *, model=None, arguments=None, disabled_channels=None, model_tier=None):
    from .channels.catalog import disabled_channels as validate_disabled

    view = properties(agent)
    requested = {"model": model is not None or model_tier is not None, "arguments": arguments is not None,
                 "channels": disabled_channels is not None}
    if any(changed and field not in view["public_properties"] for field, changed in requested.items()):
        raise ArvexError("This agent does not expose one or more requested Properties fields.")
    if model_tier is not None and (model or model_tier not in view["model_tiers"]):
        raise ArvexError("Choose a model tier already configured for the agent.")
    if not agent.instance:
        if model_tier is None or arguments or disabled_channels is not None:
            raise ArvexError("Choose a model tier for this agent definition.")
        from .configuration import update_configuration

        return properties(update_configuration(agent, model_tier=model_tier))
    index = canvas_manifest(agent.project)
    with canvas_lock(index):
        current = instances(agent.project)
        item = current.get(agent.name)
        if not item or item["id"] != agent.instance["id"]:
            raise ArvexError("This project instance has changed.")
        view = properties(agent)
        if model and model not in view["models"]:
            raise ArvexError("Choose a model already configured for the agent.")
        if arguments is not None:
            item["arguments"] = argument_values(view["arguments"], arguments, reject_unknown=True)
        if requested["model"]:
            item["model"] = model or ""
            if model_tier is None:
                item.pop("model_tier", None)
            else:
                item["model_tier"] = model_tier
        if disabled_channels is not None:
            item["disabled_channels"] = validate_disabled({"disabled_channels": disabled_channels})
        _write_instances(index, current)
    return properties(instance_agent(agent.project, agent.name, item))


def remove_canvas_agent(agent):
    """Remove a placement or move a project-owned definition to a recoverable folder."""
    from .workflow import ACTIVE, WorkflowStore

    with agent.definition_lock(), agent.chat_lock(timeout=0):
        agent.check_identity()
        if any(task["status"] in ACTIVE for task in WorkflowStore(agent).tasks()):
            raise ArvexError("Finish or cancel the agent's active work before deleting it.")
        with FileLock(agent.state_dir / "telegram.lock", timeout=0, mode=0o600):
            if agent.instance:
                index = canvas_manifest(agent.project)
                with canvas_lock(index):
                    current = instances(agent.project)
                    if current.get(agent.name, {}).get("id") != agent.instance["id"]:
                        raise ArvexError("This project instance has changed.")
                    current.pop(agent.name)
                    _write_instances(index, current)
                return {"archived": None}
            if agent.path not in (agent.project / "agents" / agent.name, agent.project / f".{agent.name}"):
                raise ArvexError("Only a project-owned agent can be deleted from this canvas.")
            archive = private_directory(agent.project / ".arvex" / "deleted-agents")
            destination = archive / (agent.name + "-" + uuid4().hex)
            agent.path.rename(destination)
            return {"archived": str(destination)}
