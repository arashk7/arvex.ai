"""Agent bindings for the shared local filesystem and terminal plugin services."""

from arvex_clt.tools import LocalTools

from ..agent_graph import effective_approval_mode, workflow_settings
from ..settings import ArvexError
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


def permission_state(data):
    return {key: data.get(key) for key in ("file_access", "terminal_access", "approval_mode", "internet_access",
                                          "subagent_access", "subagents_enabled", "config_dir", "agent_graph")}


class PluginServices:
    def __init__(self, agent, confirm=None, *, check=None):
        self.agent, self.confirm = agent, confirm
        self.check = check
        self.tools = LocalTools(agent.project, protected_directory=agent.config_dir, confirm=confirm,
                                scratch=None if agent.instance else agent.path / ".cache", sandbox_client=False,
                                sandbox_policy_directory=agent.sandbox_policy_directory)

    def execute(self, operation, path, content, *, scope=None, check=None):
        with self.tools.lock:
            return self._execute(operation, path, content, scope=scope, check=check)

    def _execute(self, operation, path, content, *, scope=None, check=None):
        self.agent.check_identity()
        data = workflow_settings(self.agent)
        name = "terminal" if operation == "execute" else "filesystem"
        if name not in connected_tools(data):
            raise ArvexError(f"The {name} plugin is disabled for this agent.")
        self.tools.files.access = data.get("file_access", "none")
        self.tools.terminal_access = "terminal" in connected_tools(data)
        self.tools.approval_mode = effective_approval_mode(data)
        policy = self.tools.sandbox_policy()
        def revalidate():
            self.agent.check_identity()
            if self.check is not None:
                self.check()
            if check is not None:
                check()
            if (permission_state(workflow_settings(self.agent)) != permission_state(data)
                    or self.tools.sandbox_policy() != policy):
                raise ArvexError("Tool permissions changed while the operation was pending. Request it again under the current permissions.")
        return self.tools.execute(operation, path, content, scope=scope, internet_access=internet_access(data), check=revalidate)

    def close(self):
        self.tools.close()
