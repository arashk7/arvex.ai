"""Direct Python tools. This package never imports or starts MCP."""

from pathlib import Path

from ..errors import ArvexError
from .file_manager import FileManager
from .terminal import run_command


class LocalTools:
    def __init__(self, directory, *, file_access="read", terminal_access=False, protected_directory=None):
        self.directory = Path(directory).expanduser().resolve(strict=True)
        config_dir = (self.directory / ".arvexclient" if protected_directory is None
                      else Path(protected_directory).expanduser().resolve())
        self.files = FileManager(self.directory, file_access, config_dir=config_dir)
        self.terminal_access = terminal_access

    def execute(self, operation, path, content=""):
        if operation == "execute":
            if not self.terminal_access:
                raise ArvexError("Terminal access is disabled in this client directory.")
            return run_command(self.directory, content, path or ".")
        return self.files.execute(operation, path, content)
