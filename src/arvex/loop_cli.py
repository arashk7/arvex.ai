"""Manage the same Agent Loop files that Studio and agent runs use."""

from dataclasses import replace
import json
from pathlib import Path
import sys

from arvex_server import agent_resources, loop_plan
from arvex_server.agent_graph import revision
from arvex_server.remote import TurnConflict
from arvex_server.settings import ArvexError, read_json, write_json

from .workflow_cli import _edit_file, resolve_agent


def register(actions):
    parser = actions.add_parser("loop", help="Configure and run agent loops")
    parser.add_argument("--agent", help="Agent directory or installed package name")
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--name", help="Named loop, or the active loop by default")
    parser.add_argument("--json", action="store_true")
    commands = parser.add_subparsers(dest="loop_action", required=True)
    for action in ("list", "show", "validate", "edit"):
        commands.add_parser(action)
    create = commands.add_parser("create")
    create.add_argument("--template", choices=("react", "basic-llm"), default="react")
    create.add_argument("--replace", action="store_true")
    apply = commands.add_parser("apply")
    apply.add_argument("file", type=Path)
    apply.add_argument("--revision", required=True, help="Expected revision, or 'new' to create")
    select = commands.add_parser("select")
    select.add_argument("id")
    library = commands.add_parser("alnode", help="Manage Python agent loop nodes")
    operations = library.add_subparsers(dest="alnode_action", required=True)
    operations.add_parser("list")
    fixture_node = operations.add_parser("test", help="Run a local node with a JSON fixture")
    fixture_node.add_argument("id")
    fixture_node.add_argument("fixture", type=Path)
    for key in ("create", "show", "install", "delete"):
        operation = operations.add_parser(key)
        operation.add_argument("id")
        if key == "create":
            operation.add_argument("--label")
        if key in ("install", "delete"):
            operation.add_argument("--revision")
    run = commands.add_parser("run")
    run.add_argument("--message", "-m", required=True)
    run.add_argument("--demo", action="store_true")
    run.add_argument("--stream", action="store_true")


def definition_lock(agent):
    if hasattr(agent, "definition_lock"):
        return agent.definition_lock()
    from .config import definition_lock as lock

    return lock(agent.path)


def select_resource(agent, kind, name):
    with definition_lock(agent):
        path = agent_resources.resource_path(agent.path, kind, name=name)
        if not path.is_file():
            raise ArvexError(f"Create the {kind} resource before selecting it.")
        data = agent_resources.manifest(agent.path)
        refs = {**agent_resources.validate_references(data), kind: path.relative_to(agent.path).as_posix()}
        write_json(agent.path / "agent.json", {**data, "resources": refs})


def persist(agent, document, name, expected):
    with definition_lock(agent):
        if hasattr(agent, "check_identity"):
            agent.check_identity()
        loop_plan.validate_graph(document, loop_plan.node_library(agent.path)[0])
        data = agent_resources.manifest(agent.path)
        path = loop_plan.graph_path(agent.path, name=name, data=data)
        if name is None or path.is_file():
            current = loop_plan.read_graph(agent.path, name=name, data=data)
        else:
            current = None
        if expected != (revision(current) if current is not None else None):
            raise TurnConflict("The Loop changed in another editor. Reload it before saving.")
        if name is None:
            data.pop("loop", None)
            agent_resources.write_configuration(agent.path, data, {"loop": document})
        else:
            path.parent.mkdir(mode=0o700, exist_ok=True)
            write_json(path, document)


def _template(name):
    graph = loop_plan.default_graph()
    if name == "basic-llm":
        graph["nodes"] = [node for node in graph["nodes"] if node["id"] not in {"tool", "observe"}]
        graph["nodes"].append({"id": "stop", "x": 525, "y": 120, "message": "This loop only generates a reply."})
        graph["edges"] = [edge for edge in graph["edges"] if edge["from"] not in {"tool", "observe"}]
        next(edge for edge in graph["edges"] if edge["out"] == "action")["to"] = "stop"
    return graph


def main(args):
    workspace = args.workspace.expanduser().resolve() if args.workspace is not None else None
    agent = resolve_agent(args.agent, workspace)
    root, name, action = agent.path, args.name, args.loop_action

    def show(value):
        print(json.dumps(value, ensure_ascii=False, indent=2))

    if action == "list":
        path = loop_plan.graph_path(root)
        show({"active": path.stem, "loops": sorted({path.stem, *(file.stem for file in path.parent.glob("*.json"))})})
        return 0
    if action == "alnode":
        from . import wnodes

        match args.alnode_action:
            case "list":
                nodes, diagnostics = wnodes.library(root, loop=True)
                show({"nodes": list(nodes.values()), "diagnostics": diagnostics})
            case "create":
                show(wnodes.create(root, args.id, args.label, loop=True))
            case "show":
                show(wnodes.local(root, args.id, loop=True))
            case "install":
                show(wnodes.install(root, args.id, expected=args.revision, loop=True))
            case "test":
                show(wnodes.run_fixture(root, args.id, args.fixture, loop=True))
            case "delete":
                expected = args.revision if args.revision is not None else wnodes.local(root, args.id, loop=True)["revision"]
                show(wnodes.delete(root, args.id, expected, loop=True))
        return 0
    if action == "select":
        loop_plan.read_graph(root, name=args.id)
        select_resource(agent, "loop", args.id)
        show({"active": args.id})
        return 0
    if action == "run":
        from arvex_clt.tools.permissions import console_approval

        def emit(event):
            if args.stream:
                print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)

        if hasattr(agent, "chat_session"):
            from arvex_server.channels.catalog import require_channel

            require_channel(agent, "terminal")
            with agent.chat_session(demo=args.demo, confirm_tool_access=console_approval) as send:
                answer = send(args.message, loop_name=name, on_event=emit)
            show({"status": "completed", "answer": answer}) if args.json else print(answer)
            return 0
        from .runtime import run_agent

        if name:
            loop_plan.read_graph(root, name=name)
            refs = {**agent.data.get("resources", {}), "loop": f"loops/{name}.json"}
            agent = replace(agent, data={**agent.data, "resources": refs})
        result = run_agent(agent, args.message, workspace=workspace, demo=args.demo, on_event=emit)
        if args.json:
            show({"status": result.status, "answer": result.answer, "reason": result.reason, "run_id": result.id})
        else:
            print(result.answer or result.reason)
        return int(result.status != "completed")
    path = loop_plan.graph_path(root, name=name)
    current = loop_plan.read_graph(root, name=name) if name is None or path.is_file() else None
    expected = revision(current) if current is not None else None
    if action == "show" and current is not None:
        show({"graph": current, "revision": expected})
        return 0
    if action == "validate" and current is not None:
        loop_plan.validate_graph(current, loop_plan.node_library(root)[0])
        show({"valid": True, "revision": expected}) if args.json else print("Loop is valid.")
        return 0
    if action == "create":
        document = _template(args.template)
        if path.exists() and current != document and not args.replace:
            raise ArvexError("A loop already exists. Use --replace to apply a template over it.")
    elif action == "apply":
        document = read_json(args.file)
        expected = None if args.revision == "new" else args.revision
    elif action == "edit" and current is not None:
        document = _edit_file(current, reader=read_json)
    else:
        raise ArvexError("Create the named Loop first.")
    persist(agent, document, name, expected)
    show({"revision": revision(document)}) if args.json else print(f"Saved {path}.")
    return 0
