"""Terminal access to the public Python API."""

import argparse
import getpass
from importlib.metadata import version
from pathlib import Path
import sqlite3
import sys

from . import ArvexError, create_agent, load_agent, setup
from .agent import is_agent_directory
from .channels import register_commands, start as start_channel
from .tools.file_manager import FILE_ACCESS


def confirm_file_access(operation, path):
    if not sys.stdin.isatty():
        return False
    print(f"Allow {operation} outside the project at {str(path)!r}? Type yes to allow: ",
          end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() == "yes"


def terminal_chat(agent, *, demo=False):
    print(f"Chat with {agent.name}. Type /exit to leave.")
    with agent.chat_session(demo=demo, confirm_file_access=confirm_file_access) as chat:
        while True:
            message = input("you> ").strip()
            if message == "/exit":
                break
            if message:
                print(chat(message))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="arvex", description="Create and chat with a project-local agent.")
    parser.add_argument("--version", action="version", version=version("arvex"))
    commands = parser.add_subparsers(dest="command", required=True)
    configure = commands.add_parser("setup", help="Prepare shared settings and credentials")
    configure.add_argument("--config-dir")
    configure.add_argument("--model")
    auth = configure.add_mutually_exclusive_group()
    auth.add_argument("--prompt-key", action="store_true", help="Record an OpenAI API key using a hidden prompt")
    auth.add_argument("--chatgpt", nargs="?", const="default", metavar="ACCOUNT",
                      help="Continue with ChatGPT and select its plan for inference")
    auth.add_argument("--claude", nargs="?", const="default", metavar="PROFILE",
                      help="Sign in to Claude Console with Anthropic's ant CLI")
    auth.add_argument("--use-api-key", action="store_true", help="Use the configured or environment OpenAI API key")
    create = commands.add_parser("create-agent", help="Create an agent in the current directory")
    create.add_argument("name")
    create.add_argument("--config-dir")
    create.add_argument("--model")
    create.add_argument("--instructions", default="Be helpful and clear.")
    create.add_argument("--file-access", choices=FILE_ACCESS, default="none")
    permissions = commands.add_parser("configure", help="Change an existing agent's permissions")
    permissions.add_argument("name")
    permissions.add_argument("--file-access", choices=FILE_ACCESS, required=True,
                             help="List and read files, or also create new files")
    config = commands.add_parser("config", help="View and edit an agent in the current project")
    config.add_argument("name", nargs="?", help="Agent name; optional when exactly one exists here")
    config.add_argument("--show", action="store_true", help="Display settings without interactive editing")
    config.add_argument("--json", action="store_true", help="Display settings as JSON without prompting")
    config.add_argument("--rename", help="Rename the agent and its directory, keeping its memory")
    config.add_argument("--model", help="Select this agent's model for the configured provider")
    config.add_argument("--instructions")
    config.add_argument("--config-dir", help="Shared settings and credentials directory")
    config.add_argument("--file-access", choices=FILE_ACCESS, help="Configure filesystem tools: none/read/write")
    config.add_argument("--tools", nargs="*", choices=("filesystem", "terminal"),
                        help="Connect these MCP servers; no names disconnects all. Terminal runs host shell commands")
    config.add_argument("--skills", nargs="*", help="Enable local skill names; pass no names to disable all")
    config.add_argument("--active-channel", choices=("terminal", "telegram"))
    chat = commands.add_parser("chat", help="Chat with an existing agent")
    chat.add_argument("name")
    chat.add_argument("--message", "-m", help="Send one message and exit")
    chat.add_argument("--demo", action="store_true", help="Use the offline demo instead of a model API")
    start = commands.add_parser("start", help="Start an agent on its active channel")
    start.add_argument("name")
    start.add_argument("--demo", action="store_true", help="Use the offline demo instead of a model API")
    mcp = commands.add_parser("mcp", help="Serve local Model Context Protocol tools")
    servers = mcp.add_subparsers(dest="server", required=True)
    filesystem = servers.add_parser("filesystem", help="Serve the agent's file tools over stdio")
    filesystem.add_argument("--agent", required=True)
    terminal = servers.add_parser("terminal", help="Serve the agent's terminal tool over stdio")
    terminal.add_argument("--agent", required=True)
    server = commands.add_parser("server", help="Run this project's agents as a network API")
    server_actions = server.add_subparsers(dest="server_action", required=True)
    server_start = server_actions.add_parser("start", help="Start the project's API server in the background")
    server_start.add_argument("--host", default="0.0.0.0", help="Bind address (default: all network interfaces)")
    server_start.add_argument("--port", type=int, default=8000)
    server_start.add_argument("--demo", action="store_true", help="Use the offline demo instead of a model API")
    server_actions.add_parser("stop", help="Stop the API server for the current project")
    server_actions.add_parser("status", help="Show the current project's API server address and status")
    register_commands(commands)
    args = parser.parse_args(argv)

    try:
        if args.command != "setup" and is_agent_directory(Path.cwd()):
            raise ArvexError("Run this command from the project directory containing the agent folders.")
        if args.command == "setup":
            key = getpass.getpass("OpenAI API key: ") if args.prompt_key else None
            chatgpt = False if args.use_api_key else (True if args.chatgpt else None)
            print(setup(args.config_dir, api_key=key, model=args.model, chatgpt=chatgpt,
                        claude=args.claude is not None, account=args.claude or args.chatgpt or "default"))
        elif args.command == "create-agent":
            agent = create_agent(args.name, config_dir=args.config_dir, model=args.model,
                                 instructions=args.instructions, file_access=args.file_access)
            print(agent.path)
        elif args.command == "configure":
            load_agent(args.name).configure_file_access(args.file_access)
            print(f"File access for {args.name} is {args.file_access}.")
        elif args.command == "config":
            from .configuration import configure_command

            configure_command(load_agent(args.name), args)
        elif args.command == "channel":
            args.channel_handler(load_agent(args.agent), args)
        elif args.command == "server":
            from .server import server_command

            server_command(args)
        elif args.command == "start":
            start_channel(load_agent(args.name), terminal_chat, demo=args.demo)
        elif args.command == "mcp":
            if args.server == "terminal":
                from .tools.terminal_mcp import serve
            else:
                from .tools.filesystem_mcp import serve

            serve(load_agent(args.agent))
        else:
            agent = load_agent(args.name)
            if args.message is not None:
                print(agent.chat(args.message, demo=args.demo, confirm_file_access=confirm_file_access))
            else:
                terminal_chat(agent, demo=args.demo)
    except (ArvexError, OSError, sqlite3.Error) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if args.command == "mcp":
            return 130
        if args.command == "channel":
            print("\nChannel setup cancelled.", file=sys.stderr)
            return 130
        print()
    except EOFError:
        if args.command != "mcp":
            print()
    return 0
