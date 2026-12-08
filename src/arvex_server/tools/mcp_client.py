"""Managed stdio MCP connections for a synchronous agent chat session."""

import asyncio
from concurrent.futures import Future
from contextlib import ExitStack, suppress
from queue import Queue
import sys

from anyio import Event
from anyio.from_thread import start_blocking_portal
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters
from mcp.types import ElicitResult
from arvex_clt.tools.permissions import ApprovalRequest, command_warning

from ..settings import ArvexError, read_json
from .file_manager import FILE_TOOLS, absolute_file_path


class FileMCPClient:
    server = "filesystem"
    operations = FILE_TOOLS

    def __init__(self, agent, confirm=None):
        self._agent = agent.name
        self._project = agent.project
        self._confirm = confirm
        self._connection = ExitStack()
        self._client = None
        self._requests = None

    def close(self):
        try:
            # A disconnection can also fail shutdown after the tool call reports it.
            with suppress(Exception):
                self._connection.close()
        finally:
            self._client = None
            self._requests = None

    async def _connect(self, *, task_status):
        server = StdioServerParameters(
            command=sys.executable,
            args=["-P", "-m", "arvex_server", "mcp", self.server, "--agent", self._agent],
            cwd=self._project,
        )
        async with Client(server, mode="legacy", read_timeout_seconds=660,
                          elicitation_callback=self._approval if self._confirm is not None else None) as client:
            stop = Event()
            task_status.started((client, stop))
            await stop.wait()

    def _start(self):
        with ExitStack() as stack:
            portal = stack.enter_context(start_blocking_portal())
            task, (client, stop) = portal.start_task(self._connect)
            stack.callback(task.result)
            stack.callback(portal.call, stop.set)
            self._connection = stack.pop_all()
        self._portal, self._client = portal, client

    def start(self):
        if self._client is None:
            try:
                self._start()
                self._portal.call(self._client.list_tools)
            except Exception as error:
                self.close()
                raise ArvexError(f"Could not initialize the {self.server} MCP server.") from error

    async def _approval(self, context, params):
        requests = self._requests
        if requests is None or params.mode != "form":
            return ElicitResult(action="decline")
        response = Future()
        requests.put((response, params.message))
        approved = await asyncio.wrap_future(response)
        if approved:
            return ElicitResult(action="accept", content={"approved": True})
        return ElicitResult(action="decline")

    def execute(self, operation, path, content):
        try:
            if self._client is None:
                self._start()
            return self._call(operation, path, content)
        except ArvexError:
            raise
        except Exception as error:
            self.close()
            raise ArvexError(f"Could not communicate with the {self.server} MCP server.") from error

    def _arguments(self, operation, path, content):
        arguments = {"path": path}
        if operation in ("create", "edit"):
            arguments["content"] = content
        return arguments

    def _approval_request(self, operation, path, content, message):
        return ApprovalRequest(operation, absolute_file_path(self._project, path), content, message)

    def _call(self, operation, path, content):
        arguments = self._arguments(operation, path, content)
        requests = Queue()
        self._requests = requests
        call = self._portal.start_task_soon(self._client.call_tool, self.operations[operation], arguments)
        call.add_done_callback(lambda _: requests.put(None))
        try:
            while (request := requests.get()) is not None:
                response, message = request
                if response.set_running_or_notify_cancel():
                    approved = False
                    try:
                        approved = self._confirm(self._approval_request(operation, path, content, message)) is True
                    finally:
                        response.set_result(approved)
            reply = call.result()
        finally:
            self._requests = None
            call.cancel()

        if reply.is_error:
            message = next((block.text for block in reply.content if block.type == "text"),
                           f"The {self.server} MCP tool failed.")
            raise ArvexError(message)
        if reply.structured_content is None or "result" not in reply.structured_content:
            raise ArvexError(f"The {self.server} MCP tool returned an invalid result.")
        return reply.structured_content["result"]


class TerminalMCPClient(FileMCPClient):
    server = "terminal"
    operations = {"execute": "run_command"}

    def _arguments(self, operation, path, content):
        return {"command": content, "cwd": path or "."}

    def _approval_request(self, operation, path, content, message):
        return ApprovalRequest(operation, (self._project / (path or ".")).resolve(strict=True), content,
                               "Terminal commands require explicit confirmation.", command_warning(content))


def connected_tools(data):
    """Resolve legacy file permissions and explicit terminal access to MCP servers."""
    from .file_manager import validate_file_access

    access = data.get("file_access", "none")
    validate_file_access(access)
    terminal = data.get("terminal_access", False)
    if not isinstance(terminal, bool):
        raise ArvexError("terminal_access must be a boolean.")
    return (["filesystem"] if access != "none" else []) + (["terminal"] if terminal else [])


class ToolConnections:
    def __init__(self, agent, confirm=None):
        self.agent = agent
        self.clients = {"filesystem": FileMCPClient(agent, confirm), "terminal": TerminalMCPClient(agent, confirm)}

    def start(self):
        try:
            for name in connected_tools(read_json(self.agent.path / "agent.json")):
                self.clients[name].start()
        except BaseException:
            self.close()
            raise

    def close(self):
        for client in reversed(list(self.clients.values())):
            client.close()

    def execute(self, operation, path, content):
        name = "terminal" if operation == "execute" else "filesystem"
        if name not in connected_tools(read_json(self.agent.path / "agent.json")):
            raise ArvexError(f"The {name} tool is disabled for this agent.")
        return self.clients[name].execute(operation, path, content)
