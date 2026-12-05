"""Directory-local client commands; agent administration is intentionally absent."""

import argparse
import getpass
from importlib.metadata import version
import json
import os
import sys

from . import Client, ArvexError, initialize


def main(argv=None):
    parser = argparse.ArgumentParser(prog="arvexclient", description="Use remote Arvex agents with local tools.")
    parser.add_argument("--version", action="version", version=version("arvexclient"))
    commands = parser.add_subparsers(dest="command", required=True)
    init = commands.add_parser("init", help="Connect this directory to an Arvex server")
    init.add_argument("server")
    init.add_argument("--token", help="Client API token; defaults to ARVEX_CLIENT_TOKEN or a hidden prompt")
    init.add_argument("--file-access", choices=("none", "read", "write"), default="read")
    init.add_argument("--terminal", action="store_true", help="Allow shell commands with this machine's user permissions")
    commands.add_parser("agents", help="List remote agents")
    history = commands.add_parser("history", help="Show an agent's history")
    history.add_argument("agent")
    chat = commands.add_parser("chat", help="Chat with a remote agent using this directory's tools")
    chat.add_argument("agent")
    chat.add_argument("--message", "-m")
    args = parser.parse_args(argv)
    try:
        if args.command == "init":
            token = args.token or os.environ.get("ARVEX_CLIENT_TOKEN")
            if not token:
                if not sys.stdin.isatty():
                    raise ArvexError("Set ARVEX_CLIENT_TOKEN or pass --token.")
                token = getpass.getpass("Client API token: ")
            client = initialize(args.server, token, file_access=args.file_access, terminal_access=args.terminal)
            print(f"Initialized {client.directory} for {client.server}.")
            return 0
        client = Client.from_directory()
        if args.command == "agents":
            print("\n".join(client.agents()))
        elif args.command == "history":
            print(json.dumps(client.history(args.agent), ensure_ascii=False, indent=2))
        elif args.message is not None:
            print(client.chat(args.agent, args.message))
        else:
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
    return 0
