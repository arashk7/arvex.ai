"""Administer project agents and the Arvex HTTP service."""

import argparse
import getpass
from importlib.metadata import version
from pathlib import Path
import sqlite3
import sys

from . import ArvexError, load_agent, setup
from .agent import agent_names, is_agent_directory
from .channels import register_commands
from .tools.file_manager import FILE_ACCESS
from .endpoints import PRESETS, PROTOCOLS
from .models import MODEL_TIERS
from .settings import config_directory, shared_settings
from . import platform_cli
from arvex_clt.tools.permissions import console_approval
from arvex_clt.sandbox.cli import register_commands as register_sandbox_commands, run as run_sandbox


def choose_agent():
    names = agent_names()
    if len(names) <= 1:
        return load_agent()
    for index, name in enumerate(names, 1):
        print(f"  {index}. {name}")
    while True:
        choice = input("Choose an agent by number or name: ").strip()
        if choice in names:
            return load_agent(choice)
        if choice.isdecimal() and len(choice) <= len(str(len(names))) and 1 <= int(choice) <= len(names):
            return load_agent(names[int(choice) - 1])
        print("Choose one of the listed agents.")


def print_history(agent):
    messages = agent.history()
    if not messages:
        print("No messages yet.")
    for message in messages:
        speaker = "You" if message["role"] == "user" else agent.name
        print(f"{speaker}: {message['content']}")


def local_chat(agent, args):
    from .channels.catalog import require_channel

    with agent.chat_session(confirm_tool_access=console_approval) as chat:
        if args.message is not None:
            require_channel(agent, "terminal")
            print(chat(args.message))
            return
        print(f"Chat with {agent.name}. Use /history to read the transcript or /exit to leave.")
        while True:
            message = input("you> ").strip()
            if message == "/exit":
                return
            if message == "/history":
                print_history(agent)
            elif message:
                try:
                    require_channel(agent, "terminal")
                    print(f"{agent.name}> {chat(message)}")
                except ArvexError as error:
                    print(f"Error: {error}", file=sys.stderr)


def choose(prompt, options):
    """Ask for one option by number or by value."""
    while True:
        answer = input(prompt).strip()
        if answer in options:
            return answer
        if answer.isdecimal() and len(answer) <= 5 and 1 <= int(answer) <= len(options):
            return options[int(answer) - 1]
        print("Choose one of the listed options.")


def connect_llm(directory, args):
    from . import endpoints

    if args.forget:
        endpoints.remove(directory, args.forget)
        print(f"Removed the {args.forget} connection and its key.")
        return 0
    interactive = sys.stdin.isatty()
    service = args.llm
    if not service:
        if not interactive:
            raise ArvexError("Name the service: arvex setup --llm " + "|".join(PRESETS))
        for index, (name, item) in enumerate(PRESETS.items(), 1):
            print(f"{index:>3}. {item['label']}{' (runs on your computer)' if item.get('local') else ''}")
        service = choose("Choose a service by number or name: ", list(PRESETS))
    data = shared_settings(directory)
    saved = data.get("endpoints", {})
    details = {"url": args.url, "protocol": args.protocol, "key_env": args.key_env, "name": args.name}
    if service in saved:
        details.update(preset=saved[service]["preset"], name=args.name or service)
    elif service in PRESETS:
        details["preset"] = service
    else:
        raise ArvexError(f"Unknown service {service!r}. Choose one of: {', '.join([*PRESETS, *sorted(set(saved) - set(PRESETS))])}.")
    preset = PRESETS[details["preset"]]
    name = details["name"] or details["preset"]
    if not preset["url"] and not args.url and name not in saved:
        if not interactive:
            raise ArvexError("Add the server address with --url.")
        details["url"] = input("Server address (for example http://127.0.0.1:8000/v1): ").strip()
    _, record, key = endpoints.resolve(data, **details)
    if args.key_env is None and (args.reconnect or not key) and ("env" in preset or details["preset"] == "custom" and interactive):
        # An unknown server may need no key, so an empty answer is fine there.
        entered = getpass.getpass(f"API key for {preset['label'].removesuffix(' API key')}{'' if 'env' in preset else ' (press Enter for none)'}: ").strip()
        if entered:
            details["api_key"] = entered
    model = args.model
    if model is None and interactive and (args.reconnect or name not in saved):
        models = endpoints.discover(data, **details)[3]
        if models and len(models) > 1:
            shown = models[:40]
            for index, item in enumerate(shown, 1):
                print(f"{index:>3}. {item}")
            if len(models) > len(shown):
                print(f"     … and {len(models) - len(shown)} more. You can type any model ID.")
            answer = input("Choose a model by number or ID: ").strip()
            model = shown[int(answer) - 1] if answer.isdecimal() and len(answer) < 4 and 1 <= int(answer) <= len(shown) else answer
        elif models is None:
            model = input("Model ID: ").strip()
    connection = endpoints.connect(directory, model=model, **details)
    print(f"Connected to {connection['label']} at {connection['url']} with {connection['model']}.")
    print(f"Saved in {directory}. Test it with: arvex check-provider", file=sys.stderr)
    return 0


def print_models(directory):
    from .endpoints import saved_endpoints
    from .models import model_tiers
    from .project_config import available_models

    saved = saved_endpoints(directory)
    for item in saved:
        print(f"{'*' if item['active'] else ' '} {item['name']}: {item['label']} at {item['url']} with {item['model']}")
    if saved:
        print("* is the active connection. Switch with: arvex setup --llm NAME\n")
    result = available_models(directory)
    used = {}
    for tier, model in model_tiers(directory).items():
        used.setdefault(model, []).append(tier)
    for model in result["models"]:
        print(model + (f"  [{', '.join(used[model])}]" if model in used else ""))
    if note := result.get("note"):
        print(note, file=sys.stderr)


def add_service_options(parser, default_port, *, inherit=False):
    parser.add_argument("--server", dest="serve_api", action="store_true",
                        default=argparse.SUPPRESS if inherit else False,
                        help="Enable the project API for network clients")
    parser.add_argument("--host", default=argparse.SUPPRESS if inherit else None,
                        help="Bind address for --server (default: all network interfaces)")
    parser.add_argument("--port", type=int, default=argparse.SUPPRESS if inherit else None,
                        help=f"Listener port (default: first available from {default_port})")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="arvex", description="Chat with project agents in the terminal.")
    parser.add_argument("--version", action="version", version=version("arvex"))
    parser.add_argument("--agent", dest="terminal_agent", metavar="NAME",
                        help="Choose the terminal chat agent by name")
    parser.add_argument("--message", "-m", help="Send a single terminal chat message")
    add_service_options(parser, 8000)
    commands = parser.add_subparsers(dest="command")
    setup_parser = commands.add_parser("setup", help="Prepare shared settings and credentials")
    setup_parser.add_argument("--config-dir")
    setup_parser.add_argument("--user", action="store_true", help="Configure the user-level provider for portable agents")
    setup_parser.add_argument("--model")
    auth = setup_parser.add_mutually_exclusive_group()
    auth.add_argument("--prompt-key", action="store_true", help="Record an OpenAI API key using a hidden prompt")
    auth.add_argument("--openai", nargs="?", const="default", metavar="ACCOUNT",
                      help="Sign in to OpenAI with your ChatGPT account")
    auth.add_argument("--claude", nargs="?", const="default", metavar="PROFILE",
                      help="Sign in to Claude Console with Anthropic's ant CLI")
    auth.add_argument("--claude-account", nargs="?", const="default", metavar="ACCOUNT",
                      help="Use your Claude plan through the official Claude Code runtime")
    auth.add_argument("--use-api-key", action="store_true", help="Use the configured or environment OpenAI API key")
    auth.add_argument("--llm", nargs="?", const="", metavar="SERVICE",
                      help="Connect a local model or any LLM API: " + ", ".join(PRESETS) + ", or the name of a saved connection")
    auth.add_argument("--forget", metavar="NAME", help="Remove a saved --llm connection and its key")
    setup_parser.add_argument("--url", help="Server address for --llm, such as http://127.0.0.1:8000/v1")
    setup_parser.add_argument("--name", help="Save this --llm connection under its own name")
    setup_parser.add_argument("--protocol", choices=PROTOCOLS, help="API style of the --llm server (default: openai)")
    setup_parser.add_argument("--key-env", metavar="VARIABLE", help="Read the --llm key from this environment variable on every run")
    setup_parser.add_argument("--reconnect", action="store_true",
                              help="Explicitly reauthorize the selected saved ChatGPT or Claude connection")
    models = commands.add_parser("models", help="List the connected LLM's models and the saved LLM connections")
    models.add_argument("--user", action="store_true", help="Use the user-level connection for portable agents")
    config = commands.add_parser("config", help="View and edit an agent in the current project")
    config.add_argument("name", nargs="?", help="Agent name; optional when exactly one exists here")
    config.add_argument("--show", action="store_true", help="Display settings without interactive editing")
    config.add_argument("--json", action="store_true", help="Display settings as JSON without prompting")
    config.add_argument("--rename", help="Rename the agent and its directory, keeping its memory")
    config.add_argument("--model", help="Select this agent's model for the configured provider")
    config.add_argument("--model-tier", choices=MODEL_TIERS, help="Choose the fast, balanced, or advanced general model")
    config.add_argument("--instructions")
    config.add_argument("--config-dir", help="Shared settings and credentials directory")
    config.add_argument("--file-access", choices=FILE_ACCESS, help="Configure filesystem tools: none/read/write")
    config.add_argument("--approval-mode", choices=("ask", "always"), help="Approve protected operations per call or always")
    config.add_argument("--internet", dest="internet_access", action=argparse.BooleanOptionalAction, default=None,
                        help="Allow or disable internet tools and sandbox networking for this agent")
    config.add_argument("--desktop", dest="desktop_access", action=argparse.BooleanOptionalAction, default=None,
                        help="Let this agent ask to use your desktop through Vexpilot during a chat")
    config.add_argument("--tools", nargs="*", choices=("filesystem", "terminal"),
                        help="Enable these local plugins; no names disables all. Terminal follows the local sandbox policy")
    config.add_argument("--skills", nargs="*", help="Enable local skill names; pass no names to disable all")
    config.add_argument("--active-channel", choices=("terminal", "telegram"))
    config.add_argument("--planning", dest="planning_enabled", action=argparse.BooleanOptionalAction, default=None)
    config.add_argument("--subagents", dest="subagents_enabled", action=argparse.BooleanOptionalAction, default=None)
    config.add_argument("--subagent-access", choices=FILE_ACCESS)
    config.add_argument("--max-subagents", type=int)
    commands.add_parser("agents", help="List agents in the current project")
    history = commands.add_parser("history", help="Read an agent's chat history")
    history.add_argument("name", nargs="?")
    history.add_argument("--clear", action="store_true", help="Clear chat history while keeping saved memory")
    gui = commands.add_parser("gui", help="Open the project workbench in a browser")
    gui.add_argument("target", nargs="?", help="Installed agent name or path to a project or agent directory")
    gui.add_argument("--demo", action="store_true", help="Use the offline demo model in the local workbench")
    add_service_options(gui, 9000, inherit=True)
    gui.add_argument("--no-browser", action="store_true", help="Print the address without opening the browser")
    register_commands(commands)
    sandbox = register_sandbox_commands(commands)
    sandbox.add_argument("--agent", dest="sandbox_target", metavar="NAME_OR_DIRECTORY")
    platform_cli.register(commands)
    args = parser.parse_args(argv)

    if args.command is not None and (args.terminal_agent or args.message is not None):
        parser.error("--agent and --message are for terminal chat.")
    if args.command in (None, "gui"):
        launch_parser = gui if args.command == "gui" else parser
        if args.host is not None and not args.serve_api:
            launch_parser.error("--host requires --server.")
        if args.command is None and args.port is not None and not args.serve_api:
            parser.error("--port requires --server in terminal mode.")
        if args.command == "gui" and args.serve_api:
            gui.error("The canvas is local. Start the project API separately with --server.")
    elif args.serve_api or args.host is not None or args.port is not None:
        parser.error("--server, --host, and --port are for terminal chat or gui.")

    try:
        if args.command in platform_cli.COMMANDS:
            return platform_cli.run(args)
        if args.command not in ("setup", "models", "gui", "sandbox") and is_agent_directory(Path.cwd()):
            raise ArvexError("Run this command from the project directory containing the agent folders.")
        if args.command == "sandbox":
            from .project_config import sandbox_policy_root
            from .project_directory import work_directory

            project = platform_cli.resolve_target(args.sandbox_target).project if args.sandbox_target else Path.cwd()
            # Agents keep change sets beside the files they work on, which a project may place elsewhere.
            run_sandbox(args, project=work_directory(project), policy_directory=sandbox_policy_root(project))
        elif args.command == "setup":
            from .registry import private_directory, registry_path

            if args.llm is None and any((args.url, args.name, args.protocol, args.key_env)):
                raise ArvexError("--url, --name, --protocol, and --key-env belong to --llm.")
            openai = False if args.use_api_key else (True if args.openai else None)
            config = args.config_dir
            if config is None and (args.user or is_agent_directory(Path.cwd())):
                config = private_directory(registry_path()) / "provider"
            if args.llm is not None or args.forget:
                return connect_llm(config_directory(config), args)
            key = getpass.getpass("OpenAI API key: ") if args.prompt_key else None
            print(setup(config, api_key=key, model=args.model, openai=openai,
                        claude=args.claude is not None, account=args.claude_account or args.claude or args.openai or "default",
                        reconnect=args.reconnect, **({"claude_account": True} if args.claude_account else {})))
        elif args.command == "models":
            from .registry import private_directory, registry_path

            shared = args.user or is_agent_directory(Path.cwd())
            print_models(private_directory(registry_path()) / "provider" if shared else config_directory())
        elif args.command == "agents":
            for name in agent_names():
                from .workflow import WorkflowStore
                store = WorkflowStore(load_agent(name))
                state = store.snapshot()
                label = state.get("activity") or state["status"]
                print(f"{name} [{label}]")
                for child in reversed(store.tasks(archived=False)):
                    label = child.get("activity") or child["status"]
                    print(f"  {child['name']} [{label}] model={child['tier']} template={child['template']}")
        elif args.command == "history":
            agent = load_agent(args.name) if args.name else choose_agent()
            if args.clear:
                agent.clear_history()
                print(f"Cleared chat history for {agent.name}. Saved memory is kept.")
            else:
                print_history(agent)
        elif args.command == "config":
            from .configuration import configure_command

            configure_command(load_agent(args.name), args)
        elif args.command == "channel":
            args.channel_handler(load_agent(args.agent), args)
        elif args.command is None:
            agent = load_agent(args.terminal_agent) if args.terminal_agent else choose_agent()
            if args.serve_api:
                from .server import serve_project

                output = sys.stderr if args.message is not None else sys.stdout
                with serve_project(host=args.host, port=args.port, output=output):
                    local_chat(agent, args)
            else:
                local_chat(agent, args)
        elif args.command == "gui":
            from arvex.cli import main as canvas_main

            command = ["gui"]
            if args.target:
                command.append(args.target)
            if args.port is not None:
                command.extend(("--port", str(args.port)))
            if args.demo:
                command.append("--demo")
            if args.no_browser:
                command.append("--no-browser")
            return canvas_main(command)
    except (ArvexError, OSError, sqlite3.Error, UnicodeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if args.command == "run":
            return 130
        if args.command == "channel" and args.channel_action != "start":
            print("\nChannel setup cancelled.", file=sys.stderr)
            return 130
        print()
    except EOFError:
        print()
    return 0
