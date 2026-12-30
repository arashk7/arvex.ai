"""Single-file, sandboxed Python nodes for workflow and agent loop graphs."""

import ast
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from filelock import FileLock

from arvex_server.registry import API_VERSION, Registry, private_directory, regular, version_tuple
from arvex_server.remote import TurnConflict
from arvex_server.settings import ArvexError, write_text

MAX_SOURCE = 48000


def _directory(path):
    if path.is_symlink() or path.exists() and not path.is_dir():
        raise ArvexError("Workflow node library must be a regular directory.")
    return path


def local_directory(root, *, loop=False):
    return _directory(_directory(Path(root) / ("loops" if loop else "workflow")) / ("agent-loop-nodes" if loop else "workflow-nodes"))


def installed_directory(*, loop=False):
    return _directory(_directory(Registry().path / ("loops" if loop else "workflow")) / ("alnodes" if loop else "wnodes"))


def _name(name):
    from .workflow_definition import valid_name

    if not valid_name(name):
        raise ArvexError("Use a node name with letters, digits, underscores, and hyphens.")
    return name


def _parse(source, name, *, loop=False):
    from .workflow_definition import validate_plugin_nodes

    if not isinstance(source, str) or not 1 <= len(source.encode()) <= MAX_SOURCE:
        raise ArvexError("Workflow node Python source must be between 1 byte and 48 KB.")
    try:
        tree = ast.parse(source)
        compile(tree, f"{name}.py", "exec")
        declarations = [item.value for item in tree.body if isinstance(item, ast.Assign)
                        and len(item.targets) == 1 and isinstance(item.targets[0], ast.Name)
                        and item.targets[0].id == "NODE"]
        metadata = ast.literal_eval(declarations[0]) if len(declarations) == 1 else None
    except SyntaxError as error:
        raise ArvexError(f"Python line {error.lineno}: {error.msg}") from None
    except (ValueError, TypeError, RecursionError):
        raise ArvexError("Declare NODE as a literal Python dictionary.") from None
    if (not isinstance(metadata, dict) or set(metadata) != {"api_version", "name", "version", "label", "inputs", "outputs", "settings"}
            or type(metadata["api_version"]) is not int or metadata["api_version"] != API_VERSION or metadata["name"] != name):
        raise ArvexError("NODE must declare the supported API version and a name matching its Python filename.")
    version_tuple(metadata["version"])
    try:
        json.dumps(metadata, allow_nan=False)
    except (TypeError, ValueError):
        raise ArvexError("NODE metadata must use JSON-compatible values.") from None
    validate_plugin_nodes({name: {key: metadata[key] for key in ("label", "inputs", "outputs", "settings")}})
    if loop and (len(metadata["inputs"]) != 1 or not metadata["outputs"]):
        raise ArvexError("An agent loop node must declare one input and at least one output.")
    if "error" in metadata["outputs"]:
        raise ArvexError("The error output name is reserved for workflow error routing.")
    if not any(isinstance(item, ast.FunctionDef) and item.name == "run" for item in tree.body):
        raise ArvexError("Define a synchronous run(request) function.")
    return metadata


def _read(path, name, scope, *, source=False, loop=False):
    file = regular(path)
    if file.stat().st_size > MAX_SOURCE:
        raise ArvexError("Workflow node Python source exceeds 48 KB.")
    text = file.read_text(encoding="utf-8")
    info = _parse(text, name, loop=loop)
    version = info["version"]
    if scope == "installed" and path.stem != version:
        raise ArvexError("Installed workflow node version does not match its filename.")
    family = "alnode" if loop else "wnode"
    kind = f"{family}:{scope}:{name}" + (f"@{version}" if scope == "installed" else "")
    return {**info, "kind": kind, "wnode": scope, "revision": sha256(text.encode()).hexdigest(),
            "defaults": {key: spec["default"] for key, spec in info["settings"].get("properties", {}).items()
                         if isinstance(spec, dict) and "default" in spec},
            **({"source": text} if source else {})}


def library(root=None, *, source=False, loop=False):
    nodes, problems = {}, []

    def add(path, name, scope):
        try:
            item = _read(path, name, scope, source=source, loop=loop)
            nodes[item["kind"]] = item
        except (ArvexError, OSError, UnicodeError) as error:
            problems.append(f"{scope} {path.name}: {error}")

    if root is not None:
        for path in sorted(local_directory(root, loop=loop).glob("*.py"))[:100]:
            add(path, path.stem, "local")
    for folder in sorted(installed_directory(loop=loop).glob("*"))[:200]:
        if folder.is_dir() and not folder.is_symlink():
            for path in sorted(folder.glob("*.py"))[:30]:
                add(path, folder.name, "installed")
    return nodes, problems


def local(root, name, *, loop=False):
    name = _name(name)
    return _read(local_directory(root, loop=loop) / f"{name}.py", name, "local", source=True, loop=loop)


def save(root, name, source, expected, *, loop=False):
    name = _name(name)
    _parse(source, name, loop=loop)
    folder = local_directory(root, loop=loop)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    file = folder / f"{name}.py"
    with FileLock(folder / ".wnodes.lock", timeout=5, mode=0o600):
        current = sha256(regular(file).read_text(encoding="utf-8").encode()).hexdigest() if file.exists() or file.is_symlink() else None
        if current != expected:
            raise TurnConflict("Workflow node changed on disk. Reload its Python source before saving.")
        write_text(file, source)
        return _read(file, name, "local", source=True, loop=loop)


def template_source(name, label=None, *, loop=False):
    name = _name(name)
    template = (Path(__file__).parent / "templates" / "wnodes" / ("loop.py.tmpl" if loop else "text.py.tmpl")).read_text(encoding="utf-8")
    source = template.replace("__NAME__", repr(name)).replace("__LABEL__", repr(label or name.replace("-", " ").title()))
    _parse(source, name, loop=loop)
    return source


def create(root, name, label=None, *, loop=False):
    return save(root, name, template_source(name, label, loop=loop), None, loop=loop)


def delete(root, name, expected, *, loop=False):
    name = _name(name)
    folder = local_directory(root, loop=loop)
    file = folder / f"{name}.py"
    if not folder.is_dir():
        raise TurnConflict("Workflow node was removed. Refresh the node library.")
    with FileLock(folder / ".wnodes.lock", timeout=5, mode=0o600):
        if not file.exists() and not file.is_symlink():
            raise TurnConflict("Workflow node was removed. Refresh the node library.")
        if sha256(regular(file).read_text(encoding="utf-8").encode()).hexdigest() != expected:
            raise TurnConflict("Workflow node changed on disk. Reload its Python source before deleting.")
        file.unlink()
    return {"name": name}


def install_file(file, name, *, expected=None, loop=False):
    name = _name(name)
    if file.name != f"{name}.py":
        raise ArvexError("The workflow node filename must match its name.")
    item = _read(file, name, "local", source=True, loop=loop)
    if expected is not None and item["revision"] != expected:
        raise TurnConflict("Workflow node changed on disk. Reload before installing.")
    folder = installed_directory(loop=loop)
    private_directory(Registry().path)
    private_directory(folder.parent)
    private_directory(folder)
    destination = private_directory(_directory(folder / item["name"]))
    file = destination / (item["version"] + ".py")
    with FileLock(folder / ".wnodes.lock", timeout=5, mode=0o600):
        if file.exists() or file.is_symlink():
            installed = _read(file, item["name"], "installed", loop=loop)
            if installed["revision"] != item["revision"]:
                raise ArvexError("That version is installed with different code. Increase the node version before installing.")
            return installed
        write_text(file, item["source"])
        return _read(file, item["name"], "installed", loop=loop)


def install(root, name, *, expected=None, loop=False):
    return install_file(local_directory(root, loop=loop) / f"{_name(name)}.py", name, expected=expected, loop=loop)


def invoke(item, inputs, settings, *, timeout):
    from arvex_server.plugin_runtime import plugin_worker

    with TemporaryDirectory(prefix="arvex-wnode-") as directory:
        root = Path(directory)
        (root / "src").mkdir()
        (root / "src" / "workflow_node.py").write_text(item["source"], encoding="utf-8")
        request = {"api_version": API_VERSION, "stage": "agent_loop_node" if item["kind"].startswith("alnode:") else "workflow_node", "settings": settings,
                   "payload": {"type": item["name"], "inputs": inputs}, "arguments": {}}
        return plugin_worker(root, "workflow_node:run", [], request, timeout=timeout)


def run_fixture(root, name, fixture, *, loop=False):
    """Run a local Python node with explicit inputs in the isolated worker."""
    from jsonschema import Draft202012Validator
    from arvex.workflow_definition import typed
    from arvex_server.settings import read_json

    if regular(fixture).stat().st_size > 128_000:
        raise ArvexError("Fixture must be at most 128 KB.")
    data = read_json(fixture)
    if set(data) - {"inputs", "settings"} or not isinstance(data.get("inputs"), dict) or not isinstance(data.get("settings", {}), dict):
        raise ArvexError("Provide an inputs object and an optional settings object.")
    node = local(root, name, loop=loop)
    settings = {**node["defaults"], **data.get("settings", {})}
    error = next(Draft202012Validator(node["settings"]).iter_errors(settings), None)
    if error is not None:
        raise ArvexError(f"Node settings do not match the schema: {error.message}")

    def check_ports(values, ports, label):
        if (not isinstance(values, dict) or values.keys() != ports.keys()
                or any(not typed(values[key], type_) for key, type_ in ports.items())):
            raise ArvexError(f"Fixture {label} must match all declared node ports and types.")

    check_ports(data["inputs"], node["inputs"], "inputs")
    result = invoke(node, data["inputs"], settings, timeout=8)
    check_ports(result, node["outputs"], "outputs")
    return result
