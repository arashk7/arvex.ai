"""Durable, one-use approval decisions for preflight pauses and live tool review."""

from contextlib import contextmanager, closing
from hashlib import sha256
import json
import os
import sqlite3
import time
from uuid import uuid4

from .settings import ArvexError


class ApprovalPending(ArvexError):
    pass


class ApprovalStore:
    def __init__(self, agent):
        self.agent = agent

    @contextmanager
    def connect(self):
        path = self.agent.state_dir / "approvals.sqlite"
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        with closing(sqlite3.connect(path)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE IF NOT EXISTS approvals (
                id TEXT PRIMARY KEY, message_id TEXT NOT NULL, prompt TEXT NOT NULL, detail TEXT NOT NULL,
                signature TEXT NOT NULL, resumable INTEGER NOT NULL, status TEXT NOT NULL, expires REAL NOT NULL)""")
            yield db

    def offer(self, message, message_id, request, *, allow_resume):
        from .agent_graph import workflow_settings
        from .registry import Registry

        resumable = allow_resume and request.operation == "plugin_input"
        settings = workflow_settings(self.agent)
        bindings = {name: Registry().locate("plugin", name, item["version"]).name
                    for name, item in settings.get("plugins", {}).items()} if resumable else {}
        if resumable:
            from .studio import active_components, component_path

            for item in active_components(self.agent.path, settings):
                bindings[item["id"]] = sha256(component_path(self.agent.path, item["id"]).read_bytes()).hexdigest()
        deployment = self.agent.instance or {}
        signature = sha256(json.dumps([message_id, message, request.message, self.agent.instructions,
                                       settings, bindings, deployment.get("model"), deployment.get("arguments")],
                                      sort_keys=True).encode()).hexdigest()
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM approvals WHERE expires <= ?", (time.time(),))
            if resumable:
                current = db.execute("SELECT id, status FROM approvals WHERE signature = ? ORDER BY rowid DESC LIMIT 1",
                                     (signature,)).fetchone()
                if current is not None:
                    if current["status"] == "approved":
                        db.execute("UPDATE approvals SET status='used' WHERE id=?", (current["id"],))
                        return current["id"], "allowed", resumable
                    if current["status"] in ("pending", "denied"):
                        return current["id"], current["status"], resumable
            identifier = uuid4().hex
            db.execute("INSERT INTO approvals VALUES (?,?,?,?,?,?,?,?)",
                       (identifier, message_id, message, request.message, signature, resumable, "pending", time.time() + 1800))
            return identifier, "pending", resumable

    def pending(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("""SELECT id, message_id, prompt, detail, status FROM approvals
                WHERE resumable=1 AND status IN ('pending', 'approved') AND expires > ? ORDER BY rowid DESC LIMIT 40""",
                (time.time(),))]

    def offer_workflow(self, run_id, prompt):
        identifier = uuid4().hex
        with self.connect() as db:
            db.execute("INSERT INTO approvals VALUES (?,?,?,?,?,?,?,?)",
                       (identifier, run_id, prompt, "Workflow approval", run_id, 2, "pending", time.time() + 1800))
        return identifier

    def workflow_pending(self):
        with self.connect() as db:
            return [dict(row) for row in db.execute("""SELECT id, message_id AS run_id, prompt, status FROM approvals
                WHERE resumable=2 AND status IN ('pending', 'approved', 'denied') AND expires > ?
                ORDER BY rowid DESC LIMIT 40""", (time.time(),))]

    def cancel_workflow(self, run_id):
        with self.connect() as db:
            db.execute("UPDATE approvals SET status='cancelled' WHERE message_id=? AND resumable=2 AND status IN ('pending', 'approved', 'denied')",
                       (run_id,))

    def consume_workflow(self, identifier, run_id):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT status FROM approvals WHERE id=? AND message_id=? AND resumable=2 AND expires>?""",
                             (identifier, run_id, time.time())).fetchone()
            if row is None or row["status"] not in ("approved", "denied"):
                raise ArvexError("Decide the pending approval before resuming the workflow.")
            db.execute("UPDATE approvals SET status='used' WHERE id=?", (identifier,))
            return row["status"] == "approved"

    def decide(self, identifier, allow, *, live=False):
        with self.connect() as db:
            status = "used" if allow and live else "approved" if allow else "denied"
            changed = db.execute("""UPDATE approvals SET status=? WHERE id=? AND status='pending'
                AND (resumable IN (1, 2) OR ?=1) AND expires>?""", (status, identifier, live, time.time())).rowcount
            if not changed:
                raise ArvexError("This approval is no longer pending or can only be decided in its live chat.")


def approval_callback(agent, message, message_id, confirm=None, *, allow_resume=True):
    if not agent.packaged or message_id is None:
        return confirm
    store = ApprovalStore(agent)

    def resolve(request):
        identifier, status, resumable = store.offer(message, message_id, request, allow_resume=allow_resume)
        if status != "pending":
            return status == "allowed"
        if confirm is None:
            if resumable:
                raise ApprovalPending(f"Approval {identifier} is pending. Message ID {message_id}.")
            store.decide(identifier, False, live=True)
            return False
        allowed = confirm(request) is True
        store.decide(identifier, allowed, live=True)
        return allowed

    return resolve
