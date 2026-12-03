"""Stdio tools adapted from kujirahand's MIT-licensed filesystem-mcp 1.0.2."""

from typing import Any

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ClientCapabilities, ElicitationCapability, FormElicitationCapability, ToolAnnotations
from pydantic import BaseModel

from ..settings import ArvexError
from .file_manager import FILE_TOOLS, FileManager, OutsideFileAccess


_DESCRIPTIONS = {
    "list": "List visible files and directories.",
    "read": "Read a small UTF-8 text file.",
    "create": "Create a new UTF-8 text file without overwriting an existing file.",
}
_FORM_ELICITATION = ClientCapabilities(elicitation=ElicitationCapability(form=FormElicitationCapability()))


class FileApproval(BaseModel):
    approved: bool


def serve(agent):
    server = MCPServer(name="arvex-filesystem", version="1", log_level="WARNING")

    async def execute(operation, path, content, ctx):
        def manager(confirm=None):
            return FileManager(agent.path.parent, agent._file_access(), config_dir=agent.config_dir,
                               confirm=confirm)

        try:
            try:
                return {"result": manager().execute(operation, path, content)}
            except OutsideFileAccess as request:
                if not ctx.session.check_client_capability(_FORM_ELICITATION):
                    raise
                answer = await ctx.elicit(
                    f"Allow {operation} outside the project at {str(request.path)!r}?",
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

        read_only = operation != "create"
        server.add_tool(run, name=name, description=_DESCRIPTIONS[operation], annotations=ToolAnnotations(
            read_only_hint=read_only, destructive_hint=False, idempotent_hint=read_only,
            open_world_hint=False,
        ))

    for operation, name in FILE_TOOLS.items():
        register(operation, name)
    server.run(transport="stdio")
