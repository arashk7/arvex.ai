"""CLI-first operations over the same package and run services as the workbench."""

import argparse
import json
from pathlib import Path
import sys
from uuid import uuid4

from .agent import is_agent_directory, load_agent, load_package_agent
from .registry import Registry, STARTER, package, scaffold_agent, scaffold_plugin, set_plugin
from .settings import ArvexError, read_json, write_json


COMMANDS = {"create", "install", "list", "inspect", "plugin", "run", "runs", "registry", "migrate", "eval", "benchmark", "approvals"}


def register(commands):
    create = commands.add_parser("create", help="Scaffold a package in the current directory")
    kinds = create.add_subparsers(dest="kind", required=True)
    agent = kinds.add_parser("agent")
    agent.add_argument("--name")
    source = agent.add_mutually_exclusive_group()
    source.add_argument("--instruction")
    source.add_argument("--instruction-file", type=Path)
    plugin = kinds.add_parser("plugin")
    plugin.add_argument("--name", required=True)
    project = kinds.add_parser("project")
    project.add_argument("--name", required=True)
    install = commands.add_parser("install", help="Install the package in the current directory")
    mode = install.add_mutually_exclusive_group()
    mode.add_argument("--upgrade", action="store_true")
    mode.add_argument("--replace", action="store_true")
    commands.add_parser("registry", help="Print the user registry path")
    listing = commands.add_parser("list", help="List installed packages")
    listing.add_argument("kind", choices=("agents", "plugins"), nargs="?")
    inspect = commands.add_parser("inspect", help="Print an installed package manifest")
    inspect.add_argument("kind", choices=("agent", "plugin"))
    inspect.add_argument("name")
    inspect.add_argument("--version")
    plugins = commands.add_parser("plugin", help="Manage per-agent plugin activation")
    actions = plugins.add_subparsers(dest="action", required=True)
    for action in ("enable", "disable"):
        command = actions.add_parser(action)
        command.add_argument("name")
        command.add_argument("--agent", metavar="NAME_OR_DIRECTORY")
        if action == "enable":
            command.add_argument("--version")
            command.add_argument("--settings", type=Path, help="JSON object with plugin settings")
    run = commands.add_parser("run", help="Run a local agent directory or installed agent")
    run.add_argument("target", nargs="?", metavar="NAME_OR_DIRECTORY")
    run.add_argument("--message", "-m", dest="run_message")
    run.add_argument("--demo", action="store_true", help="Use the deterministic offline model")
    run.add_argument("--stream", action="store_true", help="Print run progress as JSON events on stderr")
    run.add_argument("--message-id", help="Stable ID for a resumable request")
    runs = commands.add_parser("runs", help="Inspect recent run traces or model usage")
    runs.add_argument("target", nargs="?")
    runs.add_argument("--usage", action="store_true")
    migrate = commands.add_parser("migrate", help="Export a legacy project agent as a portable package here")
    migrate.add_argument("source", type=Path, help="Legacy agent directory")
    migrate.add_argument("--name")
    evaluate = commands.add_parser("eval", help="Run an agent's evals/cases.json cases")
    evaluate.add_argument("target", nargs="?")
    evaluate.add_argument("--demo", action="store_true")
    benchmark = commands.add_parser("benchmark", help="Measure package and plugin overhead with an offline model")
    benchmark.add_argument("target", nargs="?")
    benchmark.add_argument("--samples", type=int, default=3)
    approvals = commands.add_parser("approvals", help="List pending or record an agent approval")
    approvals.add_argument("target", nargs="?")
    approvals.add_argument("--decide", metavar="ID")
    approvals.add_argument("--allow", action=argparse.BooleanOptionalAction)


def resolve_target(target=None):
    here = Path.cwd()
    if target is None:
        if is_agent_directory(here) and "schema_version" in read_json(here / "agent.json"):
            return load_package_agent(here)
        raise ArvexError("Specify an installed agent by name or run from a directory with agent.json and instructions.md.")
    if "/" in target or target in (".", ".."):
        candidate = Path(target).expanduser().resolve()
        if not candidate.is_dir():
            raise ArvexError(f"Agent directory does not exist: {target}")
        _, data, _ = package(candidate, expected="agent")
        return load_package_agent(candidate, data=data)
    return load_package_agent(Registry().locate("agent", target))


def workbench_target(target):
    if "/" in target or target in (".", ".."):
        directory = Path(target).expanduser().resolve()
        if not directory.is_dir():
            raise ArvexError(f"Workbench directory does not exist: {target}")
        return directory
    return resolve_target(target).path


def run_command(args):
    from arvex_clt.tools.permissions import console_approval
    from .channels.catalog import require_channel

    agent = resolve_target(args.target)
    require_channel(agent, "terminal")
    if args.run_message is None and not sys.stdin.isatty():
        raise ArvexError("Supply --message in a noninteractive terminal.")
    while True:
        message = args.run_message if args.run_message is not None else input("you> ").strip()
        if message == "/exit":
            return
        if not message:
            continue
        message_id = args.message_id or uuid4().hex
        confirm = console_approval if sys.stdin.isatty() else None
        with agent.chat_session(demo=args.demo, channel="terminal", confirm_tool_access=confirm) as chat:
            callback = (lambda event: print(json.dumps(event), file=sys.stderr, flush=True)) if args.stream else None
            print(chat(message, message_id=message_id, on_event=callback))
        if args.run_message is not None:
            return


def run(args):
    registry = Registry()
    if args.command == "create":
        if args.kind == "agent":
            name = args.name
            if name is None and sys.stdin.isatty():
                name = input("Agent name: ").strip()
            if not name:
                raise ArvexError("Specify --name to create an agent in a noninteractive terminal.")
            instructions = args.instruction_file.read_text(encoding="utf-8") if args.instruction_file else args.instruction
            print(scaffold_agent(Path.cwd(), name, STARTER if instructions is None else instructions))
        elif args.kind == "plugin":
            print(scaffold_plugin(Path.cwd(), args.name))
        else:
            from .registry import valid_name

            destination = Path.cwd() / valid_name(args.name)
            destination.mkdir(mode=0o700)
            settings = destination / ".arvex"
            settings.mkdir(mode=0o700)
            write_json(settings / "project.json", {"name": args.name, "schema_version": 1})
            print(destination)
    elif args.command == "install":
        kind, name, version = registry.install(Path.cwd(), upgrade=args.upgrade, replace=args.replace)
        print(f"Installed {kind} {name} {version}")
    elif args.command == "registry":
        print(registry.path)
    elif args.command == "list":
        for kind, entries in registry.entries().items():
            if args.kind in (None, kind + "s"):
                for name, entry in sorted(entries.items()):
                    print(f"{kind}\t{name}\t{entry['active']}")
    elif args.command == "inspect":
        directory = registry.locate(args.kind, args.name, args.version)
        print(json.dumps(read_json(directory / f"{args.kind}.json"), indent=2, ensure_ascii=False))
    elif args.command == "plugin":
        agent = resolve_target(args.agent)
        settings_path = getattr(args, "settings", None)
        set_plugin(agent, args.name, enabled=args.action == "enable", version=getattr(args, "version", None),
                   settings=read_json(settings_path) if settings_path else None)
        print(f"{args.action.capitalize()}d {args.name} for {agent.name}")
    elif args.command == "run":
        run_command(args)
    elif args.command == "runs":
        from .execution import execution_report, recent_runs

        agent = resolve_target(args.target)
        print(json.dumps(execution_report(agent) if args.usage else recent_runs(agent), indent=2))
    elif args.command == "migrate":
        source = args.source.resolve()
        previous = read_json(source / "agent.json")
        agent = load_agent(source.name.removeprefix("."), source.parent.parent if source.parent.name == "agents" else source.parent)
        target = Path.cwd()
        scaffold_agent(target, args.name or agent.name, agent.instructions)
        path = target / "agent.json"
        carry = {field: previous[field] for field in ("model", "model_source", "model_tier", "context_limit", "max_model_calls", "agent_graph", "graph_checks") if field in previous}
        write_json(path, {**read_json(path), **carry})
        print(target)
    elif args.command == "eval":
        from .platform_eval import evaluate
        result = evaluate(resolve_target(args.target), demo=args.demo)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return int(not result["passed"])
    elif args.command == "benchmark":
        from .platform_eval import benchmark
        print(json.dumps(benchmark(resolve_target(args.target), samples=args.samples), indent=2))
    elif args.command == "approvals":
        from .approval_store import ApprovalStore
        store = ApprovalStore(resolve_target(args.target))
        if args.decide:
            if args.allow is None:
                raise ArvexError("Use --allow or --no-allow to record the decision.")
            store.decide(args.decide, args.allow)
        print(json.dumps(store.pending(), indent=2))
    return 0
