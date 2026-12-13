"""Directory-local client commands; agent administration is intentionally absent."""

import argparse
import getpass
from importlib.metadata import version
import json
import os
import sys

from . import Client, ArvexError, initialize
from .tools.permissions import console_approval
from .sandbox.cli import register_commands as register_sandbox_commands, run as run_sandbox


def main(argv=None):
    parser = argparse.ArgumentParser(prog="arvex-clt", description="Use Arvex agents over HTTP with local tools.")
    parser.add_argument("--version", action="version", version=version("arvex-clt"))
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Connect this directory to an Arvex server")
    init.add_argument("server")
    init.add_argument("--token", help="Client API token; defaults to ARVEX_CLIENT_TOKEN or a hidden prompt")
    init.add_argument("--file-access", choices=("none", "read", "write"), default="write")
    init.add_argument("--terminal", action=argparse.BooleanOptionalAction, default=True,
                      help="Use the agent's terminal tool locally, with approval (default: enabled)")
    init.add_argument("--approval-mode", choices=("ask", "always"), default="ask")
    commands.add_parser("agents", help="List remote agents")
    history = commands.add_parser("history", help="Show an agent's history")
    history.add_argument("agent")
    history.add_argument("--clear", action="store_true", help="Clear the agent's shared chat history, keeping saved memory")
    chat = commands.add_parser("chat", help="Chat with a remote agent using this directory's tools")
    chat.add_argument("agent")
    chat.add_argument("--message", "-m")
    register_sandbox_commands(commands)
    args = parser.parse_args(argv)
    client = None
    try:
        if args.command == "sandbox":
            run_sandbox(args, client=True)
            return 0
        if args.command == "init":
            token = args.token or os.environ.get("ARVEX_CLIENT_TOKEN")
            if not token:
                if not sys.stdin.isatty():
                    raise ArvexError("Set ARVEX_CLIENT_TOKEN or pass --token.")
                token = getpass.getpass("Client API token: ")
            client = initialize(args.server, token, file_access=args.file_access, terminal_access=args.terminal,
                                approval_mode=args.approval_mode)
            print(f"Initialized {client.directory} for {client.server}.")
            return 0
        client = Client.from_directory(confirm_tool_access=console_approval)
        if args.command == "agents":
            print("\n".join(client.agents()))
        elif args.command == "history":
            if args.clear:
                client.clear_history(args.agent)
                print(f"Cleared chat history for {args.agent}. Saved memory is kept.")
            else:
                print(json.dumps(client.history(args.agent), ensure_ascii=False, indent=2))
        elif args.message is not None:
            print(client.chat(args.agent, args.message))
        else:
            client.agents()
            print(f"Chat with {args.agent}. Type /exit to leave.")
            while True:
                message = input("you> ").strip()
                if message == "/exit":
                    break
                if message:
                    print(client.chat(args.agent, message))
    except (ArvexError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print()
    finally:
        if client is not None:
            client.close()
    return 0
