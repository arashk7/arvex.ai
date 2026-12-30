"""Validate the bounded model, tool, review and reply graph before running it."""

from pathlib import Path
from time import monotonic

from .settings import ArvexError, read_json
from .agent_resources import manifest, resource_path, validate_references


NODES = {
    "start": ("Request", "Start a run with the current request.", 26, 160),
    "model": ("Model step", "Choose a validated action, draft, or final answer.", 244, 142),
    "tool": ("Tool action", "Execute the selected action under its existing permissions.", 524, 82),
    "observe": ("Observation", "Record the result as evidence and follow the next connection.", 524, 328),
    "reply": ("Reply", "Return the model’s final answer.", 244, 350),
    "review": ("Human review", "Ask before dispatch and follow the approval or denial connection.", 524, 190),
    "stop": ("Stop", "Return a configured message and end the run.", 524, 446),
}
WIRES = {
    "start": {"next": ("model",)},
    "model": {"action": ("tool", "review", "stop"), "draft": ("model", "stop"), "final": ("reply", "stop")},
    "tool": {"result": ("observe", "stop")},
    "observe": {"next": ("model", "stop")},
    "review": {"approved": ("tool", "stop"), "denied": ("observe", "stop")},
}
PORT_LABELS = {"next": "Next", "action": "Tool action", "draft": "Draft", "final": "Final answer", "result": "Result",
               "approved": "Approved", "denied": "Denied"}
CORE = frozenset(("start", "model"))
TRANSFORMS = {"model": ("draft", "final"), "tool": ("result",), "observe": ("next",)}
MAX_SCRIPTS = 16


def catalog():
    return {"nodes": {kind: {"label": label, "description": description, "x": x, "y": y}
                      for kind, (label, description, x, y) in NODES.items()}, "wires": WIRES,
            "port_labels": PORT_LABELS, "required": sorted(CORE), "transforms": TRANSFORMS, "max_scripts": MAX_SCRIPTS}


def default_graph():
    return {"nodes": [{"id": kind, "x": NODES[kind][2], "y": NODES[kind][3]}
                      for kind in ("start", "model", "tool", "observe", "reply")],
            "edges": [{"from": source, "out": port, "to": target} for source, port, target in (
                ("start", "next", "model"), ("model", "action", "tool"), ("model", "draft", "model"),
                ("model", "final", "reply"), ("tool", "result", "observe"), ("observe", "next", "model"))]}


def _end(routes, scripts, target):
    seen = set()
    while target in scripts:
        if target in seen:
            raise ArvexError("A Python Loop route cannot cycle before reaching a built-in node.")
        seen.add(target)
        target = routes.get((target, "next"))
    return target


def validate_graph(graph, specs=None):
    from arvex.workflow_definition import valid_name

    if (not isinstance(graph, dict) or set(graph) != {"nodes", "edges"} or not isinstance(graph["nodes"], list)
            or not isinstance(graph["edges"], list) or len(graph["nodes"]) > len(NODES) + MAX_SCRIPTS
            or len(graph["edges"]) > 9 + MAX_SCRIPTS):
        raise ArvexError("Provide a bounded Loop graph with nodes and connections.")
    nodes, scripts = set(), {}
    for node in graph["nodes"]:
        if not isinstance(node, dict) or set(node) - {"id", "x", "y", "message", "type", "settings", "output"}:
            raise ArvexError("Invalid Loop graph node.")
        identifier = node.get("id")
        if (not valid_name(identifier) or identifier in nodes
                or any(type(node.get(axis)) is not int or not 0 <= node[axis] <= 1600 for axis in ("x", "y"))):
            raise ArvexError("Choose a unique Loop node and a position on the canvas.")
        if identifier in NODES:
            if set(node) & {"type", "settings", "output"}:
                raise ArvexError("Python settings apply only to Python Loop nodes.")
        else:
            kind = node.get("type")
            if (not isinstance(kind, str) or not kind.startswith(("alnode:local:", "alnode:installed:"))
                    or not isinstance(node.get("settings", {}), dict) or not valid_name(node.get("output", "value"))):
                raise ArvexError("Choose a Python Loop node and its output port.")
            if specs is not None:
                from jsonschema import Draft202012Validator

                spec = specs.get(kind)
                if spec is None:
                    raise ArvexError(f"Missing Python Loop node {kind}.")
                if node.get("output", "value") not in spec["outputs"]:
                    raise ArvexError(f"Select an output from {spec['label']}.")
                error = next(Draft202012Validator(spec["settings"]).iter_errors(node.get("settings", {})), None)
                if error is not None:
                    raise ArvexError(f"{spec['label']}: {error.message}")
            scripts[identifier] = node
        if "message" in node and (identifier != "stop" or not isinstance(node["message"], str)
                                  or not 1 <= len(node["message"].strip()) <= 2000):
            raise ArvexError("A Stop message must be between 1 and 2,000 characters.")
        nodes.add(identifier)
    if not CORE <= nodes or len(scripts) > MAX_SCRIPTS:
        raise ArvexError("The Loop requires Request, Model step, and at most 16 Python nodes.")
    routes = {}
    for edge in graph["edges"]:
        if not isinstance(edge, dict) or set(edge) != {"from", "out", "to"} or not all(isinstance(value, str) for value in edge.values()):
            raise ArvexError("Invalid Loop connection.")
        source, port, target = edge["from"], edge["out"], edge["to"]
        allowed = (port == "next" if source in scripts else target in WIRES.get(source, {}).get(port, ())
                   or target in scripts and port in TRANSFORMS.get(source, ()))
        if source not in nodes or target not in nodes or not allowed or (source, port) in routes:
            raise ArvexError("Connect each output to one compatible Loop node.")
        routes[source, port] = target
    for (source, port), target in routes.items():
        if source in NODES and target in scripts and _end(routes, scripts, target) not in WIRES[source][port]:
            raise ArvexError(f"Connect the Python route from {NODES[source][0]} → {PORT_LABELS[port]} to a compatible built-in node.")
    pending, visited = ["start"], set()
    while pending:
        source = pending.pop()
        if source in visited:
            continue
        visited.add(source)
        for port in (("next",) if source in scripts else WIRES.get(source, {})):
            if (source, port) not in routes:
                label = NODES[source][0] if source in NODES else source
                raise ArvexError(f"Connect {label} → {PORT_LABELS[port]} before saving.")
            pending.append(routes[source, port])
    return graph


def node_library(root, *, source=False):
    from arvex.wnodes import library

    return library(root, source=source, loop=True)


def graph_path(root: Path, *, name=None, data=None):
    return resource_path(root, "loop", name=name, data=data)


def read_graph(root, *, name=None, data=None):
    from .registry import regular

    data = manifest(root) if data is None else data
    path = graph_path(root, name=name, data=data)
    if path.exists() or name is not None or "loop" in validate_references(data):
        return validate_graph(read_json(regular(path)))
    if "loop" in data:
        return validate_graph(data["loop"])
    legacy = root / "workflows" / "loop.json"
    if legacy.parent.is_symlink() or legacy.is_symlink():
        raise ArvexError("Loop graph files cannot be symbolic links.")
    return validate_graph(read_json(regular(legacy))) if legacy.exists() else default_graph()


class LoopPlan:
    def __init__(self, root=None, *, graph=None):
        if graph is None:
            graph = read_graph(root) if root is not None else default_graph()
        self.scripts = {node["id"]: node for node in validate_graph(graph)["nodes"] if "type" in node}
        self.specs = node_library(root, source=True)[0] if self.scripts else {}
        if self.scripts:
            validate_graph(graph, self.specs)
        self.routes = {(edge["from"], edge["out"]): edge["to"] for edge in graph["edges"]}
        stop = next((node for node in graph["nodes"] if node["id"] == "stop"), {})
        self.stop_message = stop.get("message", "The configured Loop stopped this run.")

    def follow(self, source, port, value, *, deadline):
        from arvex.wnodes import invoke
        from arvex.workflow_definition import typed
        from .profiler import update

        target = self.routes.get((source, port))
        while target in self.scripts:
            node = self.scripts[target]
            spec = self.specs[node["type"]]
            name, kind = next(iter(spec["inputs"].items()))
            if not typed(value, kind):
                raise ArvexError(f"{spec['label']} needs a {kind} input for {name}.")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ArvexError("The run reached its time limit before the Python Loop node.")
            update(stage="Running Python", node=spec["label"])
            result = invoke(spec, {name: value}, node.get("settings", {}), timeout=min(remaining, 20))
            outputs = spec["outputs"]
            if (not isinstance(result, dict) or result.keys() != outputs.keys()
                    or any(not typed(result[key], kind) for key, kind in outputs.items())):
                raise ArvexError(f"{spec['label']} must return all declared outputs with their specified types.")
            value = result[node.get("output", "value")]
            target = self.routes[target, "next"]
        if source == "model" and port in ("draft", "final") and (not isinstance(value, str) or not value.strip() or len(value) > 12000):
            raise ArvexError("A Python Loop node must pass 1–12,000 characters to a model draft or reply.")
        return target, value

    def observation(self, value, *, after_tool, deadline):
        target, value = self.follow("tool", "result", value, deadline=deadline) if after_tool else ("observe", value)
        if target == "observe":
            target, value = self.follow("observe", "next", value, deadline=deadline)
        return value, target == "stop"

    def stop_after(self, node):
        if self.routes.get((node, "result" if node == "tool" else "next")) == "stop":
            return True
        return self.routes.get((node, "result")) == "observe" and self.routes.get(("observe", "next")) == "stop"
