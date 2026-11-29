"""Terminal access to the public Python API."""

import argparse
import getpass
from importlib.metadata import version
import sqlite3
import sys

from . import ArvexError, create_agent, load_agent, setup


def main(argv=None):
    parser = argparse.ArgumentParser(prog="arvex", description="Create and chat with a project-local agent.")
    parser.add_argument("--version", action="version", version=version("arvex.ai"))
    commands = parser.add_subparsers(dest="command", required=True)
    configure = commands.add_parser("setup", help="Prepare shared settings and credentials")
    configure.add_argument("--config-dir")
    configure.add_argument("--model")
    auth = configure.add_mutually_exclusive_group()
    auth.add_argument("--prompt-key", action="store_true", help="Record an OpenAI API key using a hidden prompt")
    auth.add_argument("--chatgpt", nargs="?", const="default", metavar="ACCOUNT",
                      help="Continue with ChatGPT and select its plan for inference")
    auth.add_argument("--use-api-key", action="store_true", help="Use the configured or environment API key")
    create = commands.add_parser("create-agent", help="Create an agent in the current directory")
    create.add_argument("name")
    create.add_argument("--config-dir")
    create.add_argument("--model")
    create.add_argument("--instructions", default="Be helpful and clear.")
    chat = commands.add_parser("chat", help="Chat with an existing agent")
    chat.add_argument("name", nargs="?")
    chat.add_argument("--message", "-m", help="Send one message and exit")
    chat.add_argument("--demo", action="store_true", help="Use the offline demo instead of a model API")
    args = parser.parse_args(argv)

    try:
        if args.command == "setup":
            key = getpass.getpass("OpenAI API key: ") if args.prompt_key else None
            chatgpt = False if args.use_api_key else (True if args.chatgpt else None)
            print(setup(args.config_dir, api_key=key, model=args.model, chatgpt=chatgpt,
                        account=args.chatgpt or "default"))
        elif args.command == "create-agent":
            agent = create_agent(args.name, config_dir=args.config_dir, model=args.model, instructions=args.instructions)
            print(agent.path)
        else:
            agent = load_agent(args.name)
            if args.message is not None:
                print(agent.chat(args.message, demo=args.demo))
            else:
                print(f"Chat with {agent.name}. Type /exit to leave.")
                while True:
                    message = input("you> ").strip()
                    if message == "/exit":
                        break
                    if message:
                        print(agent.chat(message, demo=args.demo))
    except (ArvexError, OSError, sqlite3.Error) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print()
    return 0
