"""Relay a bounded agent turn's tool requests to an HTTP client."""

from hashlib import sha256
import json
from threading import Condition, Lock
import time
from uuid import uuid4

from .settings import ArvexError, read_json
from .tools.file_manager import WRITE_OPERATIONS, validate_file_access
from arvex_clt.tools.permissions import validate_approval_mode
from arvex_clt.sandbox import ToolRouter
from .tools.mcp_client import ToolConnections
from .agent_graph import AgentGraph, effective_approval_mode, workflow_settings
from .tools.plugins import internet_access
from arvex_clt.tools.file_manager import LEGACY_FILE_OPERATIONS


class TurnConflict(ArvexError):
    pass


class ClientDisconnected(Exception):
    pass


class RemoteTurn:
    def __init__(self, agent, message, message_id, file_access, terminal_access, demo, *, file_operations=None, client=None, channel="client"):
        self.id = uuid4().hex
        self.agent, self.demo = agent, demo
        self.message, self.message_id = message, message_id
        self.file_access, self.terminal_access = file_access, terminal_access
        self.file_operations = tuple(LEGACY_FILE_OPERATIONS if file_operations is None else file_operations)
        self.condition = Condition()
        self.tool_lock = Lock()
        self.pending = None
        self.reply = None
        self.completed_calls = {}
        self.finished = False
        self.error = None
        self.answer = None
        self.cancelled = False
        self.turn_check = None
        self.created = time.monotonic()
        self.internet = None
        self.client = client
        self.channel = channel
        self.on_usage = client.record_usage if client is not None else None

    def run(self):
        try:
            self.internet = ToolConnections(self.agent)
            self.internet.turn_check = lambda: self.turn_check() if self.turn_check is not None else None
            graph = AgentGraph(workflow_settings(self.agent))
            if graph.accepts(self.channel) and graph.allows("mcp"):
                self.internet.start(internet_only=True)
            if self.cancelled:
                raise ClientDisconnected("The client turn was cancelled.")
            # Receipts for remote-client turns cannot collide with normal chat requests.
            receipt = "client:" + sha256(self.message_id.encode()).hexdigest()
            answer = self.agent._chat(self.message, demo=self.demo, files=self, message_id=receipt,
                                      tool_access=self.permissions(), remote=True, channel=self.channel)
            with self.condition:
                self.answer = answer
        except Exception as error:
            with self.condition:
                self.error = ArvexError(str(error)) if isinstance(error, ClientDisconnected) else error
        finally:
            try:
                if self.internet is not None:
                    self.internet.close()
            except Exception as error:
                if self.error is None:
                    self.error = error
            with self.condition:
                if self.client is not None:
                    self.client.finish(self.id)
                self.finished = True
                self.condition.notify_all()

    def catalog(self):
        return self.internet.catalog() if self.internet is not None else {}

    def describe_mcp(self, target):
        if self.internet is None or self.cancelled:
            raise ArvexError("Server internet tools are unavailable for this turn.")
        return self.internet.describe_mcp(target)

    def call_mcp(self, target, content):
        if self.internet is None or self.cancelled:
            raise ArvexError("Server internet tools are unavailable for this turn.")
        # Remote client tokens grant no host/stdio tool route. Only admin-configured internet services are visible.
        name = target.partition("/")[0]
        client = self.internet.clients.get(name)
        ToolRouter().route("mcp", remote=True, internet=client is not None and ToolRouter.internet_service(client.config))
        return self.internet.call_mcp(target, content, internet_grant=True)

    def permissions(self):
        self.agent.check_identity()
        data = workflow_settings(self.agent)
        validate_file_access(data.get("file_access", "none"))
        validate_approval_mode(data.get("approval_mode", "ask"))
        levels = ("none", "read", "write")
        access = levels[min(levels.index(data.get("file_access", "none")), levels.index(self.file_access))]
        return {"file_access": access, "terminal_access": data.get("terminal_access") is True and self.terminal_access,
                "approval_mode": effective_approval_mode(data), "internet_access": internet_access(data)}

    def execute(self, operation, path, content):
        with self.tool_lock:
            return self._execute(operation, path, content)

    def execute_scoped(self, operation, path, content, scope, *, cancelled=None):
        if operation == "execute":
            raise ArvexError("Subagents cannot execute terminal commands.")
        with self.tool_lock:
            return self._execute(operation, path, content, scope=scope, cancelled=cancelled)

    def _execute(self, operation, path, content, scope=None, cancelled=None):
        if self.turn_check is not None:
            self.turn_check()
        ToolRouter().route(operation, remote=True)
        if operation != "execute" and operation not in self.file_operations:
            raise ArvexError("The client does not support this file operation.")
        permissions = self.permissions()
        if operation == "execute":
            allowed = permissions["terminal_access"]
        else:
            allowed = permissions["file_access"] != "none" and (operation not in WRITE_OPERATIONS or permissions["file_access"] == "write")
        if not allowed:
            raise ArvexError("This tool operation is disabled by the agent or client permissions.")
        with self.condition:
            if self.cancelled:
                raise ClientDisconnected("The client turn was cancelled.")
            self.pending = {"id": uuid4().hex, "operation": operation, "path": path, "content": content,
                            "approval_mode": permissions["approval_mode"], "internet_access": permissions["internet_access"]}
            if scope is not None:
                self.pending["scope"] = scope
            self.reply = None
            self.condition.notify_all()
            deadline = time.monotonic() + 600
            while self.reply is None and not self.cancelled:
                if cancelled is not None and cancelled.is_set():
                    self.pending = None
                    self.condition.notify_all()
                    raise ClientDisconnected("The subagent tool request was cancelled.")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.cancelled = True
                    raise ClientDisconnected("Timed out waiting for a client tool result.")
                self.condition.wait(min(remaining, 0.2) if cancelled is not None else remaining)
            if self.cancelled:
                raise ClientDisconnected("The client turn was cancelled.")
            reply = self.reply
            self.reply = None
            self.pending = None
            if "error" in reply:
                raise ArvexError(reply["error"])
            return reply["result"]

    def response(self):
        with self.condition:
            while not self.finished and not (self.pending is not None and self.reply is None and not self.cancelled):
                self.condition.wait()
            if self.finished:
                if self.error is not None:
                    raise self.error
                return {"turn_id": self.id, "status": "final", "answer": self.answer}
            return {"turn_id": self.id, "status": "tool", "tool_call": dict(self.pending)}

    def submit(self, call_id, payload):
        signature = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        with self.condition:
            if call_id in self.completed_calls:
                if self.completed_calls[call_id] != signature:
                    raise TurnConflict("A different result was already submitted for this tool call.")
            else:
                if self.finished or self.pending is None or self.pending["id"] != call_id:
                    raise TurnConflict("This tool call is not pending for this turn.")
                self.completed_calls[call_id] = signature
                self.reply = payload
                self.condition.notify_all()
        return self.response()

    def cancel(self):
        with self.condition:
            self.cancelled = True
            self.condition.notify_all()
