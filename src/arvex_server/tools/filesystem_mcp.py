"""Stdio tools adapted from kujirahand's MIT-licensed filesystem-mcp 1.0.2."""

import argparse
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ClientCapabilities, ElicitationCapability, FormElicitationCapability, ToolAnnotations
from pydantic import BaseModel

from ..settings import ArvexError, config_directory, read_json
from .file_manager import FILE_ACCESS, FILE_TOOLS, WRITE_OPERATIONS, FileManager, FileApprovalRequired, validate_file_access


_DESCRIPTIONS = {
    "list": "List visible files and directories.",
    "read": "Read a small UTF-8 text file.",
    "create": "Create a new UTF-8 text file without overwriting an existing file.",
    "edit": "Replace the contents of an existing UTF-8 file.",
    "delete": "Delete one regular file; directories are never recursively removed.",
    "mkdir": "Create a directory in an existing parent directory.",
}
_FORM_ELICITATION = ClientCapabilities(elicitation=ElicitationCapability(form=FormElicitationCapability()))


class FileApproval(BaseModel):
    approved: bool


def serve(agent=None, *, project=None, access="read", config_dir=None, approval_mode="ask"):
    root = agent.project if agent is not None else Path(project).expanduser().resolve(strict=True)
    validate_file_access(access)
    server = MCPServer(name="arvex-filesystem", version="1", log_level="WARNING")

    async def execute(operation, path, content, ctx):
        def manager(confirm=None):
            return FileManager(root, agent._file_access() if agent is not None else access,
                               config_dir=agent.config_dir if agent is not None else config_directory(config_dir),
                               confirm=confirm, scratch=agent.path / ".cache" if agent is not None else None,
                               approval_mode=read_json(agent.path / "agent.json").get("approval_mode", "ask")
                               if agent is not None else approval_mode)

        try:
            try:
                return {"result": manager().execute(operation, path, content)}
            except FileApprovalRequired as request:
                if not ctx.session.check_client_capability(_FORM_ELICITATION):
                    raise
                answer = await ctx.elicit(
                    f"{request} Allow {operation} at {str(request.path)!r}?",
                    FileApproval,
                )
                if answer.action != "accept" or answer.data is None or not answer.data.approved:
                    raise
                return {"result": manager(
                    lambda action, target: action == operation and target == request.path,
                ).execute(operation, path, content)}
        except ArvexError as error:
            raise ToolError(str(error)) from None

    def register(operation, name):
        async def run(path: str, ctx: Context, content: str = "") -> dict[str, Any]:
            return await execute(operation, path, content, ctx)

        read_only = operation not in WRITE_OPERATIONS
        server.add_tool(run, name=name, description=_DESCRIPTIONS[operation], annotations=ToolAnnotations(
            read_only_hint=read_only, destructive_hint=operation in ("edit", "delete"), idempotent_hint=read_only,
            open_world_hint=False,
        ))

    for operation, name in FILE_TOOLS.items():
        register(operation, name)
    server.run(transport="stdio")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Standalone filesystem MCP server.")
    parser.add_argument("--project", default=".")
    parser.add_argument("--file-access", choices=FILE_ACCESS, default="read")
    parser.add_argument("--config-dir", help="Shared Arvex directory to exclude from access")
    parser.add_argument("--approval-mode", choices=("ask", "always"), default="ask")
    args = parser.parse_args(argv)
    serve(project=args.project, access=args.file_access, config_dir=args.config_dir, approval_mode=args.approval_mode)


if __name__ == "__main__":
    main()
