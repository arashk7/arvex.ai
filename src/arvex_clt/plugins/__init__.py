"""Local plugin services shared by Arvex and arvex-clt; no MCP dependency."""

from .filesystem import FilesystemPlugin
from .terminal import TerminalPlugin

__all__ = ["FilesystemPlugin", "TerminalPlugin"]
