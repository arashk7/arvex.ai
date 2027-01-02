"""Project folder creation and resolution shared by both workbenches."""

from contextlib import contextmanager
from uuid import uuid4

from filelock import FileLock

from .registry import ID, regular
from .settings import ArvexError, read_json, write_json


def _existing(path):
    if path.exists() or path.is_symlink():
        return read_json(regular(path))
    return None


def _legacy_path(directory, name):
    root = directory / ".arvex"
    if root.is_symlink():
        raise ArvexError("Arvex settings cannot be symbolic links.")
    return root / name


def project_marker(directory):
    return directory / "project.json"


def project_settings(directory):
    return _existing(project_marker(directory)) or _existing(_legacy_path(directory, "project.json"))


def workspace_document(directory):
    return _existing(directory / "workspace.json") or {
        "schema_version": 1, **(_existing(_legacy_path(directory, "projects.json")) or {}),
    }


def canvas_manifest(directory):
    if project_settings(directory) is not None:
        return project_marker(directory)
    return directory / "workspace.json"


def canvas_document(path):
    return (workspace_document(path.parent) if path.name == "workspace.json"
            else project_settings(path.parent) or {"schema_version": 1})


def canvas_lock(path):
    # Keep one lock for layout, agent records, and editor settings in this document.
    lock_dir = path.parent / ".arvex"
    if lock_dir.is_symlink():
        raise ArvexError("Arvex settings cannot be symbolic links.")
    lock_dir.mkdir(mode=0o700, exist_ok=True)
    return FileLock(lock_dir / (path.stem + "-manifest.lock"), mode=0o600, timeout=5)


def save_project_settings(directory, settings, *, create=False):
    name = settings["name"].strip()
    if not name or not name.isprintable():
        raise ArvexError("Enter a printable project name.")
    path = project_marker(directory)
    with canvas_lock(path):
        current = project_settings(directory)
        if current is None and not (create and directory.is_dir()):
            raise ArvexError("This project no longer exists.")
        updated = {**(current or {"schema_version": 1}), **settings, "name": name}
        write_json(path, updated)
    return updated


def set_definition_position(directory, name, position=None, *, remove=False):
    path = canvas_manifest(directory)
    with canvas_lock(path):
        document = canvas_document(path)
        definitions = document.setdefault("definitions", {})
        if remove:
            definitions.pop(name, None)
        else:
            entry = definitions.setdefault(name, {})
            if position is not None:
                entry["position"] = position
        write_json(path, document)


def definition_positions(directory):
    definitions = canvas_document(canvas_manifest(directory)).get("definitions", {})
    return {name: entry["position"] for name, entry in definitions.items()
            if valid_position(entry.get("position"))}


def project_name(value):
    if not isinstance(value, str):
        raise ArvexError("Enter a project name.")
    name = value.strip()
    if (not name or len(name) > 80 or len(name.encode("utf-8", errors="replace")) > 240
            or not name.isprintable() or name.startswith(".") or "/" in name or "\\" in name
            or name == "agents"):
        raise ArvexError("Enter a project name of up to 80 printable characters without path separators or a reserved name.")
    return name


def project_folder(workspace, name):
    path = workspace / project_name(name)
    if path.is_symlink() or not path.is_dir():
        raise ArvexError(f"The project folder is missing or unavailable: {path}")
    return path


def work_directory(workspace):
    data = project_settings(workspace) or {}
    return project_folder(workspace, data["directory"]) if "directory" in data else workspace


@contextmanager
def create_project_folder(workspace, name):
    name = project_name(name)
    folder = workspace / name
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        raise ArvexError(f"A file or folder named {name} already exists. Choose another project name.") from None
    marker = project_marker(folder)
    try:
        write_json(marker, {"name": name, "schema_version": 1})
        yield folder
    except BaseException:
        marker.unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            # Keep any files another process added while creation was in progress.
            pass
        raise


def _projects_path(workspace):
    return workspace / "workspace.json"


def valid_position(position):
    return (isinstance(position, dict) and set(position) == {"x", "y"}
            and all(type(value) in (int, float) and -20000 <= value <= 20000 for value in position.values()))


def list_projects(workspace):
    value = workspace_document(workspace).get("projects", [])
    if not isinstance(value, list):
        raise ArvexError("The workspace project list is invalid.")
    identifiers, folders = set(), set()
    for item in value:
        if (not isinstance(item, dict) or set(item) - {"position"} != {"id", "name", "directory"}
                or not isinstance(item["id"], str) or not ID.fullmatch(item["id"])
                or item["id"] in identifiers or project_name(item["name"]) != item["name"]
                or item["name"] != item["directory"] or item["directory"] in folders
                or "position" in item and not valid_position(item["position"])):
            raise ArvexError("The workspace project list is invalid.")
        identifiers.add(item["id"])
        folders.add(item["directory"])
    return value


def workspace_project_nodes(workspace):
    nodes = []
    for item in list_projects(workspace):
        try:
            settings = project_settings(project_folder(workspace, item["directory"])) or {}
        except (ArvexError, OSError):
            settings = {}
        name = settings.get("name")
        nodes.append({**item, "name": name if isinstance(name, str) and name else item["name"]})
    return nodes


def add_project(workspace, value):
    name = project_name(value)
    path = _projects_path(workspace)
    with canvas_lock(path):
        projects = list_projects(workspace)
        if any(project["directory"] == name for project in projects):
            raise ArvexError("A project with this name is already on the canvas.")
        with create_project_folder(workspace, name) as folder:
            item = {"id": uuid4().hex, "name": folder.name, "directory": folder.name}
            write_json(path, {**workspace_document(workspace), "projects": [*projects, item]})
    return item


def move_project(workspace, position, identifier=None):
    if not valid_position(position):
        raise ArvexError("Provide a valid canvas position.")
    path = _projects_path(workspace) if identifier is not None else project_marker(workspace)
    if not path.parent.is_dir():
        raise ArvexError("This project is no longer on the canvas.")
    with canvas_lock(path):
        if identifier is None and (item := project_settings(workspace)) is not None:
            write_json(path, {**item, "position": position})
            return
        if identifier is not None:
            projects = list_projects(workspace)
            for item in projects:
                if item["id"] == identifier:
                    item["position"] = position
                    write_json(path, {**workspace_document(workspace), "projects": projects})
                    return
        raise ArvexError("This project is no longer on the canvas.")


def remove_project(workspace, identifier):
    path = _projects_path(workspace)
    if not path.parent.is_dir():
        raise ArvexError("This project is no longer on the workspace canvas.")
    with canvas_lock(path):
        projects = list_projects(workspace)
        remaining = [item for item in projects if item["id"] != identifier]
        if len(remaining) == len(projects):
            raise ArvexError("This project is no longer on the workspace canvas.")
        write_json(path, {**workspace_document(workspace), "projects": remaining})
