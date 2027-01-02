"""Local-only sandbox setup, checks, review and application."""

from dataclasses import asdict
import json
import os
from pathlib import Path

from ..errors import ArvexError
from ..tools.file_manager import _open_directory
from ..tools.permissions import console_approval
from .config import SandboxConfig, load_config
from .executor import ToolExecutor
from .manager import cleanup_stale
from .review import apply_bundle, describe_changes, discard_bundle, read_bundle, saved_bundles, skipped_changes


def register_commands(commands):
    parser = commands.add_parser("sandbox", help="Configure and review machine-local isolated tool execution")
    actions = parser.add_subparsers(dest="sandbox_action", required=True)
    initialize = actions.add_parser("init", help="Enable sandboxing for this project's tools")
    initialize.add_argument("--image", default="python:3.12-slim", help="Trusted image already installed in rootless Docker")
    actions.add_parser("check", help="Verify backend isolation and resource enforcement")
    actions.add_parser("list", help="List saved change sets")
    actions.add_parser("cleanup", help="Reclaim project copies left by crashed or expired sessions")
    for action, description in (("diff", "Show"), ("apply", "Apply to the project"), ("discard", "Forget")):
        command = actions.add_parser(action, help=f"{description} a saved sandbox change set")
        command.add_argument("session", help="Session ID from sandbox list")
    return parser


def run(args, *, client=False, project=None, policy_directory=None):
    project = Path(project or Path.cwd()).resolve()
    policy_directory = Path(policy_directory or project)
    if args.sandbox_action == "init":
        name = ".arvexclient" if client else ".arvex"
        with _open_directory(policy_directory) as directory:
            try:
                os.mkdir(name, 0o700, dir_fd=directory)
            except FileExistsError:
                pass
        config = SandboxConfig.parse({"enabled": True, "image": args.image})
        with _open_directory(policy_directory / name) as directory:
            try:
                descriptor = os.open("sandbox.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                     0o600, dir_fd=directory)
            except FileExistsError:
                raise ArvexError("Sandbox policy already exists; edit its local sandbox.json to change it.") from None
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(asdict(config), stream, indent=2)
                stream.write("\n")
        print(policy_directory / name / "sandbox.json")
        return
    if args.sandbox_action == "check":
        config = load_config(policy_directory, client=client)
        if not config.enabled:
            raise ArvexError("Enable sandboxing with sandbox init before checking the backend.")
        with ToolExecutor(project, config, confirm=console_approval, client=client) as executor:
            reply = executor.execute("list", ".", file_access="read")
            if not reply["ok"]:
                raise ArvexError(reply["error"])
            print(json.dumps(executor.manager.status(), indent=2))
        return
    if args.sandbox_action == "list":
        for bundle in saved_bundles(project):
            state = bundle.get("state", "pending")
            print(f"{bundle['id']}  {len(bundle['changes'])} changed files" + (f"  ({state})" if state != "pending" else ""))
        return
    if args.sandbox_action == "cleanup":
        print(f"Removed {cleanup_stale(project)} stale project copies.")
        return
    if args.sandbox_action == "discard":
        discard_bundle(project, args.session)
        print("Discarded the sandbox change set. The project was not changed.")
        return
    if args.sandbox_action == "apply":
        applied = apply_bundle(project, args.session, confirm=console_approval, policy_directory=policy_directory)
        print(f"Applied {len(applied)} files. Each host write was approved locally.")
        for path in skipped_changes(read_bundle(project, args.session)):
            print(f"Not applied: {path} is a link or too large.")
        return
    bundle = read_bundle(project, args.session)
    for row in describe_changes(project, bundle):
        if row["note"]:
            print(f"{row['action']} {row['path']}: {row['note']}")
        print(row["diff"], end="")
