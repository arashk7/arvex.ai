import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from aras.cli import default_data_home, parser


class CLICase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.data = str(Path(self.directory.name) / "data")

    def run_cli(self, *args, stdin=None):
        return subprocess.run([sys.executable, "-m", "aras", "--home", self.data, *args], input=stdin,
                              capture_output=True, text=True, timeout=15)

    def test_menu_and_offline_chat(self):
        menu = self.run_cli(stdin="0\n")
        self.assertEqual(0, menu.returncode, menu.stderr)
        self.assertIn("Manage agents", menu.stdout)
        demo = self.run_cli("ask", "aras", "hello", "--demo")
        self.assertEqual(0, demo.returncode, demo.stderr)
        self.assertIn("OFFLINE DEMO", json.loads(demo.stdout)["answer"])

    def test_permission_denial_and_missing_auth_are_actionable(self):
        denied = self.run_cli("permission", "revoke", "aras", "ai.invoke")
        self.assertEqual(0, denied.returncode)
        chat = self.run_cli("ask", "aras", "hello", "--demo")
        self.assertEqual(1, chat.returncode)
        self.assertIn("not allowed", chat.stderr)
        unsigned = self.run_cli("ai", "models")
        self.assertEqual(1, unsigned.returncode)
        self.assertIn("not signed in", unsigned.stderr)

    def test_commands_persist_and_default_agent_cannot_see_other_agent(self):
        self.assertEqual(0, self.run_cli("agent", "create", "researcher").returncode)
        memory = self.run_cli("memory", "remember", "researcher", "isolation-sentinel")
        self.assertEqual(0, memory.returncode, memory.stderr)
        default = self.run_cli("memory", "list", "aras")
        self.assertEqual([], json.loads(default.stdout))
        own = self.run_cli("memory", "list", "researcher")
        self.assertEqual("isolation-sentinel", json.loads(own.stdout)[0]["text"])

    def test_knowledge_import_and_remove(self):
        source = Path(self.directory.name) / "guide.md"
        source.write_text("# Travel\n\nRail travel uses the northern station.")
        imported = self.run_cli("knowledge", "import", "aras", str(source))
        self.assertEqual(0, imported.returncode, imported.stderr)
        search = self.run_cli("knowledge", "search", "aras", "northern station")
        hits = json.loads(search.stdout)
        self.assertEqual(1, len(hits))
        self.assertEqual(0, self.run_cli("knowledge", "remove", "aras", hits[0]["id"]).returncode)
        self.assertEqual([], json.loads(self.run_cli("knowledge", "search", "aras", "northern").stdout))

    def test_data_directory_overrides(self):
        with patch.dict(os.environ, {"ARAS_HOME": self.data, "XDG_DATA_HOME": "/tmp/unused"}, clear=True):
            self.assertEqual(self.data, default_data_home())
            self.assertEqual("/tmp/explicit-aras", parser().parse_args(["--home", "/tmp/explicit-aras", "status"]).home)
        with patch.dict(os.environ, {"XDG_DATA_HOME": self.directory.name}, clear=True):
            self.assertEqual(str(Path(self.directory.name) / "aras"), default_data_home())
        with patch.dict(os.environ, {"XDG_DATA_HOME": "relative-path"}, clear=True):
            self.assertTrue(Path(default_data_home()).is_absolute())
