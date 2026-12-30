"""Durable daily workflow schedules with an explicit local worker."""

from datetime import datetime, time, timezone
import json
from pathlib import Path
from time import sleep
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from filelock import FileLock, Timeout

from arvex_server.registry import private_directory, registry_path, valid_name
from arvex_server.settings import ArvexError, read_json, write_json

from . import workflow_definition, workflow_runtime
from .workflow_cli import json_object, resolve_agent


def register(actions):
    parser = actions.add_parser("schedule", help="Manage durable local workflow schedules")
    commands = parser.add_subparsers(dest="schedule_action", required=True)
    add = commands.add_parser("add", help="Schedule a workflow once per local calendar day")
    add.add_argument("name")
    add.add_argument("--agent", required=True)
    add.add_argument("--workflow", required=True)
    add.add_argument("--workspace", type=Path, required=True)
    add.add_argument("--at", required=True, help="Local HH:MM")
    add.add_argument("--timezone", required=True, help="IANA time zone, for example Europe/Berlin")
    add.add_argument("--inputs", type=json_object, default={})
    add.add_argument("--live", action="store_true", help="Use the configured live provider")
    for action in ("disable", "enable"):
        commands.add_parser(action).add_argument("name")
    for action in ("cancel", "resume"):
        commands.add_parser(action).add_argument("id")
    for action in ("list", "history", "tick", "serve"):
        commands.add_parser(action)


def due_slot(now, hour, zone):
    """Use the first occurrence of an ambiguous time and skip nonexistent times."""
    day = now.astimezone(zone).date()
    local = datetime.combine(day, hour).replace(tzinfo=zone, fold=0)
    instant = local.astimezone(timezone.utc)
    if instant.astimezone(zone).replace(tzinfo=None) != local.replace(tzinfo=None) or now < instant:
        return None
    return day.isoformat()


class ScheduleStore:
    def __init__(self):
        self.root = private_directory(registry_path())
        self.path = self.root / "schedules.json"
        self.lock = FileLock(self.root / ".schedules.lock", mode=0o600)
        self.worker = FileLock(self.root / ".schedule-worker.lock", mode=0o600, timeout=0)

    def state(self):
        try:
            return read_json(self.path)
        except FileNotFoundError:
            return {"schedules": {}, "runs": {}}

    def add(self, args):
        valid_name(args.name)
        workspace = args.workspace.expanduser().resolve()
        if not workspace.is_dir():
            raise ArvexError("Choose an existing workflow workspace.")
        try:
            hour = time.fromisoformat(args.at)
            ZoneInfo(args.timezone)
            if args.at != hour.strftime("%H:%M"):
                raise ValueError
        except (ValueError, ZoneInfoNotFoundError):
            raise ArvexError("Choose an HH:MM time and a valid IANA timezone.") from None
        agent = resolve_agent(args.agent, workspace)
        target = str(agent.path) if "/" in args.agent or args.agent in (".", "..") or args.agent.startswith("~") else args.agent
        if workflow_definition.read(agent.path, args.workflow) is None:
            raise ArvexError("Choose a saved workflow.")
        with self.lock:
            state = self.state()
            if args.name in state["schedules"]:
                raise ArvexError("That schedule already exists.")
            state["schedules"][args.name] = {"agent": target, "workspace": str(workspace), "workflow": args.workflow,
                                              "at": args.at, "timezone": args.timezone, "inputs": args.inputs,
                                              "demo": not args.live, "enabled": True, "last_slot": None}
            write_json(self.path, state)

    def enabled(self, name, value):
        with self.lock:
            state = self.state()
            if name not in state["schedules"]:
                raise ArvexError("Schedule was not found.")
            state["schedules"][name]["enabled"] = value
            write_json(self.path, state)

    def cancel(self, identifier):
        with self.lock:
            state = self.state()
            run = state["runs"].get(identifier)
            if not run or run["status"] not in ("running", "paused"):
                raise ArvexError("Choose a running or paused scheduled run.")
            if run["status"] == "paused":
                spec = state["schedules"][run["name"]]
                agent = resolve_agent(spec["agent"], Path(spec["workspace"]))
                workflow_runtime.cancel_paused(agent, run["workflow_run"])
                run["status"] = "cancelled"
                run.pop("approval_id", None)
            else:
                run["cancel_requested"] = True
            write_json(self.path, state)

    def _recover(self, state):
        for run in state["runs"].values():
            if run["status"] == "running":
                run["status"] = "interrupted"
                run["error"] = "The worker exited before recording the outcome. This occurrence will not be replayed."

    def tick(self, now=None):
        now = now or datetime.now(timezone.utc)
        try:
            with self.worker:
                with self.lock:
                    state = self.state()
                    self._recover(state)
                    write_json(self.path, state)
                    names = list(state["schedules"])
                started = []
                for name in names:
                    with self.lock:
                        state = self.state()
                        spec = state["schedules"][name]
                        if not spec["enabled"]:
                            continue
                        slot = due_slot(now, time.fromisoformat(spec["at"]), ZoneInfo(spec["timezone"]))
                        if not slot or (spec["last_slot"] and slot <= spec["last_slot"]):
                            continue
                        spec["last_slot"] = slot
                        overlap = any(run["name"] == name and run["status"] == "paused" for run in state["runs"].values())
                        identifier = uuid4().hex
                        state["runs"][identifier] = {"name": name, "slot": slot, "status": "skipped" if overlap else "running"}
                        write_json(self.path, state)
                    if not overlap:
                        self._execute(identifier, spec)
                    started.append(identifier)
                return started
        except Timeout:
            return []

    def resume(self, identifier):
        with self.worker:
            with self.lock:
                state = self.state()
                self._recover(state)
                run = state["runs"].get(identifier)
                if not run or run["status"] != "paused":
                    raise ArvexError("Choose a scheduled run paused for approval.")
                spec = state["schedules"][run["name"]]
                checkpoint = run["workflow_run"]
                run["status"] = "running"
                write_json(self.path, state)
            return self._execute(identifier, spec, checkpoint)

    def _execute(self, identifier, spec, checkpoint=None):
        def event(value):
            if value["type"] == "node_started":
                with self.lock:
                    if self.state()["runs"][identifier].get("cancel_requested"):
                        raise workflow_runtime.WorkflowLimit("scheduled_cancel", "Scheduled run cancelled before the next node.")

        try:
            workspace = Path(spec["workspace"])
            agent = resolve_agent(spec["agent"], workspace)
            result = workflow_runtime.run(agent, workspace=workspace, inputs=spec["inputs"], name=spec["workflow"],
                                          demo=spec["demo"], run_id=checkpoint, on_event=event)
            updates = {"status": "cancelled" if result.get("limit") == "scheduled_cancel" else result["status"],
                       "workflow_run": result["run_id"]}
            if result.get("approval"):
                updates["approval_id"] = result["approval"]["id"]
            if result.get("error"):
                updates["error"] = result["error"]
        except (ArvexError, OSError) as error:
            updates = {"status": "paused" if checkpoint else "failed", "error": str(error)}
        with self.lock:
            state = self.state()
            run = state["runs"][identifier]
            run.pop("error", None)
            if updates["status"] != "paused":
                run.pop("approval_id", None)
            run.update(updates)
            write_json(self.path, state)
            return run


def main(args):
    store = ScheduleStore()
    action = args.schedule_action
    if action == "add":
        store.add(args)
    elif action in ("enable", "disable"):
        store.enabled(args.name, action == "enable")
    elif action == "cancel":
        store.cancel(args.id)
    elif action == "resume":
        print(json.dumps(store.resume(args.id), indent=2))
    elif action in ("list", "history"):
        print(json.dumps(store.state()["schedules" if action == "list" else "runs"], indent=2))
    elif action == "tick":
        print(json.dumps(store.tick()))
    else:
        while True:
            store.tick()
            sleep(10)
    return 0
