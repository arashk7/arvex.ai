"""Resolve portable agent resources while preserving inline and legacy defaults."""

from pathlib import Path
import re

from .settings import ArvexError, read_json, write_json

DEFAULTS = {
    "workflow": "workflow/workflow.json",
    "loop": "loops/default.json",
    "context": "context/default.json",
    "guardrails": "guardrails/default.json",
}
POLICY_DEFAULT = {"version": 1, "denied_tools": []}
NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


def validate_references(data):
    refs = data.get("resources", {})
    if not isinstance(refs, dict) or set(refs) - set(DEFAULTS):
        raise ArvexError("Agent resources must map workflow, loop, context, or guardrails to package files.")
    for kind, relative in refs.items():
        folder = DEFAULTS[kind].split("/")[0]
        if not isinstance(relative, str) or not re.fullmatch(rf"{folder}/[A-Za-z][A-Za-z0-9_-]{{0,63}}\.json", relative):
            raise ArvexError(f"The {kind} resource must refer to a named JSON file in {folder}/.")
    return refs


def manifest(root):
    from .registry import regular

    path = root / "agent.json"
    return read_json(regular(path)) if path.exists() or path.is_symlink() else {}


def resource_path(root, kind, *, data=None, name=None):
    root = Path(root)
    refs = validate_references(manifest(root) if data is None else data)
    if name is None:
        relative = refs.get(kind, DEFAULTS[kind])
    else:
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise ArvexError("Use a resource name with letters, digits, underscores, and hyphens.")
        relative = f"{DEFAULTS[kind].split('/')[0]}/{name}.json"
    path = root / relative
    if path.parent.is_symlink() or path.is_symlink():
        raise ArvexError("Agent resource files cannot be symbolic links.")
    return path


def read_sidecar(root, kind, *, data=None, fallback=None):
    from .registry import regular

    data = manifest(root) if data is None else data
    path = resource_path(root, kind, data=data)
    if path.is_file() or path.exists() or kind in validate_references(data):
        return read_json(regular(path))
    return fallback


def context(root, data):
    from .context_layout import validate_layout

    value = read_sidecar(root, "context", data=data, fallback=data.get("context_layout"))
    return None if value is None or value == {"inherit": True} else validate_layout(value)


def validate_guardrails(value):
    if (not isinstance(value, dict) or type(value.get("version")) is not int or value["version"] != 1
            or set(value) - {"version", "denied_tools", "max_input_chars", "max_output_chars"}):
        raise ArvexError("Use version 1 guardrails with denied_tools and optional input/output character limits.")
    tools = value.get("denied_tools", [])
    if not isinstance(tools, list) or len(tools) > 128 or any(
            not isinstance(tool, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_.:/-]{0,127}", tool) for tool in tools):
        raise ArvexError("Guardrail denied_tools must be a list of tool names.")
    for field in ("max_input_chars", "max_output_chars"):
        if field in value and (type(value[field]) is not int or not 1 <= value[field] <= 120000):
            raise ArvexError(f"Guardrail {field} must be 1–120000.")
    return value


def guardrails(root, data=None):
    return validate_guardrails(read_sidecar(root, "guardrails", data=data, fallback=POLICY_DEFAULT))


def check_text(policy, stage, text):
    limit = policy.get(f"max_{stage}_chars")
    if limit is not None and len(text) > limit:
        raise ArvexError(f"Agent {stage} exceeds the guardrail limit of {limit} characters.")


def check_tool(policy, *names):
    denied = policy.get("denied_tools", [])
    for name in names:
        if name in denied:
            raise ArvexError(f"Agent guardrails deny the tool '{name}'.")


def scaffold_resources():
    from arvex.workflow_definition import template
    from .loop_plan import default_graph

    return {
        DEFAULTS["workflow"]: template("agent"),
        DEFAULTS["loop"]: default_graph(),
        DEFAULTS["context"]: {"inherit": True},
        DEFAULTS["guardrails"]: POLICY_DEFAULT,
    }


def write_configuration(root, data, updates):
    """Update resource files and their manifest references under the definition lock."""
    refs = dict(validate_references(data))
    updated = {**data, "resources": refs}
    rollback = []
    try:
        for kind, value in updates.items():
            path = resource_path(root, kind, data=data)
            if value is None:
                # A JSON null context explicitly restores the native default.
                value = {"inherit": True}
            before = path.read_text(encoding="utf-8") if path.exists() else None
            path.parent.mkdir(mode=0o700, exist_ok=True)
            write_json(path, value)
            rollback.append((path, before))
            refs[kind] = path.relative_to(root).as_posix()
        write_json(root / "agent.json", updated)
    except OSError:
        from .settings import write_text

        for path, before in reversed(rollback):
            if before is None:
                path.unlink(missing_ok=True)
            else:
                write_text(path, before)
        raise
    return updated
