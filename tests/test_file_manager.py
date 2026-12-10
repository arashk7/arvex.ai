import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from arvex_server import ArvexError, create_agent
from arvex_server.provider import FILE_STEP_SCHEMA
from arvex_server.tools.file_manager import FileManager


class FileManagerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.project = root / "project"
        self.project.mkdir()
        self.outside = root / "outside.txt"
        self.outside.write_text("outside fixture", encoding="utf-8")
        self.config = self.project / "config"
        self.config.mkdir()
        (self.config / "config.json").write_text("private", encoding="utf-8")
        self.notes = self.project / "notes.txt"
        self.notes.write_text("local fixture", encoding="utf-8")

    def manager(self, access, confirm=None):
        return FileManager(self.project, access, config_dir=self.config, confirm=confirm)

    def test_outside_access_requires_confirmation_for_each_operation(self):
        with self.assertRaisesRegex(ArvexError, "explicit confirmation"):
            self.manager("read").execute("read", "../outside.txt")
        confirm = Mock(side_effect=[False, True, False])
        manager = self.manager("read", confirm)
        for allowed in (False, True, False):
            if allowed:
                self.assertEqual(manager.execute("read", "../outside.txt"), "outside fixture")
            else:
                with self.assertRaisesRegex(ArvexError, "explicit confirmation"):
                    manager.execute("read", "../outside.txt")
        self.assertEqual(confirm.call_count, 3)
        confirm.assert_called_with("read", self.outside)

    def test_links_and_private_state_do_not_expose_files(self):
        (self.project / "symlink.txt").symlink_to(self.outside)
        os.link(self.outside, self.project / "hardlink.txt")
        (self.project / "linked-directory").symlink_to(self.project.parent, target_is_directory=True)
        manager = self.manager("read")
        for path in ("symlink.txt", "hardlink.txt", "linked-directory/outside.txt", "config/config.json", ".env"):
            with self.subTest(path=path), self.assertRaises(ArvexError):
                manager.execute("read", path)
        self.assertEqual(manager.execute("list", ".")["entries"], ["hardlink.txt", "notes.txt"])

    def test_write_only_creates_new_files(self):
        with self.assertRaisesRegex(ArvexError, "lacks permission"):
            self.manager("read").execute("create", "output.txt", "test")
        manager = self.manager("write", Mock(return_value=True))
        with self.assertRaisesRegex(ArvexError, "already exists"):
            manager.execute("create", "notes.txt", "replace")
        with self.assertRaisesRegex(ArvexError, "explicit confirmation"):
            self.manager("write").execute("create", "../output.txt", "test")
        self.assertEqual(self.notes.read_text(encoding="utf-8"), "local fixture")
        manager.execute("create", "output.txt", "test")
        self.assertEqual(manager.execute("read", "output.txt"), "test")

    def test_agent_chat_routes_tool_output_and_reloads_permissions(self):
        agent = create_agent("aras", self.project, file_access="none")
        provider = Mock()
        provider.step.side_effect = [
            {"status": "final", "text": "No file access."},
            {"status": "read", "text": "", "path": "notes.txt", "content": ""},
            {"status": "final", "text": "I read the notes.", "path": "", "content": ""},
        ]
        with patch.object(type(agent), "_provider", return_value=provider):
            self.assertEqual(agent.chat("Read notes.txt."), "No file access.")
            statuses = provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"]
            self.assertNotIn("read", statuses)
            self.assertIn("spawn_subagent", statuses)
            agent.configure_file_access("read")
            self.assertEqual(agent.chat("Read notes.txt."), "I read the notes.")
        self.assertIn("read", provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"])
        self.assertIn("local fixture", provider.step.call_args.args[1][-1]["content"])
        self.assertNotIn("local fixture", str(agent.history()))

    def test_all_writes_require_approval_and_denial_preserves_files(self):
        confirm = Mock(return_value=False)
        manager = self.manager("write", confirm)
        for operation, path in (("create", "new.txt"), ("edit", "notes.txt"),
                                ("delete", "notes.txt"), ("mkdir", "child")):
            with self.subTest(operation=operation), self.assertRaisesRegex(ArvexError, "explicit confirmation"):
                manager.execute(operation, path, "replacement")
        self.assertEqual(self.notes.read_text(), "local fixture")
        self.assertFalse((self.project / "new.txt").exists())
        self.assertFalse((self.project / "child").exists())
        self.assertEqual(confirm.call_count, 4)
        self.assertEqual(manager.execute("read", "notes.txt"), "local fixture")
        manager.execute("list", ".")
        self.assertEqual(confirm.call_count, 4)

    def test_approved_edit_delete_and_directory_creation(self):
        manager = self.manager("write", Mock(return_value=True))
        manager.execute("edit", "notes.txt", "updated")
        self.assertEqual(self.notes.read_text(), "updated")
        manager.execute("mkdir", "child")
        manager.execute("create", "child/.gitignore", "cache/")
        self.assertEqual(manager.execute("read", "child/.gitignore"), "cache/")
        manager.execute("delete", "child/.gitignore")
        self.assertFalse((self.project / "child" / ".gitignore").exists())
        with self.assertRaisesRegex(ArvexError, "regular file"):
            manager.execute("delete", "child")
        (self.project / "link").symlink_to(self.outside)
        for operation in ("edit", "delete"):
            with self.assertRaisesRegex(ArvexError, "regular file"):
                manager.execute(operation, "link", "bad")
        self.assertEqual(self.outside.read_text(), "outside fixture")

    def test_always_allow_is_explicit_and_never_grants_disabled_tools(self):
        manager = FileManager(self.project, "write", config_dir=self.config, approval_mode="always")
        manager.execute("edit", "../outside.txt", "allowed")
        self.assertEqual(self.outside.read_text(), "allowed")
        for access in ("none", "read"):
            manager = FileManager(self.project, access, config_dir=self.config, approval_mode="always")
            with self.assertRaisesRegex(ArvexError, "lacks permission"):
                manager.execute("edit", "notes.txt", "bad")
        with self.assertRaisesRegex(ArvexError, "Approval mode"):
            FileManager(self.project, "write", config_dir=self.config, approval_mode="invalid")
