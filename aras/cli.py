"""Terminal UI and scriptable owner administration."""

import argparse
import getpass
import importlib.util
import json
import os
from pathlib import Path
import shlex
import sqlite3
import sys

from . import __version__
from .oauth import login, logout, read_record
from .providers import OpenAIProvider
from .retrieval import LocalEmbeddings, import_document, retrieve
from .runtime import Runtime
from .security import ArasError, CAPABILITIES, Context, Denied, checked_path
from .storage import Platform
from .telegram import Telegram


def output(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def audience_context(platform, channel):
    if channel == "terminal":
        return Context.terminal()
    config = platform.config()["telegram"]
    if not config.get("owner_chat"):
        raise ArasError("Telegram has no approved owner chat.")
    # Local owner explicitly inspecting/administering the Telegram audience.
    return Context("owner", "terminal", f"telegram:private:{config['owner_chat']}", True)


def chat(platform, name, demo=False):
    store = platform.store(name)
    context = Context.terminal()
    session_id = store.latest_session(context)
    print(f"Chat with {store.agent['name']}" + (" [OFFLINE DEMO]" if demo else ""))
    print("/back returns to menu; /new, /remember TEXT, /memories, /forget ID, /sources, /help")
    last_sources = []
    while True:
        try:
            text = input("you> ").strip()
        except EOFError:
            return
        except KeyboardInterrupt:
            print("\nLeaving chat.")
            return
        if not text:
            continue
        if text in {"/back", "/exit", "/quit"}:
            return
        try:
            if text == "/help":
                print("Use /remember TEXT for explicit saved memory; /forget ID removes one note. "
                      "/new resets the conversation without deleting saved memory. /sources shows last retrieval.")
            elif text == "/new":
                session_id = store.session(context)
                print("New conversation started.")
            elif text.startswith("/remember "):
                print("Saved:", store.remember(context, text[10:]))
            elif text == "/memories":
                output(store.notes(context))
            elif text.startswith("/forget "):
                store.forget(context, text[8:].strip())
                print("Removed note and its search entries. Independent mentions in conversations remain.")
            elif text == "/sources":
                output(last_sources)
            elif text.startswith("/"):
                print("Unknown command. Use /help.")
            else:
                print(store.agent["name"] + "> ", end="", flush=True)
                result = Runtime(platform).respond(name, context, text, session_id,
                                                   lambda delta: print(delta, end="", flush=True), demo=demo)
                print()
                last_sources = result["sources"]
                if last_sources:
                    print("Sources: " + "; ".join(f"[{s['citation']}] {s['source']} ({s['id']})" for s in last_sources))
        except ArasError as error:
            print("\n" + str(error))
        except KeyboardInterrupt:
            print("\nResponse cancelled. /back returns to the menu.")


def default_data_home():
    """Use the same private storage when the installed CLI runs from any directory."""
    if os.environ.get("ARAS_HOME"):
        return str(Path(os.environ["ARAS_HOME"]).expanduser())
    base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    if not base.is_absolute():
        base = Path.home() / ".local" / "share"
    return str(base / "aras")


def parser():
    root = argparse.ArgumentParser(prog="aras", description="Local agents with private, audience-scoped memory.")
    root.add_argument("--home", default=default_data_home(),
                      help="Data directory (default: ARAS_HOME, $XDG_DATA_HOME/aras, or ~/.local/share/aras)")
    root.add_argument("--version", action="version", version=__version__)
    commands = root.add_subparsers(dest="command")
    commands.add_parser("init")
    commands.add_parser("status")
    commands.add_parser("doctor")
    commands.add_parser("menu")
    talk = commands.add_parser("chat")
    talk.add_argument("agent", nargs="?", default="aras")
    talk.add_argument("--demo", action="store_true", help="Explicit offline demo; no AI request")
    ask = commands.add_parser("ask")
    ask.add_argument("agent")
    ask.add_argument("message")
    ask.add_argument("--demo", action="store_true")
    agents = commands.add_parser("agent").add_subparsers(dest="action", required=True)
    agents.add_parser("list")
    create = agents.add_parser("create")
    create.add_argument("name")
    create.add_argument("--role", default="A helpful general assistant.")
    for action in ("show", "configure"):
        sub = agents.add_parser(action)
        sub.add_argument("agent")
        if action == "configure":
            for option in ("name", "role", "model", "connection"):
                sub.add_argument("--" + option)
    permissions = commands.add_parser("permission").add_subparsers(dest="action", required=True)
    permissions.add_parser("catalog")
    show = permissions.add_parser("show")
    show.add_argument("agent")
    for action in ("grant", "revoke"):
        sub = permissions.add_parser(action)
        sub.add_argument("agent")
        sub.add_argument("capability", choices=sorted(CAPABILITIES))
    memory = commands.add_parser("memory").add_subparsers(dest="action", required=True)
    for action in ("list", "remember", "forget", "clear", "search", "export"):
        sub = memory.add_parser(action)
        sub.add_argument("agent")
        sub.add_argument("--channel", choices=("terminal", "telegram"), default="terminal")
        if action in {"remember", "forget", "search"}:
            sub.add_argument("value")
        if action == "clear":
            sub.add_argument("--include-history", action="store_true")
            sub.add_argument("--yes", action="store_true", required=True, help="Confirm clearing this audience")
    knowledge = commands.add_parser("knowledge").add_subparsers(dest="action", required=True)
    for action in ("import", "list", "search", "remove", "semantic"):
        sub = knowledge.add_parser(action)
        sub.add_argument("agent")
        sub.add_argument("--channel", choices=("terminal", "telegram"), default="terminal")
        if action != "list":
            sub.add_argument("value", help="File, query, chunk ID, or cached model name (off to disable)")
    ai = commands.add_parser("ai").add_subparsers(dest="action", required=True)
    for action in ("login", "logout", "status", "models"):
        sub = ai.add_parser(action)
        sub.add_argument("connection", nargs="?", default="default")
    test = ai.add_parser("test")
    test.add_argument("agent", nargs="?", default="aras")
    plugins = commands.add_parser("plugin").add_subparsers(dest="action", required=True)
    plugins.add_parser("list")
    for action in ("install", "uninstall"):
        sub = plugins.add_parser(action)
        sub.add_argument("plugin", choices=("telegram",))
    telegram = commands.add_parser("telegram").add_subparsers(dest="action", required=True)
    for action in ("status", "pair", "enable", "disable", "run", "queue"):
        telegram.add_parser(action)
    configure = telegram.add_parser("configure")
    configure.add_argument("--agent", default="aras")
    approve = telegram.add_parser("approve")
    approve.add_argument("user_id", type=int)
    resolve = telegram.add_parser("resolve")
    resolve.add_argument("update_id", type=int)
    choices = resolve.add_mutually_exclusive_group(required=True)
    choices.add_argument("--retry", action="store_true", help="May duplicate an uncertain delivery")
    choices.add_argument("--dismiss", action="store_true")
    history = commands.add_parser("runs")
    history.add_argument("agent", nargs="?", default="aras")
    history.add_argument("--channel", choices=("terminal", "telegram"), default="terminal")
    return root


def dispatch(platform, args):
    command = args.command
    if command in {None, "menu"}:
        return menu(platform)
    if command == "init":
        print("Initialized:", platform.root)
        print("Default agent: aras. Run 'python -m aras' for the menu.")
    elif command in {"status", "doctor"}:
        config = platform.config()
        print(f"Aras {__version__}\nData: {platform.root}\nAgents: {len(config['agents'])}")
        print("Telegram:", "enabled" if config["telegram"].get("enabled") else
              "installed" if config["telegram"].get("installed") else "not installed")
        print("Memory: per-agent SQLite; audience isolation; explicit durable memories")
        if command == "doctor":
            print("Python:", sys.version.split()[0], "SQLite:", sqlite3.sqlite_version)
            print("OpenAI auth dependency:", "available" if importlib.util.find_spec("jwt") else "install .[auth]")
            print("Semantic dependency:", "available" if importlib.util.find_spec("sentence_transformers") else "optional; install .[semantic]")
            for agent in config["agents"].values():
                store = platform.store(agent["id"])
                with store.db() as db:
                    print(agent["name"] + " database:", db.execute("PRAGMA integrity_check").fetchone()[0])
            print("No external connection was contacted.")
    elif command == "chat":
        chat(platform, args.agent, args.demo)
    elif command == "ask":
        result = Runtime(platform).respond(args.agent, Context.terminal(), args.message, demo=args.demo)
        output(result)
    elif command == "agent":
        if args.action == "list":
            output(list(platform.config()["agents"].values()))
        elif args.action == "create":
            output(platform.create_agent(args.name, args.role))
        elif args.action == "show":
            output(platform.agent(args.agent))
        else:
            values = {key: getattr(args, key) for key in ("name", "role", "model", "connection")
                      if getattr(args, key) is not None}
            if not values:
                raise ArasError("Supply at least one setting, such as --model MODEL.")
            platform.change_agent(args.agent, values)
            output(platform.agent(args.name or args.agent))
    elif command == "permission":
        if args.action == "catalog":
            output(sorted(CAPABILITIES))
        elif args.action == "show":
            output(platform.agent(args.agent)["permissions"])
        else:
            agent = platform.agent(args.agent)
            permissions = set(agent["permissions"])
            if args.action == "grant":
                permissions.add(args.capability)
            else:
                permissions.discard(args.capability)
            platform.change_agent(args.agent, {"permissions": sorted(permissions)})
            platform.store(args.agent).audit(Context.terminal(), "permission." + args.action, args.capability)
            output(sorted(permissions))
    elif command in {"memory", "knowledge"}:
        store = platform.store(args.agent)
        context = audience_context(platform, args.channel)
        kind = "memory" if command == "memory" else "knowledge"
        if args.action in {"list", "export"}:
            output(store.notes(context, kind))
        elif args.action == "remember":
            print(store.remember(context, args.value))
        elif args.action in {"forget", "remove"}:
            store.forget(context, args.value)
            print("Removed from active storage and search. Independent conversation mentions remain.")
        elif args.action == "clear":
            from .security import file_lock
            from contextlib import ExitStack
            with ExitStack() as stack:
                # Stop the Telegram worker first for a full Telegram erasure.
                if args.channel == "telegram" and args.include_history:
                    stack.enter_context(file_lock(checked_path(platform.locks, "telegram.lock"), blocking=False))
                stack.enter_context(file_lock(checked_path(platform.locks, "agent-" + store.agent_id + ".lock"), blocking=False))
                store.clear(context, args.include_history)
                if args.channel == "telegram" and args.include_history:
                    Telegram(platform).clear_history(platform.config()["telegram"]["owner_chat"], store.agent_id)
            print("Cleared this agent's selected audience" + (" including history." if args.include_history else " notes."))
        elif args.action == "search":
            model = store.agent.get("semantic_model")
            output(retrieve(store, context, args.value, embedder=LocalEmbeddings(model) if model else None))
        elif args.action == "import":
            model = store.agent.get("semantic_model")
            count = import_document(store, context, args.value, LocalEmbeddings(model) if model else None)
            print(f"Indexed {count} chunks for the {args.channel} audience.")
        elif args.action == "semantic":
            from .security import file_lock
            with file_lock(checked_path(platform.locks, "agent-" + store.agent_id + ".lock"), blocking=False):
                embedder = LocalEmbeddings(args.value) if args.value != "off" else None
                # Reindex both kinds for the explicitly selected audience only.
                notes = store.notes(context) + store.notes(context, "knowledge")
                vectors = [(json.dumps(embedder.encode(r["text"])) if embedder else None,
                            embedder.name if embedder else None, r["id"], context.audience) for r in notes]
                with store.db() as db:
                    db.executemany("UPDATE notes SET embedding=?,embedding_model=? WHERE id=? AND audience=?", vectors)
                platform.change_agent(args.agent, {"semantic_model": embedder.name if embedder else None})
                print("Updated semantic configuration. Reindex other audiences explicitly if needed.")
    elif command == "ai":
        if args.action == "login":
            login(platform, args.connection)
        elif args.action == "logout":
            logout(platform, args.connection)
        elif args.action == "status":
            record = read_record(platform, args.connection)
            output({"connection": args.connection, "signed_in": bool(record.get("access_token")),
                    "email": record.get("email"), "expires_at": record.get("expires_at")})
        elif args.action == "models":
            output(OpenAIProvider(platform, args.connection, None).models())
        else:
            result = Runtime(platform).respond(args.agent, Context.terminal(), "Say hello in one short sentence.")
            print(result["answer"])
    elif command == "plugin":
        if args.action == "list":
            output({"telegram": platform.config()["telegram"].get("installed", False)})
        elif args.action == "install":
            Telegram(platform).install()
            print("Telegram installed. Configure it with: telegram configure")
        else:
            Telegram(platform).uninstall()
            print("Telegram uninstalled; credentials and pairing removed. Delivery history retained.")
    elif command == "telegram":
        telegram = Telegram(platform)
        if args.action == "status":
            output(telegram.config)
        elif args.action == "configure":
            telegram.configure(getpass.getpass("Telegram bot token (hidden): "), args.agent)
            print("Configured. Generate a pairing code with: telegram pair")
        elif args.action == "pair":
            if not telegram.config.get("bot_id"):
                raise ArasError("Configure the bot first.")
            code = telegram.pair()
            print(f"Send /pair {code} to @{telegram.config.get('username')} within five minutes.")
            print("Keep 'telegram run' running in another terminal. Then inspect 'telegram status' and approve the pending user ID.")
        elif args.action == "approve":
            telegram.approve(args.user_id)
            print("Owner approved. Grant telegram.reply to the bound agent, then enable Telegram.")
        elif args.action == "enable":
            telegram.enable()
            print("Telegram enabled. Start the worker with: telegram run")
        elif args.action == "disable":
            telegram.update(enabled=False)
            print("Telegram disabled. The worker may still receive pairing requests.")
        elif args.action == "run":
            telegram.run()
        elif args.action == "queue":
            with telegram.db() as db:
                output([dict(r) for r in db.execute("SELECT update_id,state,next_part,error,created FROM inbox ORDER BY update_id DESC LIMIT 30")])
        elif args.action == "resolve":
            telegram.resolve(args.update_id, retry=args.retry)
            print("Delivery queued for retry (an uncertain send may duplicate)." if args.retry else "Delivery dismissed.")
    elif command == "runs":
        output(platform.store(args.agent).runs(audience_context(platform, args.channel)))


def menu(platform):
    while True:
        print("\nARAS\n1. Talk to an agent\n2. Manage agents\n3. AI connections\n4. Plugins and Telegram\n"
              "5. Memory and knowledge\n6. Permissions\n7. Status and diagnostics\n8. Run an owner command\n0. Exit terminal")
        try:
            choice = input("> ").strip()
            if choice == "0":
                return
            if choice == "1":
                name = input("Agent [aras]: ").strip() or "aras"
                chat(platform, name)
            elif choice == "2":
                output(list(platform.config()["agents"].values()))
                name = input("Create an agent (name), or Enter to return: ").strip()
                if name:
                    output(platform.create_agent(name, input("Role [general assistant]: ").strip() or "A helpful general assistant."))
            elif choice == "3":
                print("AI commands: ai login [connection], ai status [connection], ai models [connection], ai test [agent]")
                print("Then: agent configure aras --model MODEL --connection CONNECTION")
                run_prompt(platform)
            elif choice == "4":
                print("Telegram commands: plugin install telegram; telegram configure; telegram pair; telegram status;")
                print("telegram approve USER_ID; permission grant aras telegram.reply; telegram enable; telegram run")
                print("Run the polling worker in a second terminal; exiting this menu does not stop that worker.")
                run_prompt(platform)
            elif choice == "5":
                print("Commands: memory list aras; memory remember aras 'TEXT'; memory forget aras ID")
                print("knowledge import aras FILE; knowledge search aras QUERY; add --channel telegram for that audience")
                run_prompt(platform)
            elif choice == "6":
                print("Commands: permission show aras; permission grant/revoke aras CAPABILITY; permission catalog")
                run_prompt(platform)
            elif choice == "7":
                dispatch(platform, parser().parse_args(["doctor"]))
            elif choice == "8":
                run_prompt(platform)
            else:
                print("Choose a menu number.")
        except (EOFError, KeyboardInterrupt):
            print("\nTerminal closed. Separately started Telegram workers continue running.")
            return
        except (ArasError, OSError, ValueError, sqlite3.Error) as error:
            print(str(error) if isinstance(error, ArasError) else "Local operation failed; check directory access and data integrity.")


def run_prompt(platform):
    command = input("aras command (Enter to return)> ").strip()
    if command:
        try:
            dispatch(platform, parser().parse_args(shlex.split(command)))
        except SystemExit:
            pass


def main(argv=None):
    os.umask(0o077)
    args = parser().parse_args(argv)
    try:
        platform = Platform(args.home)
        dispatch(platform, args)
    except (ArasError, OSError, ValueError, sqlite3.Error) as error:
        print("Error: " + (str(error) if isinstance(error, ArasError) else
                          "Local operation failed; check data access, input, and database integrity."), file=sys.stderr)
        raise SystemExit(1) from None
    except KeyboardInterrupt:
        print("\nStopped.")
        raise SystemExit(130) from None
