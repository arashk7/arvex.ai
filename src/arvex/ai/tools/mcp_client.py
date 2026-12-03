"""A lazy stdio MCP connection for a synchronous agent chat session."""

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

from ..settings import ArvexError
from .file_manager import FILE_TOOLS, absolute_file_path


class FileMCPClient:
    def __init__(self, agent, confirm=None):
        self._agent = agent.name
        self._project = agent.path.parent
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
            args=["-P", "-m", "arvex.ai", "mcp", "filesystem", "--agent", self._agent],
            cwd=self._project,
        )
        async with Client(server, mode="legacy", read_timeout_seconds=90,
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

    async def _approval(self, context, params):
        requests = self._requests
        if requests is None or params.mode != "form":
            return ElicitResult(action="decline")
        response = Future()
        requests.put(response)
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
            raise ArvexError("Could not communicate with the filesystem MCP server.") from error

    def _call(self, operation, path, content):
        arguments = {"path": path}
        if operation == "create":
            arguments["content"] = content
        requests = Queue()
        self._requests = requests
        call = self._portal.start_task_soon(self._client.call_tool, FILE_TOOLS[operation], arguments)
        call.add_done_callback(lambda _: requests.put(None))
        try:
            while (response := requests.get()) is not None:
                if response.set_running_or_notify_cancel():
                    approved = False
                    try:
                        approved = self._confirm(operation, absolute_file_path(self._project, path)) is True
                    finally:
                        response.set_result(approved)
            reply = call.result()
        finally:
            self._requests = None
            call.cancel()

        if reply.is_error:
            message = next((block.text for block in reply.content if block.type == "text"),
                           "The filesystem MCP tool failed.")
            raise ArvexError(message)
        if reply.structured_content is None or "result" not in reply.structured_content:
            raise ArvexError("The filesystem MCP tool returned an invalid result.")
        return reply.structured_content["result"]
