"""Agent Studio definitions shared by package installation and the runtime."""

import ast
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .registry import regular, resource_files, valid_name
from .settings import ArvexError, read_json, write_json, write_text
from .context_layout import RESERVE, VOLUMES, default_layout, validate_layout
from . import loop_plan
from . import agent_resources


SECTIONS = {
    "harness": ("Harness", "harness", True, "Set model-call and context ceilings.", {"max_calls": 8}, '''    limits = request["payload"]
    ceiling = int(request["settings"].get("max_calls", 8))
    return {"max_model_calls": max(1, min(ceiling, limits["max_model_calls"])),
            "context_limit": limits["context_limit"]}'''),
    "loop": ("Agent loop", "loop", True, "Control when the core loop stops or runs its next validated step.", {"stop_after": 8}, '''    state = request["payload"]
    if state["operation"] != "final" and state["step"] >= int(request["settings"].get("stop_after", 8)):
        return {"decision": "stop", "message": "The configured iteration limit was reached."}
    return {"decision": "continue"}'''),
    "context": ("Context", "context", False, "Supply bounded reference text before the model runs.", {"text": "Use the terminology from the supplied materials."}, '''    return str(request["settings"].get("text", ""))[:4000]'''),
    "memory": ("Memory", "memory", True, "Select which previous exchanges can enter the model context.", {"keep": 4}, '''    count = request["payload"]["turn_count"]
    keep = max(0, int(request["settings"].get("keep", 4)))
    return list(range(max(0, count - keep), count))'''),
    "knowledge": ("Knowledge", "retrieve", False, "Supply source-tagged passages for the current query.", {"topic": "arvex", "passage": "Arvex agent definitions are portable packages."}, '''    query = request["payload"]["query"].casefold()
    settings = request["settings"]
    if str(settings.get("topic", "arvex")).casefold() not in query:
        return []
    return [{"source": "component-reference", "text": str(settings.get("passage", ""))[:3000]}]'''),
    "policy": ("Guardrails", "input", False, "Allow, deny, or pause a request for human approval.", {"review_phrase": "needs review"}, '''    phrase = str(request["settings"].get("review_phrase", "needs review")).casefold()
    message = request["payload"]["message"].casefold()
    return {"decision": "approve" if phrase and phrase in message else "allow"}'''),
    "tools": ("Tools", "tool", False, "Expose a structured data tool to the model.", {"prefix": "Result: "}, '''    arguments = request["payload"]["arguments"]
    return {"text": str(request["settings"].get("prefix", "")) + arguments["text"].strip()}'''),
    "routing": ("Routing", "route", True, "Suggest an available model tier for the request.", {"keyword": "audit", "tier": "advanced"}, '''    task = request["payload"]
    settings = request["settings"]
    tier = settings.get("tier", "advanced")
    keyword = str(settings.get("keyword", "audit")).casefold()
    return tier if keyword and keyword in task["message"].casefold() and tier in task["tiers"] else None'''),
    "tracing": ("Tracing", "observe", False, "Attach a structured annotation to the run trace.", {"label": "reviewed"}, '''    return {"label": str(request["settings"].get("label", "reviewed"))[:120],
            "model_calls": request["payload"]["model_calls"]}'''),
    "evaluation": ("Evaluation", "evaluate", False, "Run an extra assertion on an evaluation answer.", {"required_text": ""}, '''    required = str(request["settings"].get("required_text", ""))
    return required.casefold() in request["payload"]["answer"].casefold()'''),
}
COMPONENT_ID = re.compile(r"([a-z]+)\.([A-Za-z0-9][A-Za-z0-9_-]{0,47})")
ARGUMENT_TYPES = ("string", "number", "boolean", "choice")
MAX_SOURCE = 48_000


def catalog():
    return [{"id": key, "name": name, "stage": stage, "single": single, "description": description,
             "settings": settings, "template": f'"""{description}"""\n\nfrom arvex.plugin import Request\n\n\ndef run(request: Request):\n{code}\n'}
            for key, (name, stage, single, description, settings, code) in SECTIONS.items()]


def component_path(root, identifier):
    match = COMPONENT_ID.fullmatch(identifier)
    if not match or match[1] not in SECTIONS:
        raise ArvexError("Choose a known component section and name.")
    base = root / "components"
    folder = base / match[1]
    path = folder / (match[2] + ".py")
    if any(entry.is_symlink() for entry in (base, folder, path)):
        raise ArvexError("Component directories and files cannot be symbolic links.")
    return path


def validate_source(source):
    if not isinstance(source, str) or not source.strip() or len(source.encode()) > MAX_SOURCE:
        raise ArvexError("Supply Python source of up to 48 KB.")
    try:
        tree = ast.parse(source)
    except SyntaxError as error:
        raise ArvexError(f"Python syntax error on line {error.lineno}: {error.msg}.") from None
    if not any(isinstance(node, ast.FunctionDef) and node.name == "run" for node in tree.body):
        raise ArvexError("Define a synchronous top-level run(request) entry point.")
    return source


def validate_arguments(arguments):
    if not isinstance(arguments, dict) or len(arguments) > 24:
        raise ArvexError("Declare up to 24 public arguments.")
    for key, spec in arguments.items():
        valid_name(key)
        if (not isinstance(spec, dict) or set(spec) - {"type", "label", "default", "choices"}
                or spec.get("type") not in ARGUMENT_TYPES or not isinstance(spec.get("label", key), str)
                or len(spec.get("label", key)) > 80):
            raise ArvexError(f"Invalid public argument definition for {key}.")
        if spec["type"] == "choice":
            choices = spec.get("choices")
            if not isinstance(choices, list) or not 1 <= len(choices) <= 24 or any(not isinstance(item, str) or not item or len(item) > 120 for item in choices):
                raise ArvexError(f"Provide up to 24 choices for {key}.")
        check_argument(key, spec, spec.get("default"))
    return arguments


def check_argument(key, spec, value):
    kind = spec["type"]
    valid = ((kind == "string" and isinstance(value, str) and len(value) <= 2000)
             or (kind == "number" and type(value) in (int, float) and -1e9 <= value <= 1e9)
             or (kind == "boolean" and type(value) is bool)
             or (kind == "choice" and isinstance(value, str) and value in spec["choices"]))
    if not valid:
        raise ArvexError(f"Invalid {kind} value for argument {key}.")
    return value


def argument_values(definitions, overrides=None, *, reject_unknown=False):
    overrides = overrides or {}
    if not isinstance(overrides, dict) or reject_unknown and overrides.keys() - definitions.keys():
        raise ArvexError("Use only arguments published by this agent.")
    values = {}
    for key, spec in definitions.items():
        try:
            values[key] = check_argument(key, spec, overrides.get(key, spec["default"]))
        except ArvexError:
            if reject_unknown:
                raise
            values[key] = spec["default"]
    return values


def component_entries(root, data):
    declared = data.get("studio_components", {})
    if not isinstance(declared, dict) or len(declared) > 64:
        raise ArvexError("An agent can declare up to 64 Studio components.")
    result = {}
    attached = set()
    for identifier, item in declared.items():
        path = component_path(root, identifier)
        section, _, _ = identifier.partition(".")
        if not isinstance(item, dict) or not isinstance(item.get("name"), str) or not 1 <= len(item["name"].strip()) <= 80 or type(item.get("active")) is not bool or not isinstance(item.get("settings"), dict):
            raise ArvexError(f"Invalid Studio component settings for {identifier}.")
        regular(path)
        if item["active"] and SECTIONS[section][2] and section in attached:
            raise ArvexError(f"Only one active component fits the {section} section.")
        if item["active"]:
            attached.add(section)
        result[identifier] = {"id": identifier, "section": section, **item}
    for section in SECTIONS:
        folder = component_path(root, f"{section}.listing").parent
        for path in sorted(folder.glob("*.py")):
            identifier = f"{section}.{path.stem}"
            if identifier not in result and COMPONENT_ID.fullmatch(identifier) and not path.is_symlink():
                result[identifier] = {"id": identifier, "section": section, "name": path.stem.replace("_", " "),
                                      "active": False, "settings": SECTIONS[section][4]}
            if len(result) > 64:
                raise ArvexError("An agent can contain up to 64 Studio components.")
    return list(result.values())


def studio_state(agent):
    from .agent_graph import revision
    from .channels.catalog import agent_disabled_channels, project_channels

    data = read_json(agent.path / "agent.json")
    limits = {key: data.get(key, default) for key, default in (("max_model_calls", 32), ("timeout_seconds", 240), ("context_limit", 64000))}
    context = agent_resources.context(agent.path, data)
    loop = loop_plan.read_graph(agent.path) if agent.packaged else loop_plan.default_graph()
    return {"name": data.get("name", agent.name), "path": str(agent.path), "packaged": agent.packaged,
            "sections": catalog(), "components": component_entries(agent.path, data) if agent.packaged else [],
            "arguments": validate_arguments(data.get("arguments", {})), "model": data["model"],
            "telegram": "telegram" in project_channels(agent.project) and "telegram" not in agent_disabled_channels(agent),
            "limits": limits, "record_actions": data.get("record_actions", True),
            "context": validate_layout(context) if context is not None else default_layout(limits["context_limit"]),
            "volume_catalog": {kind: {"label": label, "description": text} for kind, (label, text, _) in VOLUMES.items()},
            "context_reserve": RESERVE, "context_configured": context is not None,
            "loop": loop, "loop_revision": revision(loop),
            "loop_catalog": loop_plan.catalog()}


def studio_knowledge(agent, document=None):
    records = knowledge_documents(agent.path / "knowledge")
    if document is None:
        return {"documents": [{"name": name, "bytes": source.stat().st_size} for name, source in records.items()]}
    if document not in records:
        raise ArvexError("Choose a supported document from this agent’s knowledge directory.")
    preview, complete = knowledge_preview(records[document])
    return {"document": document, "preview": preview, "editable": complete and len(preview) <= 12_000,
            "revision": sha256(preview.encode()).hexdigest() if complete else None}


def knowledge_documents(root):
    from .knowledge import DOCUMENT_TYPES

    return {source.relative_to(root).as_posix(): source for source in resource_files(root)
            if source.suffix.lower() in DOCUMENT_TYPES}


def knowledge_preview(path):
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            text = stream.read(24_001)
    except UnicodeDecodeError:
        raise ArvexError("Knowledge documents must use UTF-8 encoding.") from None
    return text[:24_000], len(text) <= 24_000


def save_knowledge(agent, name, text, expected):
    from .knowledge import DOCUMENT_TYPES
    from .remote import TurnConflict

    if not agent.packaged:
        raise ArvexError("Export this agent to a portable package before editing knowledge documents.")
    with agent.definition_lock():
        agent.check_identity()
        root = agent.path / "knowledge"
        records = knowledge_documents(root)
        if expected is not None:
            if name not in records:
                raise TurnConflict("This knowledge document moved or was removed. Reload the document list.")
            destination = records[name]
            previous, complete = knowledge_preview(destination)
            if not complete or len(previous) > 12_000:
                raise ArvexError("Edit knowledge documents over 12,000 characters in the agent directory.")
            if sha256(previous.encode()).hexdigest() != expected:
                raise TurnConflict("This knowledge document changed. Reopen it before saving.")
        else:
            if (not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_. -]{0,119}", name)
                    or Path(name).suffix.lower() not in DOCUMENT_TYPES):
                raise ArvexError("Choose a file name ending in .txt, .md, .csv, .json, or .rst.")
            destination = root / name
            if destination.exists() or destination.is_symlink():
                raise TurnConflict("That file already exists in the knowledge directory.")
            root.mkdir(mode=0o700, exist_ok=True)
        write_text(destination, text)
    return studio_knowledge(agent, name)


def save_studio_settings(agent, *, layout=None, limits=None, record_actions=None):
    if not agent.packaged:
        raise ArvexError("Export this legacy agent to edit its runtime settings in Studio.")
    from .agent_graph import LIMITS

    fields = {}
    if layout is not None:
        fields["context_layout"] = validate_layout(layout)
        fields["context_limit"] = layout["capacity"]
    if limits is not None:
        if not limits.keys() <= {"max_model_calls", "timeout_seconds"}:
            raise ArvexError("Edit total Context capacity in the Context studio.")
        for key, value in limits.items():
            low, high = LIMITS[key]
            if type(value) is not int or not low <= value <= high:
                raise ArvexError(f"{key} must be an integer between {low} and {high}.")
            fields[key] = value
    if record_actions is not None:
        fields["record_actions"] = record_actions
    with agent.definition_lock():
        agent.check_identity()
        path = agent.path / "agent.json"
        data = {**read_json(path), **fields}
        if layout is not None:
            context = data.pop("context_layout")
            agent_resources.write_configuration(agent.path, data, {"context": context})
        else:
            write_json(path, data)
    return studio_state(agent)


def save_loop(agent, graph, expected):
    from .agent_graph import revision
    from .remote import TurnConflict

    if not agent.packaged:
        raise ArvexError("Export this legacy agent before editing the Loop graph.")
    loop_plan.validate_graph(graph)
    with agent.definition_lock():
        agent.check_identity()
        if expected != revision(loop_plan.read_graph(agent.path)):
            raise TurnConflict("The Loop changed in another window. Reload Studio before saving.")
        data = read_json(agent.path / "agent.json")
        data.pop("loop", None)
        agent_resources.write_configuration(agent.path, data, {"loop": graph})
    return studio_state(agent)


def studio_source(agent, identifier):
    path = component_path(agent.path, identifier)
    source = regular(path).read_text(encoding="utf-8")
    return {"source": source, "revision": sha256(source.encode()).hexdigest()}


def update_component(agent, identifier, *, name=None, settings=None, active=None, source=None, revision=None):
    if not agent.packaged:
        raise ArvexError("Export this legacy agent as a portable package before authoring Python components.")
    path = component_path(agent.path, identifier)
    section, _, key = identifier.partition(".")
    with agent.definition_lock():
        agent.check_identity()
        manifest = agent.path / "agent.json"
        data = read_json(manifest)
        entries = {item["id"]: item for item in component_entries(agent.path, data)}
        current = entries.get(identifier)
        previous = studio_source(agent, identifier) if current else None
        if source is not None:
            validate_source(source)
            if previous and previous["revision"] != revision:
                raise ArvexError("The Python file changed. Reload it before saving.")
        elif not current:
            raise ArvexError("Provide a Python template to create the component.")
        if not current and len(entries) >= 64:
            raise ArvexError("An agent can contain up to 64 Studio components.")
        item = {"name": name if name is not None else (current["name"] if current else key),
                "settings": settings if settings is not None else (current["settings"] if current else SECTIONS[section][4]),
                "active": active if active is not None else bool(current and current["active"])}
        if not 1 <= len(item["name"].strip()) <= 80 or len(json.dumps(item["settings"])) > 12000:
            raise ArvexError("Provide a component name and settings under 12 KB.")
        declared = data.setdefault("studio_components", {})
        if item["active"] and SECTIONS[section][2]:
            for other, value in declared.items():
                if other != identifier and other.startswith(section + "."):
                    value["active"] = False
        declared[identifier] = item
        if source is not None:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            write_text(path, source)
        try:
            write_json(manifest, data)
        except OSError:
            if source is not None:
                if previous:
                    write_text(path, previous["source"])
                else:
                    path.unlink()
            raise
    return studio_state(agent)


def active_components(root, data):
    if not data.get("studio_components"):
        return []
    return [item for item in component_entries(root, data) if item["active"]]


def invoke_component(root, identifier, request, worker):
    source = validate_source(regular(component_path(root, identifier)).read_text(encoding="utf-8"))
    with TemporaryDirectory(prefix="arvex-component-") as temporary:
        folder = Path(temporary)
        (folder / "src").mkdir()
        (folder / "src" / "studio_component.py").write_text(source, encoding="utf-8")
        return worker(folder, "studio_component:run", [], request)
