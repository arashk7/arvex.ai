"""Agent bindings for the shared local filesystem and terminal plugin services."""

from arvex_clt.tools import LocalTools

from ..settings import ArvexError, read_json
from .file_manager import validate_file_access


def connected_tools(data):
    access = data.get("file_access", "none")
    validate_file_access(access)
    terminal = data.get("terminal_access", False)
    if not isinstance(terminal, bool):
        raise ArvexError("terminal_access must be a boolean.")
    return (["filesystem"] if access != "none" else []) + (["terminal"] if terminal else [])


def internet_access(data):
    enabled = data.get("internet_access", False)
    if type(enabled) is not bool:
        raise ArvexError("internet_access must be a boolean.")
    return enabled


class PluginServices:
    def __init__(self, agent, confirm=None):
        self.agent, self.confirm = agent, confirm
        self.tools = LocalTools(agent.project, protected_directory=agent.config_dir, confirm=confirm,
                                scratch=agent.path / ".cache", sandbox_client=False)

    def execute(self, operation, path, content, *, scope=None):
        with self.tools.lock:
            return self._execute(operation, path, content, scope=scope)

    def _execute(self, operation, path, content, *, scope=None):
        self.agent.check_identity()
        data = read_json(self.agent.path / "agent.json")
        name = "terminal" if operation == "execute" else "filesystem"
        if name not in connected_tools(data):
            raise ArvexError(f"The {name} plugin is disabled for this agent.")
        self.tools.files.access = data.get("file_access", "none")
        self.tools.terminal_access = "terminal" in connected_tools(data)
        self.tools.approval_mode = data.get("approval_mode", "ask")
        return self.tools.execute(operation, path, content, scope=scope, internet_access=internet_access(data))

    def close(self):
        self.tools.close()
