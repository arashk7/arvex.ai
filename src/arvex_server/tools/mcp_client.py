"""Arvex-only client connections to user-configured external MCP services."""

from contextlib import ExitStack, suppress
from urllib.parse import urlparse

from anyio import Event
from anyio.from_thread import start_blocking_portal
from arvex_clt.tools.permissions import ApprovalRequest
from arvex_clt.sandbox import ToolRouter

from ..agent_graph import effective_approval_mode, requires_review, workflow_settings
from ..settings import ArvexError, read_json
from ..structured import parse_json, validate_json
from .plugins import PluginServices, internet_access, permission_state


def validate_mcp_servers(servers):
    if not isinstance(servers, dict):
        raise ArvexError("mcp_servers must be an object keyed by service name.")
    for name, config in servers.items():
        if not isinstance(name, str) or not name or '/' in name or not isinstance(config, dict):
            raise ArvexError("Each MCP service needs a name without slashes and a connection object.")
        transport = config.get("transport", "stdio")
        allowed = {"transport", "command", "args", "cwd", "env"} if transport == "stdio" else {"transport", "url", "execution"}
        if config.keys() - allowed:
            raise ArvexError(f"Unknown connection settings for MCP service {name}.")
        if transport == "stdio":
            if not isinstance(config.get("command"), str) or not config["command"].strip():
                raise ArvexError(f"MCP service {name} needs a command.")
            if not isinstance(config.get("args", []), list) or any(not isinstance(arg, str) for arg in config.get("args", [])):
                raise ArvexError("MCP args must be a list of strings.")
            if "cwd" in config and (not isinstance(config["cwd"], str) or not config["cwd"].strip()):
                raise ArvexError("MCP cwd must be a nonempty directory path.")
            environment = config.get("env", {})
            if not isinstance(environment, dict) or any(not isinstance(item, str) for pair in environment.items() for item in pair):
                raise ArvexError("MCP env must be an object of string values.")
        elif transport == "http":
            if "execution" in config and config["execution"] != "server":
                raise ArvexError("HTTP MCP execution must be server when specified.")
            if not isinstance(config.get("url"), str) or urlparse(config["url"]).scheme not in ("http", "https") or not urlparse(config["url"]).netloc:
                raise ArvexError(f"MCP service {name} needs an HTTP or HTTPS URL.")
        else:
            raise ArvexError("MCP transport must be stdio or http.")
    return servers


class MCPConnection:
    def __init__(self, name, config, project):
        self.name, self.config, self.project = name, config, project
        self.stack = ExitStack()
        self.client = None
        self.tools = {}

    async def _connect(self, *, task_status):
        # Importing the MCP client takes over a second, so commands without MCP services skip it.
        from mcp.client import Client
        from mcp.client.stdio import StdioServerParameters

        config = self.config
        server = config["url"] if config.get("transport") == "http" else StdioServerParameters(
            command=config["command"], args=config.get("args", []),
            cwd=str(self.project / config.get("cwd", ".")), env=config.get("env") or None)
        async with Client(server, mode="legacy", read_timeout_seconds=120) as client:
            stop = Event()
            task_status.started((client, stop))
            await stop.wait()

    def start(self):
        if self.client is not None:
            return
        try:
            with ExitStack() as stack:
                portal = stack.enter_context(start_blocking_portal())
                task, (client, stop) = portal.start_task(self._connect)
                stack.callback(task.result)
                stack.callback(portal.call, stop.set)
                self.stack = stack.pop_all()
            self.portal, self.client = portal, client
            cursor = None
            while True:
                listing = portal.call(lambda: client.list_tools(cursor=cursor))
                for tool in listing.tools:
                    self.tools[tool.name] = tool.model_dump(by_alias=True, exclude_none=True)
                cursor = listing.next_cursor
                if not cursor:
                    break
        except Exception as error:
            self.close()
            raise ArvexError(f"Could not initialize MCP service {self.name}.") from error

    def call(self, tool, arguments):
        if tool not in self.tools:
            raise ArvexError(f"Unknown tool {tool!r} on MCP service {self.name}.")
        validate_json(arguments, self.tools[tool].get("inputSchema"),
                      error="MCP arguments do not match the tool's input schema.")
        try:
            reply = self.portal.call(self.client.call_tool, tool, arguments)
            if reply.is_error:
                raise ArvexError("; ".join(block.text for block in reply.content if block.type == "text"))
            result = reply.model_dump(by_alias=True, exclude_none=True)
            if "outputSchema" in self.tools[tool]:
                if "structuredContent" not in result:
                    raise ArvexError("MCP tool returned no structured result for its output schema.")
                validate_json(result["structuredContent"], self.tools[tool]["outputSchema"],
                              error="MCP result does not match the tool's output schema.")
            return result
        except ArvexError:
            raise
        except Exception as error:
            raise ArvexError(f"MCP service {self.name} failed to execute {tool}.") from error

    def close(self):
        with suppress(Exception):
            self.stack.close()
        self.client = None
        self.tools = {}


class ToolConnections:
    """Compose local plugin services with optional external MCP client connections."""
    def __init__(self, agent, confirm=None):
        self.agent, self.confirm = agent, confirm
        self.cancelled = False
        self.turn_check = None
        self.plugins = PluginServices(agent, confirm, check=self.check)
        self.clients = {}

    def check(self):
        if self.cancelled:
            raise ArvexError("The agent session was cancelled.")
        self.agent.check_identity()
        self.plugins.check_directory()
        if self.turn_check is not None:
            self.turn_check()

    def start(self, *, internet_only=False):
        data = read_json(self.agent.path / "agent.json")
        servers = validate_mcp_servers(data.get("mcp_servers", {}))
        online = internet_access(data)
        sandboxed = self.plugins.tools.sandbox_policy().enabled
        try:
            for name, config in servers.items():
                internet = ToolRouter.internet_service(config)
                if internet and not online:
                    continue
                if internet_only and not internet:
                    continue
                if sandboxed and not internet:
                    raise ArvexError("Sandbox sessions only allow HTTP internet MCP services with execution: server; host stdio tools are forbidden.")
                client = self.clients.setdefault(name, MCPConnection(name, config, self.plugins.tools.directory))
                client.start()
        except BaseException:
            self.close()
            raise

    def catalog(self):
        online = internet_access(read_json(self.agent.path / "agent.json"))
        return {f"{name}/{tool}": definition for name, client in self.clients.items()
                if online or not ToolRouter.internet_service(client.config)
                for tool, definition in client.tools.items()}

    def call_mcp(self, target, content, *, internet_grant=False):
        client, tool = self._available(target)
        data = workflow_settings(self.agent)
        policy = self.plugins.tools.sandbox_policy()
        if policy.enabled:
            ToolRouter().route("mcp", internet=ToolRouter.internet_service(client.config))
        try:
            arguments = parse_json(content)
        except (ValueError, RecursionError):
            raise ArvexError("MCP arguments must be a JSON object.") from None
        if not isinstance(arguments, dict):
            raise ArvexError("MCP arguments must be a JSON object.")
        validate_json(arguments, client.tools[tool].get("inputSchema"),
                      error="MCP arguments do not match the tool's input schema.")
        mode = effective_approval_mode(data)
        # execution: server is the administrator's explicit grant to remote client
        # tokens for this internet service. It never grants a host/stdio route.
        granted = internet_grant and ToolRouter.internet_service(client.config) and not requires_review(data)
        if not granted and (mode != "always" or self.plugins.tools.sandbox_policy().enabled):
            request = ApprovalRequest("mcp", self.agent.project, content,
                                      f"Call external MCP tool {target} with arguments {content}?")
            if self.confirm is None or self.confirm(request) is not True:
                raise ArvexError("External MCP tool access requires explicit confirmation.")
        self.check()
        current, current_tool = self._available(target)
        if (current is not client or current_tool != tool
                or permission_state(workflow_settings(self.agent)) != permission_state(data)
                or self.plugins.tools.sandbox_policy() != policy):
            raise ArvexError("MCP permissions changed while the operation was pending.")
        return client.call(tool, arguments)

    def describe_mcp(self, target):
        client, tool = self._available(target)
        return client.tools[tool]

    def _available(self, target):
        if self.cancelled:
            raise ArvexError("The agent session was cancelled.")
        data = read_json(self.agent.path / "agent.json")
        current = validate_mcp_servers(data.get("mcp_servers", {}))
        name, _, tool = target.partition("/")
        client = self.clients.get(name)
        if client is None or current.get(name) != client.config or tool not in client.tools:
            raise ArvexError("This MCP tool is unavailable. Reopen the agent session after changing connections.")
        if ToolRouter.internet_service(client.config) and not internet_access(data):
            raise ArvexError("Internet access is disabled for this agent.")
        return client, tool

    def execute(self, operation, path, content):
        self.check()
        return self.plugins.execute(operation, path, content)

    def execute_scoped(self, operation, path, content, scope, **options):
        self.check()
        return self.plugins.execute(operation, path, content, scope=scope, check=options.get("check"))

    def checkpoint(self):
        self.plugins.tools.checkpoint()

    def close(self):
        try:
            for client in reversed(list(self.clients.values())):
                client.close()
            self.clients.clear()
        finally:
            self.plugins.close()
