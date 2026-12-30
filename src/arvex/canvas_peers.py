"""Expose definitions placed on the current graph as scoped delegation templates."""

from dataclasses import dataclass, replace

from arvex_server.agent import agent_names, load_agent as load_native
from arvex_server.registry import regular
from arvex_server.settings import ArvexError, read_json

from .canvas import Canvas
from .config import Definition, load_agent
from .tools import AgentTool


def portable_peers(project):
    canvas = Canvas(project)
    peers = {}
    reserved = set(agent_names(project))
    for node in canvas.nodes():
        if node["kind"] == "agent":
            name = node["name"]
            if name in peers or name in reserved:
                name += "_" + node["id"]
            peers[name] = node
    return peers


def native_template(parent, name):
    """Use a portable peer's instructions inside the native worker harness."""
    if not isinstance(name, str):
        raise ArvexError("Choose an agent template by name.")
    if name in agent_names(parent.project):
        return load_native(name, parent.project)
    node = portable_peers(parent.project).get(name)
    if node is None:
        raise ArvexError("Choose an agent template on this graph.")
    path, _ = Canvas(parent.project).resolve(node["source"], node["agent_id"])
    definition = load_agent(path)
    info = path.stat()
    return replace(parent, path=path, name=name, instructions=definition.instructions,
                   identity=(info.st_dev, info.st_ino), instance=None)


@dataclass(frozen=True)
class NativePeerTool(AgentTool):
    def template(self):
        data = read_json(regular(self.agent_path / "agent.json"))
        return Definition(self.agent_path, data, regular(self.agent_path / "instructions.md").read_text(encoding="utf-8"), {})


def with_canvas_peers(agent, canvas):
    tools = dict(agent.tools)
    schema = {"type": "object", "properties": {"task": {"type": "string", "maxLength": 4000}},
              "required": ["task"], "additionalProperties": False}

    def add(name, path, kind):
        key = "ask_" + name
        while key in tools:
            key += "_peer"
        tools[key] = kind(key, f"Ask a fresh instance of {name} a question or delegate a task. Its answer returns here.",
                          schema, True, "ask", path)

    for name, node in portable_peers(canvas.directory).items():
        try:
            path, _ = canvas.resolve(node["source"], node["agent_id"])
        except (OSError, ArvexError):
            continue
        add(name, path, AgentTool)
    for name in agent_names(canvas.directory):
        peer = load_native(name, canvas.directory)
        if (peer.path / "instructions.md").is_file():
            add(name, peer.path, NativePeerTool)
    return replace(agent, tools=tools)
