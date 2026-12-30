"""Read-only workspace discovery and atomically saved canvas placements."""

from contextlib import nullcontext
from hashlib import sha256
import json
from pathlib import Path
from threading import RLock
from uuid import uuid4

from filelock import FileLock

from arvex_server.project_directory import (
    create_project_folder, project_folder, project_name, project_settings, save_project_settings, valid_position, list_projects,
)
from arvex_server.registry import ID, Registry, STARTER, private_directory, registry_path, regular, valid_name
from arvex_server.settings import ArvexError, DEFAULT_MODEL, write_json
from arvex_server.structured import parse_json

from .config import create_agent, inspect_package


MAX_NODES = 400
MAX_COORDINATE = 9999


def _coordinate(value):
    if type(value) is not int or not 0 <= value <= MAX_COORDINATE:
        raise ArvexError("Place the node within the canvas.")
    return value


def _name(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 80 or not value.isprintable():
        raise ArvexError("Enter a project name of 1–80 printable characters.")
    return value.strip()


def _id(value):
    return isinstance(value, str) and ID.fullmatch(value) is not None


def _local_source(value):
    if value == ".":
        return True
    if not isinstance(value, str) or not value.isprintable() or "\\" in value:
        return False
    parts = value.split("/")
    return (len(parts) == 1 or len(parts) == 2 and parts[0] == "agents") and all(
        part and not part.startswith(".") for part in parts)


def connected_projects(node):
    return node.get("projects", [node["project"]] if node["project"] is not None else [])


def _save_project_links(node, links, active):
    node["project"] = active if active in links else (links[0] if links else None)
    if len(links) > 1:
        node["projects"] = links
    else:
        node.pop("projects", None)


def _validate_document(data):
    if (not isinstance(data, dict) or set(data) != {"schema_version", "nodes"}
            or type(data["schema_version"]) is not int or data["schema_version"] != 1
            or not isinstance(data["nodes"], list) or len(data["nodes"]) > MAX_NODES):
        raise ArvexError("Invalid Arvex canvas in arvex.json.")
    projects = set()
    seen = set()
    for node in data["nodes"]:
        if not isinstance(node, dict) or not _id(node.get("id")) or node["id"] in seen:
            raise ArvexError("Every canvas node needs a unique ID.")
        seen.add(node["id"])
        _name(node.get("name"))
        _coordinate(node.get("x"))
        _coordinate(node.get("y"))
        kind = node.get("kind")
        base = {"id", "kind", "name", "x", "y", "project"}
        fields = set(node) - {"constellation_position"}
        if "constellation_position" in node and not valid_position(node["constellation_position"]):
            raise ArvexError("Invalid constellation node position.")
        if kind == "project" and base <= fields <= base | {"directory"} and node["project"] is None:
            if "directory" in node and project_name(node["directory"]) != node["directory"]:
                raise ArvexError("Invalid project folder.")
            projects.add(node["id"])
        elif kind == "agent" and fields - {"projects"} == base | {"source", "agent_id"} and _id(node["agent_id"]):
            source = node["source"]
            if not isinstance(source, str):
                raise ArvexError("Invalid canvas agent source.")
            origin, _, key = source.partition(":")
            if origin == "installed":
                valid_name(key)
            elif origin != "local" or not _local_source(key):
                raise ArvexError("Invalid canvas agent source.")
        else:
            raise ArvexError("Invalid canvas node.")
    for node in data["nodes"]:
        links = connected_projects(node)
        if (not isinstance(links, list) or len(links) > MAX_NODES
                or any(not _id(parent) or parent not in projects for parent in links)
                or len(set(links)) != len(links)):
            raise ArvexError("A canvas node refers to an invalid project connection.")
        if node["project"] not in (links or [None]):
            raise ArvexError("The working project must be connected to the agent.")
    return data


class Canvas:
    def __init__(self, directory):
        self.directory = Path(directory).expanduser().resolve(strict=True)
        if not self.directory.is_dir():
            raise ArvexError(f"Choose a workspace directory: {directory}")
        self.manifest = self.directory / "arvex.json"
        self.mutex = RLock()

    @classmethod
    def for_target(cls, directory):
        if (directory / "agent.json").is_file() and not (directory / "arvex.json").exists():
            ancestors = [directory.parent]
            if directory.parent.name == "agents":
                ancestors.append(directory.parent.parent)
            for root in ancestors:
                if (root / "arvex.json").is_file():
                    canvas = cls(root)
                    source = "local:" + directory.relative_to(root).as_posix()
                    if any(node.get("source") == source for node in canvas._read()["nodes"]):
                        return canvas
        return cls(directory)

    def _read(self):
        if not self.manifest.exists() and not self.manifest.is_symlink():
            return {"schema_version": 1, "nodes": []}
        try:
            return _validate_document(parse_json(regular(self.manifest).read_text(encoding="utf-8")))
        except (ValueError, RecursionError):
            raise ArvexError("arvex.json must be valid JSON with unique keys.") from None

    def _write_lock(self):
        root = private_directory(registry_path())
        directory = private_directory(root / "canvas-locks")
        identifier = sha256(str(self.directory).encode()).hexdigest()
        return FileLock(directory / (identifier + ".lock"), mode=0o600, timeout=5)

    def nodes(self):
        return self._read()["nodes"]

    def project_label(self, node):
        if "directory" in node:
            path = self.directory / node["directory"]
            if not path.is_symlink() and path.is_dir():
                settings = project_settings(path) or {}
                if isinstance(settings.get("name"), str) and settings["name"]:
                    return settings["name"]
        return node["name"]

    def _catalog_item(self, source, directory):
        _, data, _ = inspect_package(directory)
        return {"source": source, "agent_id": data["id"], "name": data["name"], "version": data["version"],
                "category": data.get("category", "General")}

    def catalog(self):
        entries = []
        unavailable = []
        registry = Registry()
        for name in sorted(registry.entries().get("agent", {}), key=str.casefold):
            try:
                entries.append(self._catalog_item("installed:" + name, registry.locate("agent", name)))
            except (ArvexError, OSError, UnicodeError) as error:
                unavailable.append(f"{name} · {error}")
        candidates = [(".", self.directory)]
        folders = [self.directory]
        previous_agents = self.directory / "agents"
        if not previous_agents.is_symlink() and previous_agents.is_dir():
            folders.append(previous_agents)
        for folder in folders:
            candidates.extend((path.relative_to(self.directory).as_posix(), path) for path in folder.iterdir()
                              if _local_source(path.name) and not path.is_symlink() and path.is_dir())
        for relative, directory in sorted(candidates):
            if not (directory / "agent.json").is_file() or (directory / "agent.json").is_symlink():
                continue
            try:
                entries.append(self._catalog_item("local:" + relative, directory))
            except (ArvexError, OSError, UnicodeError) as error:
                unavailable.append(f"{relative} · {error}")
        return {"agents": entries, "unavailable": unavailable}

    def resolve(self, source, expected=None):
        if not isinstance(source, str):
            raise ArvexError("Choose an agent from the library.")
        origin, _, key = source.partition(":")
        if origin == "installed":
            path = Registry().locate("agent", key)
        elif origin == "local" and _local_source(key):
            path = self.directory / key
            if path.is_symlink() or ("/" in key and path.parent.is_symlink()) or not path.is_dir():
                raise ArvexError("The local agent folder is unavailable.")
        else:
            raise ArvexError("Choose a local or installed agent from this workspace.")
        item = self._catalog_item(source, path)
        if expected is not None and item["agent_id"] != expected:
            raise ArvexError("The source now belongs to a different agent. Place it again from the library.")
        return path, item

    def state(self):
        with self.mutex:
            data = self._read()
            catalog = self.catalog()
            identities = {(item["source"], item["agent_id"]): item for item in catalog["agents"]}
            return {"path": str(self.directory), "name": self.directory.name, "catalog": catalog,
                    "nodes": [{**node, "projects": connected_projects(node),
                               "available": (node["source"], node["agent_id"]) in identities}
                              if node["kind"] == "agent" else {**node, "name": self.project_label(node)}
                              for node in data["nodes"]]}

    def agent_workspace(self, project_id, source, agent_id):
        with self.mutex:
            nodes = self._read()["nodes"]
            project = next((node for node in nodes if node["id"] == project_id and node["kind"] == "project"), None)
            if project is None or not any(node["kind"] == "agent" and project_id in connected_projects(node)
                                          and node["source"] == source and node["agent_id"] == agent_id for node in nodes):
                raise ArvexError("This agent is no longer placed in that project.")
            return project_folder(self.directory, project["directory"]) if "directory" in project else self.directory

    def _project(self, data, reference):
        if not any(node["id"] == reference for node in data["nodes"]):
            entry = next((item for item in list_projects(self.directory) if item["id"] == reference), None)
            if entry:
                if len(data["nodes"]) >= MAX_NODES:
                    raise ArvexError("The canvas is full.")
                project_folder(self.directory, entry["directory"])
                node = {"kind": "project", "id": reference, "name": entry["name"], "directory": entry["directory"],
                        "x": 28, "y": 29, "project": None}
                if entry.get("position"):
                    node["constellation_position"] = entry["position"]
                data["nodes"].append(node)
        return self._find(data, reference, "project")

    def _find(self, data, reference, kind):
        nodes = [node for node in data["nodes"] if node["kind"] == kind]
        exact = next((node for node in nodes if node["id"] == reference), None)
        if exact is not None:
            return exact
        matches = [node for node in nodes if reference is not None and
                   reference in (self.project_label(node) if kind == "project" else node["name"], node.get("directory"))]
        if len(matches) != 1:
            raise ArvexError(f"Choose one {kind} by its canvas ID or unique name.")
        return matches[0]

    def create(self, payload):
        kind = payload.get("kind")
        parent = payload.get("project")
        node = {"id": uuid4().hex, "kind": kind, "x": _coordinate(payload.get("x")),
                "y": _coordinate(payload.get("y")), "project": parent}
        if "constellation_position" in payload:
            if not valid_position(payload["constellation_position"]):
                raise ArvexError("Provide a valid canvas position.")
            node["constellation_position"] = payload["constellation_position"]
        created = False
        folder_creation = nullcontext()
        with self.mutex, self._write_lock():
            data = self._read()
            if len(data["nodes"]) >= MAX_NODES:
                raise ArvexError(f"A workspace supports up to {MAX_NODES} canvas nodes.")
            if parent is not None:
                node["project"] = self._project(data, parent)["id"]
                if len(data["nodes"]) >= MAX_NODES:
                    raise ArvexError("The canvas is full.")
            if kind == "project":
                if parent is not None:
                    raise ArvexError("Create projects on the workspace canvas.")
                name = project_name(payload.get("name"))
                node.update(name=name, directory=name)
                if payload.get("existing") is True:
                    project_folder(self.directory, name)
                    if any(item.get("directory") == name for item in data["nodes"]):
                        raise ArvexError("That folder is already on the canvas.")
                else:
                    folder_creation = create_project_folder(self.directory, name)
            elif kind == "agent" and "source" in payload:
                if not _id(payload.get("agent_id")):
                    raise ArvexError("Refresh the agent library before placing this agent.")
                _, item = self.resolve(payload["source"], payload["agent_id"])
                node.update(name=item["name"], source=item["source"], agent_id=item["agent_id"])
            elif kind == "agent":
                self._create_agent_node(payload, node)
                created = True
            else:
                raise ArvexError("Choose an agent or project node.")
            data["nodes"].append(node)
            try:
                with folder_creation:
                    write_json(self.manifest, _validate_document(data))
            except OSError as error:
                if created:
                    raise ArvexError("The definition was created in Local agents, but the canvas could not save its placement.") from error
                raise
        return {"node": node}

    def link(self, payload):
        if "project" not in payload:
            raise ArvexError("Choose a project or explicitly disconnect the agent.")
        position = payload.get("position")
        if "position" in payload and not valid_position(position):
            raise ArvexError("Provide a valid canvas position.")
        with self.mutex, self._write_lock():
            data = self._read()
            agent = self._find(data, payload.get("id"), "agent")
            reference = payload["project"]
            action = payload.get("action", "disconnect" if reference is None else "connect")
            if action not in ("connect", "disconnect", "use-project") or reference is None and action != "disconnect":
                raise ArvexError("Choose a project connection action.")
            project = self._project(data, reference) if reference is not None else None
            if project and action != "disconnect" and "directory" in project:
                project_folder(self.directory, project["directory"])
            project_id = project["id"] if project else None
            links = list(connected_projects(agent))
            active = agent["project"]
            if action == "connect" and project_id not in links:
                links.append(project_id)
            elif action == "disconnect":
                links = [item for item in links if project_id is not None and item != project_id]
            elif action == "use-project":
                if project_id not in links:
                    raise ArvexError("Connect this project before using it as the working project.")
                active = project_id
            _save_project_links(agent, links, active)
            if position is not None:
                agent["constellation_position"] = position
            write_json(self.manifest, data)
        return {"node": {**agent, "projects": links}}

    def rename_project(self, payload):
        name = _name(payload.get("name"))
        with self.mutex, self._write_lock():
            data = self._read()
            project = self._find(data, payload.get("id"), "project")
            if "directory" in project:
                folder = project_folder(self.directory, project["directory"])
                if project_settings(folder) is not None:
                    save_project_settings(folder, {"name": name})
                    return {"node": {**project, "name": name}}
            project["name"] = name
            write_json(self.manifest, data)
        return {"node": project}

    def move_constellation(self, identifier, kind, position):
        if not valid_position(position):
            raise ArvexError("Provide a valid canvas position.")
        with self.mutex, self._write_lock():
            data = self._read()
            node = self._find(data, identifier, kind)
            node["constellation_position"] = position
            write_json(self.manifest, data)
        return {"position": position}

    def remove_constellation_project(self, identifier):
        with self.mutex, self._write_lock():
            data = self._read()
            project = self._find(data, identifier, "project")
            data["nodes"].remove(project)
            for node in data["nodes"]:
                links = connected_projects(node)
                if project["id"] in links:
                    _save_project_links(node, [item for item in links if item != project["id"]], node["project"])
            write_json(self.manifest, data)
        return {"removed": identifier}

    def _create_agent_node(self, payload, node):
        name = valid_name(payload.get("name"))
        relative = name
        folder = self.directory / relative
        if folder.exists() or folder.is_symlink():
            raise ArvexError(f"The folder {relative} already exists. Choose a different name or use its library entry.")
        model = payload.get("model", DEFAULT_MODEL)
        category = payload.get("category", "General")
        instructions = payload.get("instructions", STARTER)
        folder.mkdir(mode=0o700)
        try:
            create_agent(name, folder, instructions, model=model, category=category)
        except (ArvexError, OSError, UnicodeError):
            (folder / ".arvex-scaffold.lock").unlink(missing_ok=True)
            folder.rmdir()
            raise
        _, item = self.resolve("local:" + relative)
        node.update(name=name, source=item["source"], agent_id=item["agent_id"])

    def move(self, payload):
        x, y = _coordinate(payload.get("x")), _coordinate(payload.get("y"))
        with self.mutex, self._write_lock():
            data = self._read()
            node = next((node for node in data["nodes"] if node["id"] == payload.get("id")), None)
            if node is None:
                raise ArvexError("This canvas node is unavailable.")
            node.update(x=x, y=y)
            write_json(self.manifest, data)
        return {"node": node}
