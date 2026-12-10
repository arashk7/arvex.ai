"""Agent bindings for the shared local filesystem and terminal plugin services."""

from arvex_clt.plugins import FilesystemPlugin, TerminalPlugin

from ..settings import ArvexError, read_json
from .file_manager import validate_file_access


def connected_tools(data):
    access = data.get("file_access", "none")
    validate_file_access(access)
    terminal = data.get("terminal_access", False)
    if not isinstance(terminal, bool):
        raise ArvexError("terminal_access must be a boolean.")
    return (["filesystem"] if access != "none" else []) + (["terminal"] if terminal else [])


class PluginServices:
    def __init__(self, agent, confirm=None):
        self.agent, self.confirm = agent, confirm

    def execute(self, operation, path, content):
        self.agent.check_identity()
        data = read_json(self.agent.path / "agent.json")
        name = "terminal" if operation == "execute" else "filesystem"
        if name not in connected_tools(data):
            raise ArvexError(f"The {name} plugin is disabled for this agent.")
        options = {"confirm": self.confirm, "approval_mode": data.get("approval_mode", "ask")}
        if name == "terminal":
            return TerminalPlugin(self.agent.project, **options).execute(content, path or ".")
        return FilesystemPlugin(self.agent.project, access=data.get("file_access", "none"),
                                 config_dir=self.agent.config_dir, scratch=self.agent.path / ".cache",
                                 **options).execute(operation, path, content)
