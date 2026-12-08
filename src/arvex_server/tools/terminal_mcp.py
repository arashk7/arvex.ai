"""A standalone stdio MCP server for bounded shell command execution."""

import argparse
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from ..settings import ArvexError, read_json
from .terminal import OUTPUT_LIMIT, TerminalApprovalRequired, run_command
from .filesystem_mcp import FileApproval, _FORM_ELICITATION


def serve(agent=None, *, project=None, approval_mode="ask"):
    root = agent.project if agent is not None else Path(project).expanduser().resolve(strict=True)
    server = MCPServer(name="arvex-terminal", version="1", log_level="WARNING")

    @server.tool(name="run_command", description="Run a shell command in the project; returns output and exit code.",
                 annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                             idempotent_hint=False, open_world_hint=True))
    async def execute(command: str, ctx: Context, cwd: str = ".", timeout: float = 30) -> dict[str, Any]:
        from anyio import to_thread

        try:
            if agent is not None:
                agent.check_identity()
                if read_json(agent.path / "agent.json").get("terminal_access") is not True:
                    raise ArvexError("Terminal access is disabled for this agent.")
            mode = read_json(agent.path / "agent.json").get("approval_mode", "ask") if agent else approval_mode
            try:
                result = await to_thread.run_sync(lambda: run_command(root, command, cwd, timeout, approval_mode=mode))
            except TerminalApprovalRequired as request:
                if not ctx.session.check_client_capability(_FORM_ELICITATION):
                    raise
                answer = await ctx.elicit(request.request.message, FileApproval)
                if answer.action != "accept" or answer.data is None or not answer.data.approved:
                    raise
                if agent is not None:
                    agent.check_identity()
                    if read_json(agent.path / "agent.json").get("terminal_access") is not True:
                        raise ArvexError("Terminal access is disabled for this agent.")
                result = await to_thread.run_sync(lambda: run_command(root, command, cwd, timeout,
                                                                     approval_mode=mode, confirm=lambda _: True))
            return {"result": result}
        except (ArvexError, OSError) as error:
            raise ToolError(str(error)) from None

    server.run(transport="stdio")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Standalone terminal MCP server (host user permissions).")
    parser.add_argument("--project", default=".", help="Project working directory")
    parser.add_argument("--approval-mode", choices=("ask", "always"), default="ask")
    args = parser.parse_args(argv)
    serve(project=args.project, approval_mode=args.approval_mode)


if __name__ == "__main__":
    main()
