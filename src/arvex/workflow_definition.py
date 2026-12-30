"""Portable workflow documents, shared validation, and expression evaluation."""

from collections import defaultdict, deque
from hashlib import sha256
import json
from pathlib import Path
import re

from filelock import FileLock
from jsonschema import Draft202012Validator

from arvex_server.registry import Registry, regular
from arvex_server.remote import TurnConflict
from arvex_server.settings import ArvexError, read_json, write_json
from arvex_server.structured import parse_json
from arvex_server.agent_resources import resource_path

VERSION = 1
NAMES = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")
TYPES = ("any", "string", "number", "boolean", "object", "array")
OPERATORS = {"eq": 2, "ne": 2, "lt": 2, "lte": 2, "gt": 2, "gte": 2, "and": 2, "or": 2,
             "not": 1, "add": 2, "concat": 2, "get": 2}
LIMITS = {"steps": (1, 2000, 100), "cycle_iterations": (1, 100, 8), "seconds": (1, 900, 120)}
EMPTY = {"type": "object", "additionalProperties": False}


def settings(properties, *required):
    return {**EMPTY, "properties": properties, "required": list(required)}


def string(**options):
    return {"type": "string", **options}


def integer(minimum, maximum):
    return {"type": "integer", "minimum": minimum, "maximum": maximum}


EXPRESSION = {}
ACTION_LIMITS = {"timeout": integer(1, 240), "retries": integer(0, 3)}
BUILTINS = {
    "Start": ({}, {"value": "any"}, EMPTY, {}),
    "End": ({"value": "any"}, {}, EMPTY, {}),
    "Agent": ({"message": "string"}, {"value": "string"},
              settings({"agent": string(title="Agent name", pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$"),
                        "model": string(maxLength=200), "instructions": string(maxLength=12000),
                        "context": integer(16000, 256000), "max_turns": integer(1, 32),
                        "tools": {"type": "array", "uniqueItems": True, "items": string()}, "timeout": integer(1, 240)}),
              {"max_turns": 8, "tools": []}),
    "Model": ({"message": "string"}, {"value": "string", "done": "boolean", "tool": "string", "arguments": "object"},
              settings({"model": string(maxLength=200), "instructions": string(maxLength=12000),
                        "tools": {"type": "array", "uniqueItems": True, "items": string()}, **ACTION_LIMITS}),
              {}),
    "Tool": ({"arguments": "object"}, {"value": "any"}, settings({"name": string(minLength=1), "timeout": integer(1, 240)}, "name"), {"name": ""}),
    "Condition": ({"value": "any"}, {"value": "boolean"}, settings({"expression": EXPRESSION}, "expression"),
                  {"expression": {"op": "eq", "args": [{"ref": "input.value"}, True]}}),
    "Transform": ({"value": "any"}, {"value": "any"}, settings({"expression": EXPRESSION}, "expression"),
                  {"expression": {"ref": "input.value"}}),
    "Approval": ({"value": "any"}, {"value": "any", "approved": "boolean"}, settings({"prompt": string(minLength=1, maxLength=1000)}, "prompt"),
                 {"prompt": "Continue this workflow?"}),
    "Subworkflow": ({"value": "any"}, {"value": "any"}, settings({"name": string(pattern=r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")}, "name"), {"name": ""}),
    "Fan-out": ({"value": "any"}, {"value": "any"}, settings({"join": string(minLength=1)}, "join"), {"join": ""}),
    "Join": ({"value": "any"}, {"value": "any"}, settings({"policy": {"enum": ["all", "any"]}, "conflicts": {"enum": ["error", "first", "last"]}}),
             {"policy": "all", "conflicts": "error"}),
}


def valid_name(value):
    return isinstance(value, str) and NAMES.fullmatch(value) is not None


def types_match(source, target):
    return source == target or "any" in (source, target)


def typed(value, type_):
    return (type_ == "any" or type_ == "string" and isinstance(value, str)
            or type_ == "number" and type(value) in (int, float)
            or type_ == "boolean" and type(value) is bool
            or type_ == "object" and isinstance(value, dict)
            or type_ == "array" and isinstance(value, list))


def port_types(value):
    return isinstance(value, dict) and len(value) <= 24 and all(valid_name(key) and kind in TYPES for key, kind in value.items())


def validate_plugin_nodes(value):
    if not isinstance(value, dict) or not 1 <= len(value) <= 16:
        raise ArvexError("Declare 1–16 workflow node types in plugin.json.")
    for key, item in value.items():
        if (not valid_name(key) or not isinstance(item, dict)
                or set(item) != {"label", "inputs", "outputs", "settings"}
                or not isinstance(item["label"], str) or not 1 <= len(item["label"]) <= 80
                or not port_types(item["inputs"]) or not port_types(item["outputs"])
                or not isinstance(item["settings"], dict) or item["settings"].get("type") != "object"):
            raise ArvexError(f"Invalid workflow plugin node definition for {key}.")
        def check_refs(schema):
            if isinstance(schema, dict):
                if "$ref" in schema or "$dynamicRef" in schema:
                    raise ArvexError("Workflow node settings schemas must be self-contained without schema references.")
                for field in schema.values():
                    check_refs(field)
            elif isinstance(schema, list):
                for field in schema:
                    check_refs(field)
        check_refs(item["settings"])
        try:
            Draft202012Validator.check_schema(item["settings"])
        except Exception as error:
            raise ArvexError(f"Invalid settings schema for {key}.") from error


def catalog(root=None, *, include_source=False):
    from .wnodes import library

    found = {kind: {"label": kind, "inputs": inputs, "outputs": outputs, "settings": schema, "defaults": defaults}
             for kind, (inputs, outputs, schema, defaults) in BUILTINS.items()}
    registry = Registry()
    for package, record in registry.entries()["plugin"].items():
        for version in record["versions"]:
            try:
                definition = registry.locate("plugin", package, version)
                manifest = read_json(regular(definition / "plugin.json"))
                if "workflow_node" not in manifest["capabilities"]:
                    continue
                validate_plugin_nodes(manifest.get("workflow_nodes"))
                for kind, spec in manifest["workflow_nodes"].items():
                    key = f"{package}:{kind}@{version}"
                    found[key] = {**spec, "plugin": package, "node_type": kind, "version": version,
                                  "permissions": manifest["permissions"]}
            except (ArvexError, OSError, KeyError):
                continue
    found.update(library(root, source=include_source)[0])
    return found


def node_ports(node, document, specs):
    name = node["type"]
    spec = specs.get(name, {})
    if name == "Start":
        return {}, {key: item["type"] for key, item in document["inputs"].items()}
    if name == "End":
        return {key: item["type"] for key, item in document["outputs"].items()}, {}
    if name == "Subworkflow" and node.get("ports"):
        return node["ports"]["inputs"], node["ports"]["outputs"]
    return spec.get("inputs", {}), spec.get("outputs", {})


def bounded_path(root, filename=None, *, legacy=False):
    if not legacy:
        return resource_path(root, "workflow", name=filename)
    if filename is None:
        filename = resource_path(root, "workflow").stem
    if not valid_name(filename):
        raise ArvexError("Workflow names use letters, digits, underscores, and hyphens.")
    folder = Path(root) / ("workflows" if legacy else "workflow")
    if folder.is_symlink():
        raise ArvexError("Workflow resources cannot be symbolic links.")
    return folder / f"{filename}.json"


def revision(document, *, execution=False):
    data = {key: value for key, value in document.items() if key != "layout"} if execution else document
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()).hexdigest()


def read(root, name=None):
    path = bounded_path(root, name)
    if not path.exists() and not path.is_symlink():
        path = bounded_path(root, path.stem, legacy=True)
        if path.stem in {"default", "loop"} and path.exists() and "version" not in read_json(regular(path)):
            return None
    if not path.exists() and not path.is_symlink():
        return None
    return read_file(path)


def read_file(path):
    try:
        document = parse_json(regular(path).read_text(encoding="utf-8"))
    except (ValueError, RecursionError):
        raise ArvexError("Workflow JSON must use unique keys and finite values.") from None
    check_shape(document)
    return document


def save(root, document, expected, *, name=None):
    check_shape(document)
    path = bounded_path(root, name)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    with FileLock(path.parent / f".{path.stem}.lock", timeout=5, mode=0o600):
        current = read(root, path.stem)
        if expected != (revision(current) if current is not None else None):
            raise TurnConflict("Workflow changed in another editor. Reload it before saving.")
        write_json(path, document)
    return revision(document)


def template(name):
    if name not in ("agent", "model-tool"):
        raise ArvexError("Choose the agent or model-tool template.")
    return read_json(Path(__file__).parent / "templates" / "workflows" / f"{name}.json")


def _list(document, field, maximum):
    value = document.get(field)
    if not isinstance(value, list) or len(value) > maximum or any(not isinstance(item, dict) for item in value):
        raise ArvexError(f"Workflow {field} must be a list of up to {maximum} objects.")
    return value


def _ports(value):
    return isinstance(value, dict) and len(value) <= 24 and all(
        valid_name(key) and isinstance(item, dict) and item.get("type") in TYPES
        and set(item) <= {"type", "default", "required"} and type(item.get("required", True)) is bool
        for key, item in value.items())


def _point(point):
    return isinstance(point, dict) and set(point) == {"x", "y"} and all(
        type(item) in (int, float) and -1_000_000 <= item <= 1_000_000 for item in point.values())


def check_shape(document):
    if not isinstance(document, dict) or type(document.get("version")) is not int or document["version"] != VERSION:
        raise ArvexError("Unsupported workflow schema version. This release supports version 1.")
    if set(document) != {"version", "inputs", "outputs", "nodes", "edges", "limits", "layout"}:
        raise ArvexError("Use the version 1 workflow fields: inputs, outputs, nodes, edges, limits, and layout.")
    try:
        if len(json.dumps(document, allow_nan=False).encode()) > 512_000:
            raise ArvexError("Workflow files are limited to 512 KB.")
    except (ValueError, RecursionError, TypeError):
        raise ArvexError("Workflow must contain finite values and valid JSON.") from None
    for field in ("inputs", "outputs"):
        if not _ports(document[field]):
            raise ArvexError(f"Invalid workflow {field}. Use named, typed ports.")
    for field, maximum in (("nodes", 100), ("edges", 300)):
        identifiers = set()
        for item in _list(document, field, maximum):
            identifier = item.get("id")
            if not valid_name(identifier) or identifier in identifiers:
                raise ArvexError(f"Workflow {field} need unique, stable IDs.")
            identifiers.add(identifier)
    for node in document["nodes"]:
        if (set(node) - {"id", "type", "label", "settings", "bindings", "assign", "ports"}
                or not isinstance(node.get("type"), str) or not 1 <= len(node["type"]) <= 140
                or not isinstance(node.get("label", ""), str)
                or any(not isinstance(node.get(field, {}), dict) for field in ("settings", "bindings", "assign"))
                or "ports" in node and (not isinstance(node["ports"], dict)
                    or set(node["ports"]) != {"inputs", "outputs"} or any(not port_types(ports) for ports in node["ports"].values()))):
            raise ArvexError(f"Invalid node record for {node['id']}.")
    for edge in document["edges"]:
        if (set(edge) - {"id", "from", "to", "out", "in", "when", "default", "error", "label"}
                or any(not valid_name(edge.get(field)) for field in ("from", "to", "out", "in"))
                or any(type(edge.get(flag, False)) is not bool for flag in ("default", "error"))
                or not isinstance(edge.get("label", ""), str)):
            raise ArvexError(f"Invalid edge record for {edge['id']}.")
    limits = document["limits"]
    if not isinstance(limits, dict) or set(limits) - set(LIMITS) or any(
        type(value) is not int or not LIMITS[key][0] <= value <= LIMITS[key][1] for key, value in limits.items()
    ):
        raise ArvexError("Invalid workflow limits.")
    layout = document["layout"]
    if (not isinstance(layout, dict) or set(layout) != {"nodes", "edges"}
            or any(not isinstance(layout[field], dict) for field in ("nodes", "edges"))
            or any(not valid_name(key) or not _point(point) for key, point in layout["nodes"].items())
            or any(not valid_name(key) or not isinstance(points, list) or len(points) > 24 or not all(_point(point) for point in points)
                   for key, points in layout["edges"].items())):
        raise ArvexError("Layout must contain node coordinates and ordered edge waypoints.")


def expression(value, scopes=None, depth=0):
    """Evaluate small JSON expressions without executing Python or traversing objects."""
    if depth > 12:
        raise ArvexError("Expression nesting is limited to 12 levels.")
    if type(value) is not dict:
        return value
    if set(value) == {"literal"}:
        return value["literal"]
    if "ref" in value:
        ref = value["ref"]
        if set(value) != {"ref"} or not isinstance(ref, str) or not re.fullmatch(
                r"(input|state|output|workflow)(\.[A-Za-z][A-Za-z0-9_-]{0,63}){1,5}", ref):
            raise ArvexError("References use input, state, output, or workflow followed by a named field.")
        if scopes is None:
            return None
        current = scopes
        for key in ref.split("."):
            if not isinstance(current, dict) or key not in current:
                raise ArvexError(f"Missing expression reference {ref}.")
            current = current[key]
        return current
    if "op" not in value:
        return value
    op, args = value["op"], value.get("args")
    if (set(value) != {"op", "args"} or not isinstance(op, str) or op not in OPERATORS
            or not isinstance(args, list) or len(args) != OPERATORS[op]):
        raise ArvexError("Use a supported expression operator with the required arguments.")
    args = [expression(item, scopes, depth + 1) for item in args]
    if scopes is None:
        return None
    a, *rest = args
    b = rest[0] if rest else None
    if op in ("eq", "ne"):
        return a == b if op == "eq" else a != b
    if op in ("and", "or", "not") and type(a) is bool and (op == "not" or type(b) is bool):
        return not a if op == "not" else (a and b if op == "and" else a or b)
    if op in ("lt", "lte", "gt", "gte", "add") and all(type(item) in (int, float) for item in args):
        return {"lt": lambda: a < b, "lte": lambda: a <= b, "gt": lambda: a > b, "gte": lambda: a >= b, "add": lambda: a + b}[op]()
    if op == "concat" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if op == "get" and isinstance(a, dict) and isinstance(b, str) and b in a:
        return a[b]
    raise ArvexError(f"Incompatible operands for expression operator {op}.")


def reachable(start, links):
    seen, pending = set(), deque([start])
    while pending:
        item = pending.popleft()
        if item not in seen:
            seen.add(item)
            pending.extend(links[item])
    return seen


def cyclic_nodes(links):
    return {node for node, targets in list(links.items()) if any(node in reachable(target, links) for target in targets)}


def validate(document, specs=None):
    check_shape(document)
    specs = catalog() if specs is None else specs
    diagnostics = []

    def report(message, *, node=None, edge=None):
        diagnostics.append({"message": message, "node": node, "edge": edge})

    def check_expression(value, **location):
        try:
            expression(value)
        except ArvexError as error:
            report(str(error), **location)

    nodes = {item["id"]: item for item in document["nodes"]}
    starts = [item["id"] for item in nodes.values() if item["type"] == "Start"]
    ends = [item["id"] for item in nodes.values() if item["type"] == "End"]
    if len(starts) != 1 or not ends:
        report("Add exactly one Start and at least one End node.")
    for field in ("inputs", "outputs"):
        for key, item in document[field].items():
            if "default" in item and not typed(item["default"], item["type"]):
                report(f"Default for {field}.{key} must have type {item['type']}.")

    outgoing, incoming, links, predecessors, normal_links = (defaultdict(list) for _ in range(5))
    for edge in document["edges"]:
        identifier, source, target = edge["id"], nodes.get(edge["from"]), nodes.get(edge["to"])
        if source is None or target is None:
            report("Reconnect this edge to existing nodes.", edge=identifier)
            continue
        _, source_ports = node_ports(source, document, specs)
        target_ports, _ = node_ports(target, document, specs)
        from_type = "object" if edge.get("error") and edge["out"] == "error" else source_ports.get(edge["out"])
        to_type = target_ports.get(edge["in"])
        if not from_type or not to_type or not types_match(from_type, to_type):
            report(f"Incompatible connection {edge['out']} ({from_type or 'missing'}) → {edge['in']} ({to_type or 'missing'}).", edge=identifier)
        outgoing[source["id"]].append(edge)
        incoming[target["id"]].append(edge)
        links[source["id"]].append(target["id"])
        predecessors[target["id"]].append(source["id"])
        if not edge.get("error"):
            normal_links[source["id"]].append(target["id"])
        if "when" in edge:
            check_expression(edge["when"], edge=identifier)
        if edge.get("default") and "when" in edge or edge.get("error") and (edge.get("default") or "when" in edge or edge["out"] != "error"):
            report("Use separate conditional, default, and error edges.", edge=identifier)

    join_ids = defaultdict(list)
    for node in nodes.values():
        identifier, kind = node["id"], node["type"]
        spec = specs.get(kind)
        inputs, outputs = node_ports(node, document, specs)
        config = node.get("settings", {})
        if spec is None:
            report(f"Install the exact dependency for node type {kind}.", node=identifier)
        else:
            if any(spec.get("permissions", {}).values()):
                report("This plugin requests permissions unavailable to the isolated workflow worker.", node=identifier)
            for problem in Draft202012Validator(spec["settings"]).iter_errors(config):
                field = ".".join(map(str, problem.path)) or "settings"
                report(f"{field}: {problem.message}", node=identifier)
        if kind in ("Condition", "Transform") and "expression" in config:
            check_expression(config["expression"], node=identifier)
        bindings = node.get("bindings", {})
        for key, value in bindings.items():
            if key not in inputs:
                report(f"Input binding names an unknown port '{key}'.", node=identifier)
            check_expression(value, node=identifier)
        for key, value in node.get("assign", {}).items():
            if not valid_name(key):
                report(f"Invalid state key '{key}'.", node=identifier)
            check_expression(value, node=identifier)
        for port in inputs:
            optional = kind == "End" and ("default" in document["outputs"][port] or not document["outputs"][port].get("required", True))
            if port not in bindings and not optional and (not incoming[identifier] or any(edge["in"] != port for edge in incoming[identifier])):
                report(f"Bind required input '{port}' for every incoming route.", node=identifier)
        normal = [edge for edge in outgoing[identifier] if not edge.get("error")]
        errors = [edge for edge in outgoing[identifier] if edge.get("error")]
        if len(errors) > 1:
            report("Connect at most one error edge per node.", node=identifier)
        if kind != "End" and not normal:
            report("Connect an outgoing route.", node=identifier)
        if kind == "End" and outgoing[identifier] or kind == "Start" and incoming[identifier]:
            report("Start cannot have incoming edges and End cannot have outgoing edges.", node=identifier)
        if kind == "Fan-out":
            join = config.get("join")
            if not isinstance(join, str) or nodes.get(join, {}).get("type") != "Join":
                report("Choose an existing Join node for this fan-out.", node=identifier)
            else:
                join_ids[join].append(identifier)
                if any(join not in reachable(edge["to"], normal_links) for edge in normal):
                    report("Every fan-out route must be able to reach its Join.", node=identifier)
            if len(normal) < 2 or any("when" in edge or edge.get("default") for edge in normal):
                report("Fan-out needs at least two unconditional branches.", node=identifier)
        elif len(normal) > 1:
            unconditional = [edge for edge in normal if "when" not in edge and not edge.get("default")]
            conditions = [json.dumps(edge["when"], sort_keys=True) for edge in normal if "when" in edge]
            if unconditional or sum(edge.get("default", False) for edge in normal) > 1 or len(conditions) != len(set(conditions)):
                report("Use distinct conditions with at most one default, or use a Fan-out node.", node=identifier)
    for identifier, node in nodes.items():
        if node["type"] == "Join" and len(join_ids[identifier]) != 1:
            report("Connect this Join to exactly one Fan-out.", node=identifier)
    if len(starts) == 1:
        visited = reachable(starts[0], links)
        exits = set().union(*(reachable(end, predecessors) for end in ends))
        cycles = cyclic_nodes(links)
        for identifier in nodes:
            if identifier not in visited:
                report("Node is unreachable from Start.", node=identifier)
            elif identifier not in exits:
                message = "This cycle has no exit to End." if identifier in cycles else "No route from this node reaches End."
                report(message, node=identifier)
    return diagnostics
