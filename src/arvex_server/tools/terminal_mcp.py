"""A standalone stdio MCP server for bounded shell command execution."""

import argparse
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from ..settings import ArvexError, read_json
from .terminal import OUTPUT_LIMIT, run_command


def serve(agent=None, *, project=None):
    root = agent.project if agent is not None else Path(project).expanduser().resolve(strict=True)
    server = MCPServer(name="arvex-terminal", version="1", log_level="WARNING")

    @server.tool(name="run_command", description="Run a shell command in the project; returns output and exit code.",
                 annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True,
                                             idempotent_hint=False, open_world_hint=True))
    async def execute(command: str, cwd: str = ".", timeout: float = 30) -> dict[str, Any]:
        from anyio import to_thread

        try:
            if agent is not None:
                agent.check_identity()
                if read_json(agent.path / "agent.json").get("terminal_access") is not True:
                    raise ArvexError("Terminal access is disabled for this agent.")
            return {"result": await to_thread.run_sync(lambda: run_command(root, command, cwd, timeout))}
        except (ArvexError, OSError) as error:
            raise ToolError(str(error)) from None

    server.run(transport="stdio")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Standalone terminal MCP server (host user permissions).")
    parser.add_argument("--project", default=".", help="Project working directory")
    args = parser.parse_args(argv)
    serve(project=args.project)


if __name__ == "__main__":
    main()
