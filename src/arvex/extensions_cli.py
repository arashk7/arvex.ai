"""Author and check data-only plugin hooks and agent skills."""

import json
from pathlib import Path

from arvex_server.registry import CAPABILITIES, Registry, check_activation, package, scaffold, scaffold_plugin, valid_name
from arvex_server.settings import ArvexError, read_json
from arvex_server.studio import catalog


EXTRA_STARTERS = (
    ("before_run", "Before run", "Handle a run-start notification.", 'return {"channel": request["payload"]["channel"]}'),
    ("after_run", "After run", "Handle a run-completion notification.", 'return {"status": request["payload"]["status"]}'),
    ("output", "Output policy", "Reject empty replies.", 'return {"decision": "allow" if request["payload"]["answer"].strip() else "deny"}'),
    ("tool_action", "Tool policy", "Request review when a tool action matches a configured operation.",
     'return {"decision": "approve" if request["payload"]["operation"] == request["settings"].get("review_operation") else "allow"}'),
    ("rerank", "Rerank", "Keep passages with source information in their original order.",
     'return [i for i, passage in enumerate(request["payload"]["passages"]) if passage["source"].strip()]'),
    ("workflow_node", "Workflow node", "Pass a typed input string through to an output.",
     'return {"value": request["payload"]["inputs"]["value"]}'),
)

EXAMPLE_PAYLOADS = {
    "harness": {"max_model_calls": 10, "context_limit": 64000},
    "context": {"message": "Summarize the reference material."},
    "retrieve": {"query": "arvex"},
    "input": {"message": "Please review the changes."},
    "tool": {"tool": "rank", "arguments": {"query": "arvex", "sources": ["Notes", "Arvex handbook"]}},
    "route": {"message": "Audit the report.", "tiers": ["fast", "balanced", "advanced"]},
    "observe": {"model_calls": 2},
    "before_run": {"channel": "chat"},
    "after_run": {"status": "completed"},
    "output": {"answer": "Example reply"},
    "tool_action": {"operation": "read", "path": "notes.txt", "content": ""},
    "rerank": {"query": "example", "passages": [{"source": "fixture", "text": "Sample passage"}]},
    "workflow_node": {"type": "echo", "inputs": {"value": "Fixture text"}},
    "evaluate": {"case": {"name": "Example"}, "answer": "Example answer"},
}


def starters():
    existing = [entry for entry in catalog() if entry["stage"] in CAPABILITIES]
    return existing + [
        {"id": stage, "stage": stage, "name": label, "description": description, "settings": {},
         "template": f'"""{description}"""\n\ndef run(request):\n    {body}\n'}
        for stage, label, description, body in EXTRA_STARTERS
    ]


def register(actions):
    plugins = actions.add_parser("plugin", help="Author and install Python plugins")
    plugins.add_argument("--directory", type=Path, default=Path("."))
    commands = plugins.add_subparsers(dest="plugin_action", required=True)
    commands.add_parser("templates", help="List starter hooks")
    create = commands.add_parser("create", help="Generate a plugin package")
    create.add_argument("name")
    create.add_argument("--template", default="tools", choices=[entry["id"] for entry in starters()])
    commands.add_parser("validate", help="Validate the package without executing it")
    check = commands.add_parser("test", help="Invoke a hook with a bounded JSON fixture in the isolated worker")
    check.add_argument("stage")
    check.add_argument("fixture", type=Path)
    install = commands.add_parser("install")
    upgrades = install.add_mutually_exclusive_group()
    upgrades.add_argument("--upgrade", action="store_true")
    upgrades.add_argument("--replace", action="store_true")


def create_plugin(directory, name, template):
    valid_name(name)
    if template == "tools":
        return scaffold_plugin(directory, name)
    starter = next((item for item in starters() if item["id"] == template), None)
    if starter is None:
        raise ArvexError("Choose a supported plugin template.")
    from arvex_server.registry import API_VERSION, PERMISSIONS

    stage = starter["stage"]
    manifest = {"id": name, "name": name, "version": "0.1.0", "api_version": API_VERSION,
                "capabilities": [stage], "entry_points": {stage: "starter:run"},
                "dependencies": [], "permissions": dict.fromkeys(PERMISSIONS, False)}
    if stage == "workflow_node":
        manifest["workflow_nodes"] = {"echo": {"label": "Echo text", "inputs": {"value": "string"},
                                              "outputs": {"value": "string"},
                                              "settings": {"type": "object", "additionalProperties": False}}}
    scaffold(directory, {"plugin.json": manifest, "src/starter.py": starter["template"],
                         "example-config.json": starter["settings"],
                         "pyproject.toml": f'[project]\nname = "{name}"\nversion = "0.1.0"\nrequires-python = ">=3.11"\n'})
    return directory


def main(args):
    action = args.plugin_action
    if action == "templates":
        print(json.dumps([{key: entry[key] for key in ("id", "stage", "description", "settings")}
                          for entry in starters()], indent=2))
        return 0
    directory = args.directory.expanduser().resolve(strict=True)
    if action == "create":
        print(create_plugin(directory, args.name, args.template))
        return 0
    if action == "install":
        print(*Registry().install(directory, upgrade=args.upgrade, replace=args.replace,
                                  validator=lambda path: package(path, expected="plugin")))
        return 0
    _, manifest, _ = package(directory, expected="plugin")
    check_activation(manifest)
    if action == "validate":
        print(f"Validated {manifest['name']} {manifest['version']}")
        return 0

    fixture = args.fixture.expanduser()
    if fixture.stat().st_size > 128_000:
        raise ArvexError("Fixture must be at most 128 KB.")
    print(json.dumps(run_plugin_fixture(directory, manifest, args.stage, read_json(fixture)), indent=2, ensure_ascii=False))
    return 0


def run_plugin_fixture(directory, manifest, stage, data):
    from arvex_server.plugin_runtime import plugin_worker

    check_activation(manifest)
    if stage not in manifest["entry_points"]:
        raise ArvexError("Choose a hook declared in plugin.json.")
    if not isinstance(data, dict) or set(data) - {"payload", "settings", "arguments"} or any(
            not isinstance(value, dict) for value in data.values()):
        raise ArvexError("Fixture fields payload, settings, and arguments must be JSON objects.")
    request = {"api_version": manifest["api_version"], "stage": stage,
               "payload": {}, "settings": {}, "arguments": {}, **data}
    return plugin_worker(directory, manifest["entry_points"][stage], manifest["dependencies"], request)
