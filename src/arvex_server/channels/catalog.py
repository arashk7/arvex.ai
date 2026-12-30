"""Project communication channels and per-agent availability."""

from ..project_directory import canvas_document, canvas_lock, canvas_manifest
from ..settings import ArvexError, read_json, write_json


CHANNELS = {
    "terminal": "Terminal",
    "workbench": "Workbench chat",
    "client": "Remote client",
    "telegram": "Telegram",
}


def _catalog_path(project, *, create=False):
    from ..agent import agents_directory

    path = agents_directory(project, create=create) / ".channels.json"
    if path.is_symlink():
        raise ArvexError("The project channel catalog cannot be a symbolic link.")
    return path


def project_channels(project):
    document = canvas_document(canvas_manifest(project))
    try:
        catalog = document["channels"] if "channels" in document else read_json(_catalog_path(project))
    except FileNotFoundError:
        from ..agent import agent_names, load_agent
        from .telegram import _config, is_paired

        catalog = {key: title for key, title in CHANNELS.items() if key != "telegram"}
        for name in agent_names(project):
            try:
                agent = load_agent(name, project)
                _, settings = _config(agent)
            except (ArvexError, OSError):
                continue
            if isinstance(settings, dict) and is_paired(settings.get("telegram")):
                catalog["telegram"] = CHANNELS["telegram"]
                break
    if not isinstance(catalog, dict) or any(key not in CHANNELS or not isinstance(title, str) or not title.strip()
                                           for key, title in catalog.items()):
        raise ArvexError("The project channel catalog is invalid.")
    return catalog


def channel_options(catalog):
    return [{"id": key, "name": catalog[key]} for key in CHANNELS if key in catalog]


def change_channel(project, key, *, operation, name=None):
    if key not in CHANNELS:
        raise ArvexError("Choose a supported channel.")
    if operation != "delete":
        name = CHANNELS[key] if name is None else name.strip()
        if not name or not name.isprintable() or len(name) > 80:
            raise ArvexError("Enter a channel name of 1–80 printable characters.")
    path = canvas_manifest(project)
    with canvas_lock(path):
        catalog = project_channels(project)
        if operation == "add" and key in catalog:
            raise ArvexError("This channel is already in the project.")
        if operation in ("edit", "delete") and key not in catalog:
            raise ArvexError("This channel is unavailable in the project.")
        if operation == "delete":
            del catalog[key]
        else:
            catalog[key] = catalog.get(key, name) if operation == "ensure" else name
        write_json(path, {**canvas_document(path), "channels": catalog})
    return catalog


def disabled_channels(data):
    disabled = data.get("disabled_channels", [])
    if not isinstance(disabled, list) or any(not isinstance(key, str) or key not in CHANNELS for key in disabled):
        raise ArvexError("Choose channels from the supported project integrations.")
    return list(dict.fromkeys(disabled))


def require_channel(agent, key):
    catalog = project_channels(agent.project)
    if key not in catalog or key in agent_disabled_channels(agent):
        raise ArvexError(f"{catalog.get(key, CHANNELS[key])} is disabled for {agent.name}.")


def agent_disabled_channels(agent):
    instance = agent.instance or {}
    if instance:
        from ..project_agents import instances

        instance = instances(agent.project).get(agent.name, instance)
    return set(disabled_channels(read_json(agent.path / "agent.json"))) | set(disabled_channels(instance))
