"""Validate the bounded model, tool, review and reply graph before running it."""

from pathlib import Path

from .settings import ArvexError, read_json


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


def catalog():
    return {"nodes": {kind: {"label": label, "description": description, "x": x, "y": y}
                      for kind, (label, description, x, y) in NODES.items()}, "wires": WIRES,
            "port_labels": PORT_LABELS, "required": sorted(CORE)}


def default_graph():
    return {"nodes": [{"id": kind, "x": NODES[kind][2], "y": NODES[kind][3]}
                      for kind in ("start", "model", "tool", "observe", "reply")],
            "edges": [{"from": source, "out": port, "to": target} for source, port, target in (
                ("start", "next", "model"), ("model", "action", "tool"), ("model", "draft", "model"),
                ("model", "final", "reply"), ("tool", "result", "observe"), ("observe", "next", "model"))]}


def validate_graph(graph):
    if (not isinstance(graph, dict) or set(graph) != {"nodes", "edges"} or not isinstance(graph["nodes"], list)
            or not isinstance(graph["edges"], list) or len(graph["nodes"]) > len(NODES) or len(graph["edges"]) > 8):
        raise ArvexError("Provide a bounded Loop graph with nodes and connections.")
    nodes = set()
    for node in graph["nodes"]:
        if not isinstance(node, dict) or set(node) - {"id", "x", "y", "message"}:
            raise ArvexError("Invalid Loop graph node.")
        kind = node.get("id")
        if (not isinstance(kind, str) or kind not in NODES or kind in nodes
                or any(type(node.get(axis)) is not int or not 0 <= node[axis] <= 1600 for axis in ("x", "y"))):
            raise ArvexError("Choose a unique Loop node and a position on the canvas.")
        if "message" in node and (kind != "stop" or not isinstance(node["message"], str)
                                  or not 1 <= len(node["message"].strip()) <= 2000):
            raise ArvexError("A Stop message must be between 1 and 2,000 characters.")
        nodes.add(kind)
    if not CORE <= nodes:
        raise ArvexError("The Loop requires a Request node and a Model step.")
    routes = {}
    for edge in graph["edges"]:
        if not isinstance(edge, dict) or set(edge) != {"from", "out", "to"} or not all(isinstance(value, str) for value in edge.values()):
            raise ArvexError("Invalid Loop connection.")
        source, port, target = edge["from"], edge["out"], edge["to"]
        if (source not in nodes or target not in nodes or target not in WIRES.get(source, {}).get(port, ())
                or (source, port) in routes):
            raise ArvexError("Connect each output to one compatible Loop node.")
        routes[source, port] = target
    pending, visited = ["start"], set()
    while pending:
        source = pending.pop()
        if source in visited:
            continue
        visited.add(source)
        for port in WIRES.get(source, {}):
            if (source, port) not in routes:
                raise ArvexError(f"Connect {NODES[source][0]} → {PORT_LABELS[port]} before saving.")
            pending.append(routes[source, port])
    return graph


def graph_path(root: Path):
    parent = root / "workflows"
    path = parent / "loop.json"
    if parent.is_symlink() or path.is_symlink():
        raise ArvexError("Loop graph files cannot be symbolic links.")
    return path


def read_graph(root):
    from .registry import regular

    path = graph_path(root)
    return validate_graph(read_json(regular(path))) if path.exists() else default_graph()


class LoopPlan:
    def __init__(self, root):
        graph = read_graph(root)
        self.routes = {(edge["from"], edge["out"]): edge["to"] for edge in graph["edges"]}
        stop = next((node for node in graph["nodes"] if node["id"] == "stop"), {})
        self.stop_message = stop.get("message", "The configured Loop stopped this run.")

    def stop_after(self, node):
        if self.routes.get((node, "result" if node == "tool" else "next")) == "stop":
            return True
        return self.routes.get((node, "result")) == "observe" and self.routes.get(("observe", "next")) == "stop"
