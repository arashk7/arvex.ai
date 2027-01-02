"""Ready-made agent types. Each one expands into an ordinary, fully editable agent package."""

import json
from pathlib import Path
from uuid import uuid4

from arvex_server.settings import ArvexError


ROOT = Path(__file__).with_name("templates") / "agents"
ORDER = ("coding", "research", "data", "writing", "planner", "assistant", "support", "manager")


def _read(name):
    if name not in ORDER:
        raise ArvexError(f"Choose an agent template: {', '.join(ORDER)}.")
    return json.loads((ROOT / name / "template.json").read_text(encoding="utf-8"))


def catalog():
    """Describe the templates for the terminal and the browser."""
    return [{"id": name, **{key: data[key] for key in ("title", "summary", "category", "tools", "example")}}
            for name in ORDER for data in (_read(name),)]


def _tools(names, prefix=""):
    """Return the registrations of the named library tools and the source files they need."""
    library = json.loads((ROOT / "_tools" / "tools.json").read_text(encoding="utf-8"))
    chosen = {name: library[name] for name in names}
    sources = {spec["entry"].partition(":")[0] for spec in chosen.values()}
    return chosen, {prefix + source: (ROOT / "_tools" / source.removeprefix("tools/")).read_text(encoding="utf-8")
                    for source in sorted(sources)}


def expand(name, *, model):
    """Return the manifest settings, instructions, and extra files of a new agent."""
    data = _read(name)
    subagents = data.get("subagents", {})
    delegates = {"ask_" + role: role for role in subagents}
    chosen, files = _tools([tool for tool in data["tools"] if tool not in delegates])
    for role, spec in subagents.items():
        folder = f"subagents/{role}/"
        tools, sources = _tools(spec["tools"], folder)
        files.update(sources)
        files[folder + "agent.json"] = {"schema_version": 2, "id": uuid4().hex, "name": role, "version": "0.1.0", "model": model,
                                        "max_steps": spec["max_steps"], "category": data["category"], "tools": tools}
        files[folder + "instructions.md"] = spec["instructions"] + "\n"
    tools = {tool: {"agent": "subagents/" + delegates[tool], "description": subagents[delegates[tool]]["description"],
                    "approval": "allow", "parameters": {
                        "type": "object", "properties": {"task": {"type": "string", "minLength": 1, "maxLength": 4000}},
                        "required": ["task"], "additionalProperties": False}} if tool in delegates else chosen[tool]
             for tool in data["tools"]}
    knowledge = ROOT / name / "knowledge"
    for path in sorted(knowledge.iterdir()) if knowledge.is_dir() else ():
        files["knowledge/" + path.name] = path.read_text(encoding="utf-8")
    settings = {key: data[key] for key in ("category", "max_steps", "timeout_seconds", "evaluations")}
    return {**settings, "tools": tools}, (ROOT / name / "instructions.md").read_text(encoding="utf-8"), files
