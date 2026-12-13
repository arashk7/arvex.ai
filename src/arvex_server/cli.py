"""Administer project agents and the Arvex HTTP service."""

import argparse
import getpass
from importlib.metadata import version
from pathlib import Path
import sqlite3
import sys

from . import ArvexError, create_agent, load_agent, setup
from .agent import agent_names, is_agent_directory
from .channels import register_commands
from .tools.file_manager import FILE_ACCESS
from .models import MODEL_TIERS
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
    setup_parser.add_argument("--reconnect", action="store_true",
                              help="Explicitly reauthorize the selected saved ChatGPT or Claude connection")
    create = commands.add_parser("create-agent", help="Create an agent in agents/NAME")
    create.add_argument("name")
    create.add_argument("--config-dir")
    create.add_argument("--model")
    create.add_argument("--model-tier", choices=MODEL_TIERS, help="Use a general model tier (default: balanced)")
    create.add_argument("--instructions", default=argparse.SUPPRESS)
    create.add_argument("--file-access", choices=FILE_ACCESS, default="write")
    create.add_argument("--approval-mode", choices=("ask", "always"), default="ask")
    create.add_argument("--internet", dest="internet_access", action=argparse.BooleanOptionalAction, default=False,
                        help="Allow internet tools and request sandbox networking within the executing machine's policy")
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
    add_service_options(gui, 9000, inherit=True)
    gui.add_argument("--no-browser", action="store_true", help="Print the address without opening the browser")
    register_commands(commands)
    register_sandbox_commands(commands)
    args = parser.parse_args(argv)

    if args.command is not None and (args.terminal_agent or args.message is not None):
        parser.error("--agent and --message are for terminal chat.")
    if args.command in (None, "gui"):
        launch_parser = gui if args.command == "gui" else parser
        if args.host is not None and not args.serve_api:
            launch_parser.error("--host requires --server.")
        if args.command is None and args.port is not None and not args.serve_api:
            parser.error("--port requires --server in terminal mode.")
    elif args.serve_api or args.host is not None or args.port is not None:
        parser.error("--server, --host, and --port are for terminal chat or gui.")

    try:
        if args.command != "setup" and is_agent_directory(Path.cwd()):
            raise ArvexError("Run this command from the project directory containing the agent folders.")
        if args.command == "sandbox":
            run_sandbox(args)
        elif args.command == "setup":
            key = getpass.getpass("OpenAI API key: ") if args.prompt_key else None
            openai = False if args.use_api_key else (True if args.openai else None)
            print(setup(args.config_dir, api_key=key, model=args.model, openai=openai,
                        claude=args.claude is not None, account=args.claude_account or args.claude or args.openai or "default",
                        reconnect=args.reconnect, **({"claude_account": True} if args.claude_account else {})))
        elif args.command == "create-agent":
            options = {"instructions": args.instructions} if hasattr(args, "instructions") else {}
            agent = create_agent(args.name, config_dir=args.config_dir, model=args.model,
                                 model_tier=args.model_tier,
                                 file_access=args.file_access, approval_mode=args.approval_mode,
                                 internet_access=args.internet_access, **options)
            print(agent.path)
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
            from .server import serve_gui

            serve_gui(host=args.host, port=args.port, demo=False,
                      open_browser=not args.no_browser, network=args.serve_api)
    except (ArvexError, OSError, sqlite3.Error) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if args.command == "channel" and args.channel_action != "start":
            print("\nChannel setup cancelled.", file=sys.stderr)
            return 130
        print()
    except EOFError:
        print()
    return 0
