"""Cancellation and durable protection against replaying interrupted actions."""

from hashlib import sha256
import json
import time

from .settings import ArvexError
from .workflow import WorkflowStore


_READ_ONLY = frozenset(("list", "read", "read_range", "search", "load_skill", "find_tools", "describe_tool",
                        "read_artifact", "list_subagents", "wait_subagents", "set_activity", "select_model", "ask_user",
                        "show_image"))


class TurnSafety:
    def __init__(self, agent, files, message_id, message, attachments=(), *, stop=None, timeout=240):
        self.agent, self.files, self.message_id = agent, files, message_id
        self.store = WorkflowStore(agent)
        self.recorded_action = False
        self.stop = stop
        self.deadline = time.monotonic() + timeout
        self.signature = sha256(json.dumps([message, [
            [item.name, item.media_type, sha256(item.data).hexdigest()] for item in attachments
        ]], ensure_ascii=True).encode()).hexdigest()
        self.check()
        if message_id is not None:
            with self.store.connect() as db:
                previous = db.execute("SELECT status FROM turn_effects WHERE message_id = ?", (message_id,)).fetchone()
            if previous is not None and previous["status"] != "completed":
                raise ArvexError("This message ID belongs to an interrupted turn that may already have performed actions. "
                                 "Check the action outcomes before starting a new request with a new message ID; "
                                 "automatic replay was blocked.")

    def check(self):
        self.agent.check_identity()
        if getattr(self.files, "cancelled", False) or self.stop is not None and self.stop.is_set():
            raise ArvexError("The agent turn was cancelled.")
        if time.monotonic() >= self.deadline:
            raise ArvexError("The task reached its time limit. Continue in a new message.")

    def before_action(self, operation, path, content):
        self.check()
        if self.message_id is None or operation in _READ_ONLY:
            return
        # Commit before dispatch, independently of the transcript transaction.
        # A crash or tool error can leave the outcome unknown; never assume that
        # an error means an external operation did not happen.
        with self.store.connect() as db:
            db.execute("""INSERT INTO turn_effects(message_id, signature, operation, status)
                VALUES (?, ?, ?, 'started') ON CONFLICT(message_id) DO UPDATE SET
                signature = excluded.signature, operation = excluded.operation, status = 'started'""",
                       (self.message_id, self.signature, operation))
        self.recorded_action = True

    def complete(self):
        if self.recorded_action:
            with self.store.connect() as db:
                db.execute("UPDATE turn_effects SET status = 'completed' WHERE message_id = ? AND signature = ?",
                           (self.message_id, self.signature))
