"""Placement is based on registered tool types, never model-provided locations."""

from ..errors import ArvexError
from ..tools.file_manager import FILE_OPERATIONS, SHOW_IMAGE


class ToolRouter:
    local_operations = frozenset((*FILE_OPERATIONS, "execute", SHOW_IMAGE))

    def route(self, operation, *, remote=False, internet=False):
        if operation in self.local_operations:
            return "client" if remote else "local"
        if operation == "mcp" and internet:
            return "server"
        raise ArvexError("No trusted execution route is registered for this tool.")

    @staticmethod
    def internet_service(config):
        return config.get("transport") == "http" and config.get("execution") == "server"
