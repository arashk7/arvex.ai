"""Typed, executable ports and components for each agent workflow."""

from collections import Counter
from hashlib import sha256
import json
import re

from .models import MODEL_TIERS
from .settings import ArvexError, read_json, write_json

TRIGGERS = ("chat", "telegram")
CAPABILITIES = ("memory", "skills", "filesystem", "terminal", "mcp", "planning", "delegation")
BLOCKABLE = ("terminal", "mcp", "delegation")
CUSTOM_KINDS = ("instructions", "harness", "guardrails", "review", "tracing")
PORTS = {
    "triggers": {"name": "Triggers", "direction": "in", "min": 1, "max": None, "kinds": TRIGGERS},
    "model": {"name": "Model", "direction": "in", "min": 1, "max": 1, "kinds": ("model",)},
    "harness": {"name": "Harness", "direction": "in", "min": 0, "max": 1, "kinds": ("harness",)},
    "context": {"name": "Context", "direction": "in", "min": 0, "max": None,
                "kinds": ("memory", "skills", "instructions")},
    "policy": {"name": "Policy", "direction": "in", "min": 0, "max": None,
               "kinds": ("guardrails", "review")},
    "reply": {"name": "Reply", "direction": "out", "min": 1, "max": 1, "kinds": ("reply",)},
    "tools": {"name": "Tools", "direction": "out", "min": 0, "max": None,
              "kinds": ("filesystem", "terminal", "mcp")},
    "orchestration": {"name": "Orchestration", "direction": "out", "min": 0, "max": None,
                      "kinds": ("planning", "delegation")},
    "assurance": {"name": "Run checks & tracing", "direction": "out", "min": 0, "max": None,
                  "kinds": ("checks", "tracing")},
}
PORT_FOR = {kind: port for port, spec in PORTS.items() for kind in spec["kinds"]}
DEFAULT_POSITIONS = {
    "agent": (333, 115), "chat": (48, 28), "telegram": (48, 102), "model": (48, 176),
    "harness": (48, 250), "memory": (48, 324), "skills": (48, 398),
    "reply": (746, 28), "filesystem": (746, 102), "terminal": (746, 176), "mcp": (746, 250),
    "planning": (746, 324), "delegation": (746, 398), "tracing": (746, 472),
}
LEGACY_POSITIONS = {
    "chat": (42, 70), "telegram": (42, 163), "model": (285, 116), "reply": (530, 116),
    "memory": (42, 326), "skills": (222, 326), "filesystem": (402, 326), "terminal": (582, 326),
    "mcp": (762, 326), "planning": (132, 426), "delegation": (672, 426),
}
LIMITS = {"max_model_calls": (1, 32), "context_limit": (16_000, 256_000), "timeout_seconds": (10, 240)}
MAX_NODES = 64


def catalog():
    return {"ports": PORTS, "custom_kinds": CUSTOM_KINDS, "max_nodes": MAX_NODES}


def node_id(node):
    return node.get("id", node["kind"])


def component_edge(kind, identifier):
    return [identifier, "agent"] if PORTS[PORT_FOR[kind]]["direction"] == "in" else ["agent", identifier]


def default_graph():
    return {"version": 2,
            "nodes": [{"kind": kind, "x": x, "y": y} for kind, (x, y) in DEFAULT_POSITIONS.items()],
            "edges": [component_edge(kind, kind) for kind in DEFAULT_POSITIONS if kind != "agent"]}


def validate_component(node):
    if not isinstance(node, dict) or not isinstance(node.get("kind"), str):
        raise ArvexError("Choose a workflow component type.")
    kind = node["kind"]
    if kind != "agent" and kind not in PORT_FOR:
        raise ArvexError("Choose a workflow component type.")
    fields = {"kind", "x", "y"}
    if "id" in node:
        if (kind not in CUSTOM_KINDS or not isinstance(node["id"], str)
                or re.fullmatch(r"custom-[a-f0-9]{32}", node["id"]) is None):
            raise ArvexError("Use a unique ID for each custom component.")
        fields |= {"id", "name"}
        name = node.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80 or not name.isprintable():
            raise ArvexError("Give each custom component a name of 1–80 printable characters.")
    elif kind == "instructions":
        raise ArvexError("Create an Instructions component from the custom component menu.")
    if kind in ("model", "instructions"):
        fields.add("instructions")
        instructions = node.get("instructions", "")
        if not isinstance(instructions, str) or len(instructions) > 4000:
            raise ArvexError("Enter up to 4,000 workflow instruction characters per component.")
    if kind == "model":
        fields.add("tier")
        if node.get("tier", "") not in ("", *MODEL_TIERS):
            raise ArvexError("Choose a supported model tier.")
    if kind == "harness":
        fields.update(LIMITS)
        for field in node.keys() & LIMITS.keys():
            low, high = LIMITS[field]
            if type(node[field]) is not int or not low <= node[field] <= high:
                raise ArvexError(f"{field} must be an integer between {low:,} and {high:,}.")
    if kind == "guardrails":
        fields.add("block")
        blocked = node.get("block", [])
        if (not isinstance(blocked, list) or len(blocked) > len(BLOCKABLE)
                or any(not isinstance(tool, str) or tool not in BLOCKABLE for tool in blocked)
                or len(blocked) != len(set(blocked))):
            raise ArvexError("Select workflow tool restrictions from the guardrails component.")
    if kind == "tracing":
        fields.add("record_actions")
        if type(node.get("record_actions", True)) is not bool:
            raise ArvexError("Choose whether to record actions in the run trace.")
    if node.keys() - fields or any(type(node.get(axis)) is not int or not 0 <= node[axis] <= 2400 for axis in ("x", "y")):
        raise ArvexError("Use the supported component fields and place each component within the canvas.")


def validate_graph(graph):
    if (not isinstance(graph, dict) or set(graph) != {"version", "nodes", "edges"}
            or type(graph["version"]) is not int or graph["version"] != 2
            or not isinstance(graph["nodes"], list) or not isinstance(graph["edges"], list)
            or not 1 <= len(graph["nodes"]) <= MAX_NODES or len(graph["edges"]) >= len(graph["nodes"])):
        raise ArvexError("Provide a workflow with a valid component list and connections.")
    nodes = {}
    for node in graph["nodes"]:
        validate_component(node)
        identifier = node_id(node)
        if identifier in nodes:
            raise ArvexError("Each workflow component must have a unique ID.")
        nodes[identifier] = node
    if "agent" not in nodes:
        raise ArvexError("Include the Agent node in the workflow.")
    connected = set()
    counts = Counter()
    for edge in graph["edges"]:
        if (not isinstance(edge, list) or len(edge) != 2
                or any(not isinstance(endpoint, str) or endpoint not in nodes for endpoint in edge)
                or edge.count("agent") != 1):
            raise ArvexError("Connect each workflow component to the Agent node.")
        identifier = edge[0] if edge[1] == "agent" else edge[1]
        kind = nodes[identifier]["kind"]
        if edge != component_edge(kind, identifier) or identifier in connected:
            raise ArvexError("Connect each component once on the matching Agent port.")
        counts[PORT_FOR[kind]] += 1
        connected.add(identifier)
    for port, spec in PORTS.items():
        count = counts[port]
        if count < spec["min"]:
            raise ArvexError(f"Connect at least {spec['min']} component to the Agent’s {spec['name']} port.")
        if spec["max"] is not None and count > spec["max"]:
            raise ArvexError(f"Connect only one component to the Agent’s {spec['name']} port.")
    return graph


def migrate_graph(graph):
    if not isinstance(graph, dict) or set(graph) != {"nodes", "edges"}:
        return graph
    if not isinstance(graph["nodes"], list) or not isinstance(graph["edges"], list):
        return graph
    old_kinds = {*TRIGGERS, *CAPABILITIES, "model", "reply", "computer"}
    if (any(not isinstance(node, dict) or not isinstance(node.get("kind"), str) or node["kind"] not in old_kinds
            or any(type(node.get(axis)) is not int or not 0 <= node[axis] <= 2400 for axis in ("x", "y"))
            for node in graph["nodes"])
            or any(not isinstance(edge, list) or len(edge) != 2
                   or any(not isinstance(key, str) or key not in old_kinds for key in edge) for edge in graph["edges"])):
        return graph
    nodes = [{"kind": "agent", "x": DEFAULT_POSITIONS["agent"][0], "y": DEFAULT_POSITIONS["agent"][1]}]
    for node in graph["nodes"]:
        kind = node["kind"]
        if kind != "computer":
            x, y = DEFAULT_POSITIONS[kind]
            previous_x, previous_y = LEGACY_POSITIONS[kind]
            nodes.append({**node, "x": max(0, min(2400, x + node["x"] - previous_x)),
                          "y": max(0, min(2400, y + node["y"] - previous_y))})
    edges = []
    for source, target in graph["edges"]:
        if source == "computer" and target == "model":
            continue
        if source in TRIGGERS and target == "model":
            edges.append([source, "agent"])
        elif source == "model" and target in (*CAPABILITIES, "reply"):
            edges.append(component_edge(target, target))
        else:
            raise ArvexError("The legacy workflow contains an invalid connection.")
    if ["computer", "model"] in graph["edges"] and not any(source in TRIGGERS for source, _ in edges):
        if not any(node["kind"] == "chat" for node in nodes):
            x, y = DEFAULT_POSITIONS["chat"]
            nodes.append({"kind": "chat", "x": x, "y": y})
        edges.insert(0, ["chat", "agent"])
    if any(["agent", "reply"] == edge for edge in edges):
        edges.insert(0, ["model", "agent"])
    return {"version": 2, "nodes": nodes, "edges": edges}


def graph_from_settings(settings):
    return validate_graph(migrate_graph(settings["agent_graph"])) if "agent_graph" in settings else default_graph()


def revision(graph):
    return sha256(json.dumps(graph, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def read_graph(agent):
    graph = graph_from_settings(workflow_settings(agent))
    return {"graph": graph, "revision": revision(graph)}


def save_graph(agent, graph, expected):
    from .remote import TurnConflict

    graph = validate_graph(migrate_graph(graph))
    with agent.definition_lock():
        agent.check_identity()
        path = agent.path / "agent.json"
        settings = read_json(path)
        if expected != revision(graph_from_settings(workflow_settings(agent, settings))):
            raise TurnConflict("This workflow changed in another window. Reload it before saving.")
        if agent.packaged:
            destination = agent.path / "workflows"
            if destination.is_symlink() or (destination / "default.json").is_symlink():
                raise ArvexError("Workflow resources cannot be symbolic links.")
            destination.mkdir(exist_ok=True, mode=0o700)
            write_json(destination / "default.json", graph)
        else:
            settings["agent_graph"] = graph
            write_json(path, settings)
    return {"graph": graph, "revision": revision(graph)}


def workflow_settings(agent, settings=None):
    settings = read_json(agent.path / "agent.json") if settings is None else settings
    if agent.packaged:
        path = agent.path / "workflows" / "default.json"
        if path.is_symlink() or path.parent.is_symlink():
            raise ArvexError("Workflow resources cannot be symbolic links.")
        if path.exists():
            return {**settings, "agent_graph": read_json(path)}
    return settings


def graph_checks(agent, cases=None):
    path = agent.path / "agent.json"
    if cases is None:
        return [case for case in read_json(path).get("graph_checks", []) if case.get("trigger") != "computer"]
    with agent.definition_lock():
        agent.check_identity()
        settings = read_json(path)
        settings["graph_checks"] = cases
        write_json(path, settings)
    return cases


class AgentGraph:
    def __init__(self, settings):
        self.graph = graph_from_settings(settings)
        attached = {endpoint for edge in self.graph["edges"] for endpoint in edge}
        self.components = {}
        for node in self.graph["nodes"]:
            if node_id(node) in attached:
                self.components.setdefault(node["kind"], []).append(node)
        self.model = self.components["model"][0]
        self.settings = settings
        self.blocked = {kind for component in self.components.get("guardrails", ()) for kind in component.get("block", ())}

    def accepts(self, channel):
        return self.connected("telegram" if channel == "telegram" else "chat")

    def connected(self, kind):
        return kind in self.components

    def allows(self, capability):
        if not self.connected(capability) or capability in self.blocked:
            return False
        return {
            "filesystem": self.settings.get("file_access", "none") in ("read", "write"),
            "terminal": self.settings.get("terminal_access") is True,
            "mcp": bool(self.settings.get("mcp_servers")),
            "planning": self.settings.get("planning_enabled", False),
            "delegation": self.settings.get("subagents_enabled", True),
        }.get(capability, True)

    def capabilities(self, channel):
        if not self.accepts(channel):
            return frozenset()
        return frozenset(kind for kind in CAPABILITIES if self.allows(kind))

    def budget(self, field, default):
        limit = self.settings.get(field, default)
        if components := self.components.get("harness"):
            return min(limit, components[0].get(field, limit))
        return limit

    def instruction_blocks(self):
        return [node["instructions"].strip() for node in (self.model, *self.components.get("instructions", ()))
                if node.get("instructions", "").strip()]

    def run_checks(self, channel):
        if self.connected("checks"):
            trigger = "telegram" if channel == "telegram" else "chat"
            cases = [case for case in self.settings.get("graph_checks", ()) if case["trigger"] == trigger]
            failures = [case["name"] for case in self.evaluate(cases)["cases"] if not case["passed"]]
            if failures:
                raise ArvexError("Workflow routing checks failed: " + ", ".join(failures))

    def evaluate(self, cases):
        results = []
        for case in cases:
            trigger = case["trigger"]
            actual = sorted(self.capabilities(trigger))
            expected = sorted(set(case["capabilities"]))
            results.append({**case, "actual_enabled": self.accepts(trigger), "actual_capabilities": actual,
                            "passed": self.accepts(trigger) == case["enabled"] and expected == actual})
        return {"revision": revision(self.graph), "passed": all(item["passed"] for item in results), "cases": results}


def requires_review(settings):
    return "agent_graph" in settings and AgentGraph(settings).connected("review")


def effective_approval_mode(settings):
    mode = settings.get("approval_mode", "ask")
    return "ask" if mode == "always" and requires_review(settings) else mode
