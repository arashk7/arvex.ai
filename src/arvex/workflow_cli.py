"""Terminal authoring and execution of portable workflows."""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import NamedTemporaryFile

from filelock import FileLock

from arvex_server.registry import Registry, package, regular
from arvex_server.settings import ArvexError, read_json, write_json
from arvex_server.structured import parse_json

from . import workflow_definition as definition
from . import workflow_runtime as runtime
from . import wnodes


def resolve_agent(target=None, workspace=None):
    if target is None or "/" in target or target in (".", "..") or target.startswith("~"):
        directory = Path(target or ".").expanduser().resolve()
    else:
        if workspace is not None and (not (workspace / "agent.json").is_file()
                                      or read_json(regular(workspace / "agent.json")).get("schema_version") != 2):
            from arvex_server.agent import agent_names, load_agent

            if target in agent_names(workspace):
                return load_agent(target, workspace)
        directory = Registry().locate("agent", target)
    data = read_json(regular(directory / "agent.json"))
    if data.get("schema_version") == 2:
        from .config import load_agent

        return load_agent(directory)
    from arvex_server.agent import load_package_agent

    return load_package_agent(directory, workspace=workspace)


def json_object(text):
    try:
        value = parse_json(text)
    except (ValueError, RecursionError):
        raise argparse.ArgumentTypeError("Provide valid JSON with unique keys.") from None
    if not isinstance(value, dict):
        raise argparse.ArgumentTypeError("Provide a JSON object.")
    return value


def register(actions):
    workflow = actions.add_parser("workflow", help="Author and run an agent workflow")
    workflow.add_argument("--agent", help="Agent directory or installed package name (default: current directory)")
    workflow.add_argument("--workspace", type=Path, help="Workspace for agent and tool actions")
    workflow.add_argument("--name", help="Workflow resource name (default: active workflow)")
    workflow.add_argument("--json", action="store_true", help="Print JSON results")
    commands = workflow.add_subparsers(dest="workflow_action", required=True)
    create = commands.add_parser("create", help="Create a workflow from an offline template")
    create.add_argument("--template", choices=("agent", "model-tool"), default="agent")
    create.add_argument("--replace", action="store_true", help="Replace the existing graph with this template")
    commands.add_parser("list", help="List workflow resources")
    select = commands.add_parser("select", help="Select the active workflow")
    select.add_argument("id")
    commands.add_parser("inspect", help="Print the document, diagnostics, and revision")
    commands.add_parser("validate", help="Check if the saved graph can run")
    commands.add_parser("visualize", help="Export Mermaid topology")
    commands.add_parser("edit", help="Edit a draft using your preferred editor")
    replace = commands.add_parser("apply", help="Atomically write a document using an expected revision")
    replace.add_argument("file", type=Path)
    replace.add_argument("--revision", required=True, help="Expected revision, or 'new' to create")
    for kind in ("node", "edge"):
        command = commands.add_parser(kind, help=f"Add, replace, or delete a {kind}")
        command.add_argument("operation", choices=("put", "delete"))
        command.add_argument("id")
        command.add_argument("--data", type=json_object)
        command.add_argument("--revision", help="Reject if the document has changed since this revision")
    layout = commands.add_parser("layout", help="Update a node position or the ordered waypoints for an edge")
    layout.add_argument("kind", choices=("node", "edge"))
    layout.add_argument("id")
    layout.add_argument("data", help="JSON point or array of edge waypoints")
    layout.add_argument("--revision")
    settings = commands.add_parser("settings", help="Set workflow inputs, outputs, or limits")
    settings.add_argument("field", choices=("inputs", "outputs", "limits"))
    settings.add_argument("data", type=json_object)
    settings.add_argument("--revision")
    run = commands.add_parser("run", help="Run the saved graph")
    run.add_argument("--inputs", type=json_object, default={})
    run.add_argument("--demo", action="store_true")
    run.add_argument("--stream", action="store_true", help="Write NDJSON execution events to stderr")
    resume = commands.add_parser("resume", help="Resume a paused workflow")
    resume.add_argument("run_id")
    resume.add_argument("--stream", action="store_true")
    trace = commands.add_parser("trace", help="Read a persisted workflow trace")
    trace.add_argument("run_id")
    commands.add_parser("approvals", help="List workflow approvals")
    approve = commands.add_parser("approve", help="Decide a pending approval")
    approve.add_argument("id")
    approve.add_argument("decision", choices=("allow", "deny"))
    preset = commands.add_parser("preset", help="Save a reusable node or subworkflow preset")
    preset.add_argument("id")
    preset.add_argument("--node", help="Node ID. Omit to use this named subworkflow.")
    plugin = commands.add_parser("plugin-install", help="Install an isolated Python workflow node package")
    plugin.add_argument("directory", type=Path)
    plugin.add_argument("--upgrade", action="store_true")
    plugin.add_argument("--replace", action="store_true")
    commands.add_parser("preflight", help="Validate a saved workflow and report its resolved dependencies")
    library = commands.add_parser("wnode", help="Manage reusable Python workflow nodes")
    node_commands = library.add_subparsers(dest="wnode_action", required=True)
    create_node = node_commands.add_parser("create", help="Generate a standalone Python node from the text template")
    create_node.add_argument("id")
    create_node.add_argument("--label")
    node_template = node_commands.add_parser("template", help="Print a standalone Python node template")
    node_template.add_argument("id")
    node_template.add_argument("--label")
    node_commands.add_parser("list", help="List local and installed Python nodes")
    for action in ("show", "install"):
        command = node_commands.add_parser(action)
        command.add_argument("id")
        if action == "install":
            command.add_argument("--file", type=Path, help="Install a standalone file outside an agent")
            command.add_argument("--revision", help="Install exactly this revision of the Python source")
    fixture_node = node_commands.add_parser("test", help="Run a local node with a JSON fixture")
    fixture_node.add_argument("id")
    fixture_node.add_argument("fixture", type=Path)
    delete_node = node_commands.add_parser("delete", help="Delete a local Python workflow node")
    delete_node.add_argument("id")
    delete_node.add_argument("--revision", help="Delete exactly this revision of the Python source")


def snapshot(root, name=None):
    document = definition.read(root, name)
    specs = definition.catalog(root)
    return {"document": document, "revision": definition.revision(document) if document else None,
            "diagnostics": definition.validate(document, specs) if document else [],
            "catalog": specs, "presets": presets(root)}


def presets(root):
    found = {}
    for legacy in (True, False):
        folder = definition.bounded_path(root, legacy=legacy).parent / "presets"
        if folder.is_symlink():
            raise ArvexError("Workflow preset resources cannot be symbolic links.")
        for item in sorted(folder.glob("*.json"))[:80]:
            if definition.valid_name(item.stem):
                found[item.stem] = {**read_json(regular(item)), "id": item.stem}
    return list(found.values())


def save_preset(root, identifier, *, node=None, name=None):

    if not definition.valid_name(identifier):
        raise ArvexError("Use a stable name for this preset.")
    folder = definition.bounded_path(root).parent / "presets"
    if folder.is_symlink():
        raise ArvexError("Workflow preset resources cannot be symbolic links.")
    if node is None:
        child = definition.read(root, name)
        if child is None:
            raise ArvexError("Save the subworkflow first.")
        node = {"type": "Subworkflow", "settings": {"name": definition.bounded_path(root, name).stem},
                "ports": {field: {key: item["type"] for key, item in child[field].items()} for field in ("inputs", "outputs")}}
    copy = {key: item for key, item in node.items() if key != "id"}
    if not isinstance(copy.get("type"), str):
        raise ArvexError("Choose a workflow node for the preset.")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / f"{identifier}.json"
    with FileLock(folder / ".presets.lock", timeout=5, mode=0o600):
        if path.exists() or path.is_symlink():
            raise ArvexError("A preset with this name already exists.")
        write_json(path, {"node": copy})
    return {"id": identifier, "node": copy}


def topology(document):
    def plain(value):
        return str(value).replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", " ")

    aliases = {node["id"]: f"n{index}" for index, node in enumerate(document["nodes"], 1)}
    lines = ["flowchart LR", *(f'    {aliases[node["id"]]}["{plain(node.get("label") or node["type"])}"]' for node in document["nodes"])]
    for edge in document["edges"]:
        if edge["from"] in aliases and edge["to"] in aliases:
            label = edge.get("label") or ("error" if edge.get("error") else "default" if edge.get("default") else edge["out"])
            lines.append(f'    {aliases[edge["from"]]} -->|"{plain(label).replace("|", "&#124;")}"| {aliases[edge["to"]]}')
    return "\n".join(lines)


def _edit_file(document, *, reader=definition.read_file):
    editor = shlex.split(os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi")
    if not editor:
        raise ArvexError("Set VISUAL or EDITOR, or edit the workflow file directly.")
    with NamedTemporaryFile(mode="w", encoding="utf-8", suffix=".json") as file:
        json.dump(document, file, ensure_ascii=False, indent=2)
        file.write("\n")
        file.flush()
        if subprocess.run([*editor, file.name], check=False).returncode:
            raise ArvexError("The editor did not finish successfully.")
        return reader(Path(file.name))


def patch(document, args):
    action = args.workflow_action
    if action == "settings":
        document[args.field] = args.data
    elif action == "layout":
        try:
            point = parse_json(args.data)
        except (ValueError, RecursionError):
            raise ArvexError("Provide valid layout JSON.") from None
        if not any(item["id"] == args.id for item in document[args.kind + "s"]):
            raise ArvexError("Layout must refer to an existing node or edge.")
        document["layout"][args.kind + "s"][args.id] = point
    else:
        records = document[action + "s"]
        if args.operation == "put":
            if args.data is None:
                raise ArvexError("Supply the node or edge object with --data.")
            edited = {**args.data, "id": args.id}
            for index, item in enumerate(records):
                if item["id"] == args.id:
                    records[index] = edited
                    break
            else:
                records.append(edited)
        else:
            if not any(item["id"] == args.id for item in records):
                raise ArvexError("Choose an existing node or edge.")
            document[action + "s"] = [item for item in records if item["id"] != args.id]
            document["layout"][action + "s"].pop(args.id, None)
            if action == "node":
                removed = [item for item in document["edges"] if args.id in (item["from"], item["to"])]
                document["edges"] = [item for item in document["edges"] if item not in removed]
                for item in removed:
                    document["layout"]["edges"].pop(item["id"], None)
    return document


def _print(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def main(args):
    action, name = args.workflow_action, args.name
    if action == "wnode" and args.wnode_action == "template":
        print(wnodes.template_source(args.id, args.label), end="")
        return 0
    if action == "wnode" and args.wnode_action == "install" and args.file:
        item = wnodes.install_file(args.file.expanduser(), args.id, expected=args.revision)
        _print(item) if args.json else print(f"Installed workflow node {item['name']} {item['version']}.")
        return 0
    if action == "plugin-install":
        kind, installed, version = Registry().install(
            args.directory.expanduser().resolve(), upgrade=args.upgrade, replace=args.replace,
            validator=lambda directory: package(directory, expected="plugin"),
        )
        _print({"kind": kind, "name": installed, "version": version}) if args.json else print(f"Installed {kind} {installed} {version}")
        return 0
    workspace = args.workspace.expanduser().resolve() if args.workspace is not None else None
    agent = resolve_agent(args.agent, workspace)
    root = agent.path
    if action == "list":
        paths = {path.stem for path in definition.bounded_path(root).parent.glob("*.json")}
        active = definition.bounded_path(root).stem
        if definition.read(root) is not None:
            paths.add(active)
        _print({"active": active, "workflows": sorted(paths)})
        return 0
    if action == "select":
        from .loop_cli import select_resource

        selected = definition.read(root, args.id)
        target = definition.bounded_path(root, args.id)
        if selected is None:
            raise ArvexError("Create the workflow before selecting it.")
        if not target.exists():
            definition.save(root, selected, definition.revision(selected), name=args.id)
        select_resource(agent, "workflow", args.id)
        _print({"active": args.id})
        return 0
    if action == "wnode":
        if args.wnode_action == "list":
            nodes, problems = wnodes.library(root)
            _print({"nodes": list(nodes.values()), "diagnostics": problems})
        elif args.wnode_action == "create":
            item = wnodes.create(root, args.id, args.label)
            _print(item) if args.json else print(wnodes.local_directory(root) / (args.id + ".py"))
        elif args.wnode_action == "show":
            item = wnodes.local(root, args.id)
            _print(item) if args.json else print(item["source"], end="")
        elif args.wnode_action == "test":
            _print(wnodes.run_fixture(root, args.id, args.fixture))
        elif args.wnode_action == "delete":
            expected = args.revision if args.revision is not None else wnodes.local(root, args.id)["revision"]
            item = wnodes.delete(root, args.id, expected)
            _print(item) if args.json else print(f"Deleted local workflow node {item['name']}.")
        else:
            item = wnodes.install(root, args.id, expected=args.revision)
            _print(item) if args.json else print(f"Installed workflow node {item['name']} {item['version']}.")
        return 0
    workspace = workspace or (agent.work_directory if hasattr(agent, "work_directory") else root)
    if not workspace.is_dir():
        raise ArvexError("Choose an existing workflow workspace directory.")
    if action == "preflight":
        _print(runtime.preflight(agent, workspace, args.name))
        return 0
    if action == "approvals":
        _print(runtime.approvals(agent).workflow_pending())
        return 0
    if action == "approve":
        runtime.approvals(agent).decide(args.id, args.decision == "allow")
        _print({"id": args.id, "decision": args.decision}) if args.json else print(f"Decision recorded for {args.id}.")
        return 0
    if action == "trace":
        if args.json:
            _print(runtime.trace(agent, args.run_id))
        else:
            for event in runtime.trace(agent, args.run_id):
                print(json.dumps(event, ensure_ascii=False))
        return 0
    if action in ("run", "resume"):
        stream = (lambda event: print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)) if args.stream else None
        result = runtime.run(agent, workspace=workspace, inputs=args.inputs if action == "run" else None,
                             name=name, demo=args.demo if action == "run" else False,
                             run_id=args.run_id if action == "resume" else None, on_event=stream)
        if args.json:
            _print(result)
        else:
            print(f"{result['status'].capitalize()} {result['run_id']} ({result['steps']} steps)")
            if "outputs" in result:
                _print(result["outputs"])
            if "error" in result:
                print(result["error"], file=sys.stderr)
            if "approval" in result:
                print(f"Approval {result['approval']['id']} is pending.")
        return {"completed": 0, "paused": 3, "failed": 1}[result["status"]]
    if action == "create":
        document = definition.template(args.template)
        current = definition.read(root, name)
        if current is not None and current != document and not args.replace:
            raise ArvexError("A workflow already exists. Use --replace to apply a template over it.")
        expected = definition.revision(current) if current is not None else None
    elif action == "apply":
        document, expected = definition.read_file(args.file), None if args.revision == "new" else args.revision
    else:
        document = definition.read(root, name)
        if document is None:
            raise ArvexError("Create a workflow from a template first.")
        expected = definition.revision(document)
    if action == "inspect":
        _print(snapshot(root, name))
        return 0
    if action == "validate":
        issues = definition.validate(document, definition.catalog(root))
        if args.json:
            _print({"valid": not issues, "diagnostics": issues, "revision": expected})
        else:
            print("Workflow is valid." if not issues else "\n".join(
                f"{item['node'] or item['edge'] or 'Workflow'}: {item['message']}" for item in issues))
        return int(bool(issues))
    if action == "visualize":
        print(topology(document))
        return 0
    if action == "preset":
        node = next((item for item in document["nodes"] if item["id"] == args.node), None) if args.node else None
        if args.node and node is None:
            raise ArvexError("Choose an existing node for the preset.")
        _print(save_preset(root, args.id, node=node, name=name))
        return 0
    if action == "edit":
        document = _edit_file(document)
    if action in ("node", "edge", "layout", "settings"):
        expected = args.revision if args.revision is not None else expected
        document = patch(document, args)
    updated = definition.save(root, document, expected, name=name)
    issues = definition.validate(document, definition.catalog(root))
    if args.json:
        _print({"revision": updated, "diagnostics": issues})
    else:
        print(f"Saved {definition.bounded_path(root, name)} at revision {updated}.")
        if issues:
            print(f"Draft has {len(issues)} validation issues. Run 'arvex workflow validate' for details.")
    return 0
