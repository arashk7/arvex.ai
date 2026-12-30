"""Terminal entry points for creating, installing, configuring, and running one agent."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from getpass import getpass
import json
from pathlib import Path
import select
import sys
from importlib.metadata import version

from filelock import Timeout

from arvex_server.registry import Registry, STARTER, private_directory, registry_path
from arvex_server.settings import ArvexError, setup
from arvex_server.structured import parse_json

from .config import create_agent, create_tool, install_agent, load_agent, update_settings, validate_steps
from .runtime import RunControl, read_run, run_agent
from .transcript import run_event_line


def parser():
    commands = argparse.ArgumentParser(prog="arvex", description="Build and run one configurable Python agent at a time.")
    commands.add_argument("--version", action="version", version=version("arvex"))
    actions = commands.add_subparsers(dest="command", required=True)

    agent_actions = actions.add_parser("agent", help="Create and install agent definitions").add_subparsers(dest="agent_command", required=True)
    agent = agent_actions.add_parser("create", help="Create an agent in the current directory")
    agent.add_argument("--name")
    agent.add_argument("--model")
    agent.add_argument("--category", default="General")
    agent.add_argument("--max-steps", type=int)
    instructions = agent.add_mutually_exclusive_group()
    instructions.add_argument("--instruction")
    instructions.add_argument("--instruction-file", type=Path)

    install = agent_actions.add_parser("install", help="Install the current agent in the Arvex library")
    update = install.add_mutually_exclusive_group()
    update.add_argument("--upgrade", action="store_true", help="Install a higher version of the same agent")
    update.add_argument("--replace", action="store_true", help="Explicitly replace this agent's installed definition")
    activate = agent_actions.add_parser("activate-version", help="Switch to an installed agent version")
    activate.add_argument("name")
    activate.add_argument("version")

    listing = actions.add_parser("list", help="Discover installed agents")
    listing.add_argument("kind", choices=("agents",), nargs="?")
    actions.add_parser("registry", help="Show the local registry directory")
    inspect = actions.add_parser("inspect", help="Show the validated settings for an agent")
    inspect.add_argument("kind", choices=("agent",))
    inspect.add_argument("target")

    tools = actions.add_parser("tool", help="Author Python agent tools").add_subparsers(dest="tool_command", required=True)
    scaffold = tools.add_parser("create", help="Generate and register a starter Python tool")
    scaffold.add_argument("name")
    scaffold.add_argument("--agent", help="Installed name or definition directory")

    check_tool = tools.add_parser("check", help="Validate a JSON argument fixture against a registered tool")
    check_tool.add_argument("name")
    check_tool.add_argument("fixture", type=Path)
    check_tool.add_argument("--agent", help="Installed name or definition directory")

    test_tool = tools.add_parser("test", help="Run a registered tool offline with a JSON fixture and its normal approval policy")
    test_tool.add_argument("name")
    test_tool.add_argument("fixture", type=Path)
    test_tool.add_argument("--agent", help="Installed name or definition directory")
    test_tool.add_argument("--workspace", type=Path, required=True, help="Workspace for the actual tool call")

    configuration = actions.add_parser("config", help="View or edit local and installed agent settings")
    configuration.add_argument("target", nargs="?", help="Installed name or definition directory")
    output = configuration.add_mutually_exclusive_group()
    output.add_argument("--show", action="store_true")
    output.add_argument("--json", action="store_true")
    configuration.add_argument("--model")
    configuration.add_argument("--category")
    configuration.add_argument("--max-steps", type=int)
    configuration.add_argument("--tools", type=Path, help="Read the tools object from a JSON file")
    instructions = configuration.add_mutually_exclusive_group()
    instructions.add_argument("--instruction", "--instructions")
    instructions.add_argument("--instruction-file", type=Path)
    configuration.add_argument("--tool", help="Change settings of a registered tool by name")
    configuration.add_argument("--approval", choices=("ask", "allow", "deny"))
    configuration.add_argument("--enabled", action=argparse.BooleanOptionalAction)

    provider_check = actions.add_parser("check-provider", help="Send a minimal live request with the configured provider and model")
    provider_check.add_argument("--agent", help="Installed name or definition directory")

    connect = actions.add_parser("setup", help="Configure OpenAI credentials in private user settings")
    connect.add_argument("--prompt-key", action="store_true", required=True)
    for name in ("run", "gui"):
        command = actions.add_parser(name, help="Run an agent" if name == "run" else "Open the project canvas and agent editor")
        command.add_argument("target", nargs="?", help="Workspace directory or installed agent name" if name == "gui" else "Installed name or definition directory")
        command.add_argument("--workspace", type=Path, help="Explicit working directory for Python tools")
        command.add_argument("--demo", action="store_true", help="Use the offline demo model")
        if name == "gui":
            command.add_argument("--port", type=int, default=0, help="Local port (default: a free port)")
            command.add_argument("--no-browser", action="store_true")
        else:
            command.add_argument("--message", "-m")
            command.add_argument("--stream", action="store_true", help="Print JSON trace events to stderr")
            command.add_argument("--live", action="store_true", help="Enable interactive step edits and approval commands")
            command.add_argument("--workflow", nargs="?", const="workflow", help="Run a saved workflow resource")
            command.add_argument("--workflow-inputs", help="JSON inputs for the saved workflow")

    runs = actions.add_parser("runs", help="Read the most recent run trace or a specific trace")
    runs.add_argument("target", nargs="?")
    runs.add_argument("--id")
    from .workspace_commands import register

    register(actions)
    from .canvas_cli import register as register_canvas

    register_canvas(actions)
    from .extensions_cli import register as register_extensions

    register_extensions(actions)
    from .schedule import register as register_schedule

    register_schedule(actions)
    from .workflow_cli import register as register_workflow

    register_workflow(actions)
    from .loop_cli import register as register_loop

    register_loop(actions)
    return commands


def show_settings(settings):
    print(f"{settings['name']} {settings['version']}  ·  {settings['path']}")
    print(f"\nModel (next run)       {settings['model']}")
    print(f"Maximum steps          {settings['max_steps']}")
    print(f"Library category       {settings['category']}")
    print("\nTools and approvals (next run)")
    if not settings["tools"]:
        print("  No registered tools")
    for name, tool in settings["tools"].items():
        print(f"  {name}  {'enabled' if tool.get('enabled', True) else 'disabled'}  {tool.get('approval', 'ask')}  {tool['entry']}")
    print("\nInstructions (next run)\n" + settings["instructions"])


def interactive_settings(settings):
    show_settings(settings)
    print("Press Enter to keep a setting. To replace multiline instructions, give an instruction file path.")
    model = input("Model ID: ").strip()
    limit = input("Maximum steps: ").strip()
    instructions = input("Instruction file: ").strip()
    changes = {}
    if model:
        changes["model"] = model
    if limit:
        if not limit.isascii() or not limit.isdecimal() or len(limit) > 2:
            raise ArvexError("Enter a maximum step count from 1 to 32.")
        changes["max_steps"] = validate_steps(int(limit))
    if instructions:
        changes["instructions"] = Path(instructions).expanduser().read_text(encoding="utf-8")
    tools = {name: dict(spec) for name, spec in settings["tools"].items()}
    for name, tool in tools.items():
        enabled = input(f"{name} enabled [yes/no]: ").strip().lower()
        approval = input(f"{name} approval [ask/allow/deny]: ").strip().lower()
        if enabled and enabled not in ("yes", "no"):
            raise ArvexError("Choose yes or no for enabled tools.")
        if enabled:
            tool["enabled"] = enabled == "yes"
        if approval:
            tool["approval"] = approval
    if tools != settings["tools"]:
        changes["tools"] = tools
    return changes


def configure(args):
    agent = load_agent(args.target)
    current = agent.settings()
    changes = {key: value for key, value in (("model", args.model), ("max_steps", args.max_steps), ("category", args.category),
               ("instructions", args.instruction_file.read_text(encoding="utf-8") if args.instruction_file else args.instruction))
               if value is not None}
    if args.tools:
        try:
            tools = parse_json(args.tools.read_text(encoding="utf-8"))
        except (ValueError, RecursionError):
            raise ArvexError("The tools file must be valid JSON with unique keys.") from None
        if not isinstance(tools, dict):
            raise ArvexError("The tools file must contain the tools object.")
        changes["tools"] = tools
    if args.approval is not None or args.enabled is not None:
        tools = changes.get("tools", current["tools"])
        if args.tool not in tools or not isinstance(tools[args.tool], dict):
            raise ArvexError("Use --tool with a registered tool name.")
        edits = {key: value for key, value in (("approval", args.approval), ("enabled", args.enabled)) if value is not None}
        changes["tools"] = {**tools, args.tool: {**tools[args.tool], **edits}}
    elif args.tool:
        raise ArvexError("Use --tool with --approval or --enabled/--no-enabled.")
    if not changes and not (args.show or args.json) and sys.stdin.isatty():
        changes = interactive_settings(current)
    if changes:
        current = update_settings(agent, changes, revision=current["revision"]).settings()
    if args.json:
        print(json.dumps(current, indent=2, ensure_ascii=False))
    else:
        show_settings(current)


def _events(event, stream):
    if stream:
        print(json.dumps(event, ensure_ascii=False), file=sys.stderr, flush=True)
    elif event["type"] != "run_started" and (line := run_event_line(event)):
        print(line, file=sys.stderr, flush=True)


def _confirm(action, timeout):
    print(f"Allow {action['tool']} in {action['workspace']} with {json.dumps(action['arguments'])}? [y/N] ",
          file=sys.stderr, end="", flush=True)
    if not select.select([sys.stdin], [], [], timeout)[0]:
        print("Approval expired.", file=sys.stderr)
        return False
    return sys.stdin.readline().strip().lower() in ("y", "yes")


def _live_command(command, control):
    fields = command.split()
    if fields[:1] == [":status"] and len(fields) == 1:
        print(json.dumps(control.snapshot()), file=sys.stderr)
    elif (len(fields) in (2, 3) and fields[0] == ":steps" and fields[1].isascii() and fields[1].isdecimal()
          and len(fields[1]) <= 2 and fields[2:] in ([], ["save"])):
        control.change_limit(int(fields[1]), save=len(fields) == 3)
        print(f"Step limit queued for the next boundary ({'saved for future runs' if len(fields) == 3 else 'this run only'}).", file=sys.stderr)
    elif len(fields) == 2 and fields[0] == ":approve" and fields[1] in ("yes", "no"):
        pending = control.snapshot()["approval"]
        if not pending:
            raise ArvexError("There is no pending tool approval.")
        control.approve(pending["id"], fields[1] == "yes")
    elif fields:
        raise ArvexError("Use :status, :steps NUMBER [save], or :approve yes/no.")


def _live_run(agent, message, workspace, demo, on_event):
    control = RunControl(agent)
    print("Live commands  :status  :steps NUMBER [save]  :approve yes/no", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run_agent, agent, message, workspace=workspace, demo=demo, control=control,
                             confirm=lambda event, seconds: control.ask(event, timeout=seconds), on_event=on_event)
        shown = None
        while not future.done():
            approval = control.snapshot()["approval"]
            if approval and approval["id"] != shown:
                shown = approval["id"]
                print(f"Approval needed for {approval['tool']} in {approval['workspace']}. Enter :approve yes or :approve no.", file=sys.stderr)
            if select.select([sys.stdin], [], [], .12)[0]:
                line = sys.stdin.readline()
                if not line:
                    return future.result()
                try:
                    _live_command(line, control)
                except ArvexError as error:
                    print(f"Error: {error}", file=sys.stderr)
        return future.result()


def run_command(args):
    if args.workflow is not None:
        from .workflow_cli import json_object, main as workflow_main

        if args.live or args.workflow_inputs is not None and args.message is not None:
            raise ArvexError("Workflows use checkpoints for approval. Supply either --message or --workflow-inputs.")
        try:
            inputs = json_object(args.workflow_inputs) if args.workflow_inputs is not None else (
                {"value": args.message} if args.message is not None else {})
        except argparse.ArgumentTypeError as error:
            raise ArvexError(str(error)) from None
        return workflow_main(argparse.Namespace(workflow_action="run", agent=args.target, workspace=args.workspace,
                                               name=None if args.workflow == "workflow" else args.workflow, inputs=inputs, demo=args.demo, stream=args.stream,
                                               json=False))
    if args.workflow_inputs is not None:
        raise ArvexError("Use --workflow with --workflow-inputs.")
    agent = load_agent(args.target)
    interactive = sys.stdin.isatty()
    if args.live and not interactive:
        raise ArvexError("--live requires an interactive terminal.")
    if args.message is None and not interactive:
        raise ArvexError("Supply --message in a noninteractive terminal.")
    while True:
        message = args.message if args.message is not None else input("you> ").strip()
        if args.message is None and message == "/exit":
            return 0
        if not message and args.message is None:
            continue
        agent = load_agent(agent.path if args.target is None or "/" in args.target else args.target)
        def output(event):
            _events(event, args.stream)
        if args.live:
            result = _live_run(agent, message, args.workspace, args.demo, output)
        else:
            result = run_agent(agent, message, workspace=args.workspace, demo=args.demo,
                               confirm=_confirm if interactive else None, on_event=output)
        if result.answer is not None:
            print(result.answer, flush=True)
        if args.message is not None:
            return 0 if result.status == "completed" else 1


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "agent" and args.agent_command == "create":
            name = args.name if args.name is not None else input("Agent name: ").strip() if sys.stdin.isatty() else ""
            if not name:
                raise ArvexError("Provide --name or enter an agent name in an interactive terminal.")
            instructions = args.instruction_file.read_text(encoding="utf-8") if args.instruction_file else args.instruction
            optional = {key: value for key, value in (("model", args.model), ("max_steps", args.max_steps)) if value is not None}
            print(create_agent(name, instructions=STARTER if instructions is None else instructions, category=args.category, **optional))
        elif args.command == "agent" and args.agent_command == "install":
            kind, name, release = install_agent(upgrade=args.upgrade, replace=args.replace)
            print(f"Installed {kind} {name} {release}")
        elif args.command == "agent" and args.agent_command == "activate-version":
            from .config import inspect_package

            Registry().activate_agent_version(args.name, args.version, inspect_package)
            print(f"Activated {args.name} {args.version}")
        elif args.command == "schedule":
            from .schedule import main as schedule_main

            return schedule_main(args)
        elif args.command == "plugin":
            from .extensions_cli import main as extensions_main

            return extensions_main(args)
        elif args.command == "list":
            for name, entry in sorted(Registry().entries()["agent"].items()):
                print(f"agent\t{name}\t{entry['active']}")
        elif args.command == "registry":
            print(registry_path())
        elif args.command == "inspect":
            print(json.dumps(load_agent(args.target).settings(), indent=2, ensure_ascii=False))
        elif args.command == "tool":
            agent = load_agent(args.agent)
            if args.tool_command == "create":
                agent = create_tool(agent, args.name)
                print(agent.tools[args.name].source_path)
            else:
                tool = agent.tools.get(args.name)
                if tool is None:
                    raise ArvexError("Choose a registered Python tool.")
                try:
                    fixture = parse_json(args.fixture.read_text(encoding="utf-8"))
                except (ValueError, RecursionError):
                    raise ArvexError("The fixture must contain valid JSON with unique keys.") from None
                arguments = tool.arguments(fixture)
                if args.tool_command == "check":
                    print(f"Arguments match the schema for {tool.name}.")
                else:
                    events = []
                    request = f"/tool {tool.name} " + json.dumps(arguments, ensure_ascii=False, allow_nan=False)
                    run_agent(agent, request, workspace=args.workspace, demo=True,
                              confirm=_confirm if sys.stdin.isatty() else None, on_event=events.append)
                    results = [event for event in events if event["type"] == "tool_result"]
                    if not results:
                        raise ArvexError("The offline run did not dispatch the tool.")
                    print(json.dumps(results[-1], indent=2, ensure_ascii=False))
                    return 0 if results[-1]["status"] == "ok" else 1
        elif args.command == "config":
            configure(args)
        elif args.command == "check-provider":
            from .workflow_cli import resolve_agent
            from .workflow_runtime import _provider

            agent = resolve_agent(args.agent)
            provider = _provider(agent, False, None)
            step = provider.step("Return a final answer with the text ready.",
                                 [{"role": "user", "content": "Run the connection check."}], None)
            if step.get("status") != "final":
                raise ArvexError("The provider responded, but did not return a final step.")
            print("The configured provider and model returned a valid response.")
        elif args.command == "setup":
            root = private_directory(private_directory(registry_path()) / "provider")
            print(setup(root, api_key=getpass("OpenAI API key: ")))
        elif args.command == "run":
            return run_command(args)
        elif args.command == "runs":
            for event in read_run(load_agent(args.target), args.id):
                print(json.dumps(event, ensure_ascii=False))
        elif args.command == "workspace":
            from .workspace_commands import run_cli

            run_cli(args)
        elif args.command == "workflow":
            from .workflow_cli import main as workflow_main

            return workflow_main(args)
        elif args.command == "loop":
            from .loop_cli import main as loop_main

            return loop_main(args)
        elif args.command == "canvas":
            from .canvas_cli import run as run_canvas

            return run_canvas(args)
        elif args.command == "gui":
            from .canvas import Canvas
            from .workbench import serve as serve_workbench
            from arvex_server.settings import read_json

            target = Path(args.target or ".").expanduser()
            source = None
            if target.is_dir() or args.target is None or "/" in args.target:
                directory = target.resolve()
                canvas = Canvas.for_target(directory)
                manifest = directory / "agent.json"
                standalone = (canvas.directory == directory and manifest.is_file()
                              and read_json(manifest).get("schema_version") == 2)
                source = "local:." if standalone else None
                directory = canvas.directory
            else:
                directory = Path.cwd()
                source = "installed:" + args.target
            return serve_workbench(directory, demo=args.demo, port=args.port, open_browser=not args.no_browser,
                                   source=source, workspace=args.workspace)
    except (Timeout, ArvexError, OSError, UnicodeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except EOFError:
        return 0
    return 0
