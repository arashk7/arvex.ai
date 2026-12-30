"""Permission-checked filesystem plugin service."""

from ..tools.file_manager import FileManager
from ..tools.permissions import ApprovalRequest


class FilesystemPlugin:
    def __init__(self, directory, *, access, config_dir, confirm=None, scratch=None, approval_mode="ask"):
        self.manager = FileManager(directory, access, config_dir=config_dir, scratch=scratch,
                                   approval_mode=approval_mode)
        self.confirm = confirm

    def execute(self, operation, path, content="", *, check=None):
        manager = self.manager
        files = FileManager(manager.project, manager.access, config_dir=manager.config_dir,
                            scratch=manager.scratch, approval_mode=manager.approval_mode, check=check,
                            confirm=lambda action, target: self.confirm is not None
                            and self.confirm(ApprovalRequest(action, target, content)) is True)
        return files.execute(operation, path, content)
