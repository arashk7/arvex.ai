import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from filelock import FileLock

from arvex.ai import ArvexError, create_agent, load_agent
from arvex.ai.cli import main
from arvex.ai.configuration import configuration, skill_instructions, update_configuration
from arvex.ai.settings import read_json, write_json


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.shared = self.project / "shared"
        self.shared.mkdir()
        self.agent = create_agent("aras", self.project, config_dir=self.shared)

    def cli(self, *args, interactive=False, answers=None):
        with patch("arvex.ai.cli.Path.cwd", return_value=self.project), \
                patch("sys.stdin.isatty", return_value=interactive), \
                patch("builtins.input", side_effect=answers), \
                patch("sys.stdout", new_callable=io.StringIO) as out, \
                patch("sys.stderr", new_callable=io.StringIO) as err:
            code = main(["config", *args])
        return code, out.getvalue(), err.getvalue()

    def test_discovery_only_uses_current_directory(self):
        code, out, _ = self.cli()
        self.assertEqual(code, 0)
        self.assertIn('"name": "aras"', out)
        create_agent("other", self.project, config_dir=self.shared)
        code, _, err = self.cli()
        self.assertEqual(code, 1)
        self.assertIn("aras, other", err)
        self.assertEqual(self.cli("aras", "--show")[0], 0)
        elsewhere = self.project / "elsewhere"
        elsewhere.mkdir()
        with patch("arvex.ai.cli.Path.cwd", return_value=elsewhere), patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(main(["config", "aras", "--show"]), 1)

    def test_rename_keeps_history_and_unknown_settings(self):
        self.agent.chat("Hello", demo=True)
        history = self.agent.history()
        data = read_json(self.agent.path / "agent.json")
        data["future_setting"] = {"enabled": True}
        write_json(self.agent.path / "agent.json", data)
        updated = update_configuration(self.agent, name="assistant", model="test-model", file_access="read")
        self.assertFalse(self.agent.path.exists())
        self.assertEqual(updated.history(), history)
        self.assertEqual(updated.model, "test-model")
        self.assertEqual(configuration(updated)["tools"], ["filesystem"])
        self.assertEqual(read_json(updated.path / "agent.json")["future_setting"], {"enabled": True})
        self.assertEqual(load_agent("assistant", self.project), updated)

    def test_invalid_changes_leave_configuration_untouched(self):
        before = (self.agent.path / "agent.json").read_bytes()
        create_agent("taken", self.project, config_dir=self.shared)
        for changes in ({"model": " "}, {"name": "../escape"}, {"name": "taken"},
                        {"file_access": "all"}, {"skills": ["missing"]},
                        {"active_channel": "telegram"}):
            with self.subTest(changes=changes), self.assertRaises(ArvexError):
                update_configuration(self.agent, **changes)
            self.assertEqual((self.agent.path / "agent.json").read_bytes(), before)

    def test_skills_are_selected_and_used_in_chat(self):
        root = self.agent.path / "skills"
        (root / "writing.md").write_text("Use short sentences.", encoding="utf-8")
        (root / "review").mkdir()
        (root / "review" / "SKILL.md").write_text("Review carefully.", encoding="utf-8")
        (root / "linked.md").symlink_to(root / "writing.md")
        self.assertEqual(configuration(self.agent)["available_skills"], ["review", "writing.md"])
        self.assertEqual(skill_instructions(self.agent), "")
        code, _, err = self.cli("aras", "--skills", "writing.md", "review")
        self.assertEqual((code, err), (0, ""))
        provider = Mock()
        provider.step.return_value = {"status": "final", "text": "Done."}
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.agent.chat("Hello")
        self.assertIn("Use short sentences.", provider.step.call_args.args[0])
        self.assertIn("Review carefully.", provider.step.call_args.args[0])
        self.assertEqual(self.cli("aras", "--skills")[0], 0)
        self.assertEqual(skill_instructions(self.agent), "")

    def test_provider_uses_local_model_without_changing_shared_settings(self):
        for settings, target in (({"claude_profile": "work", "claude_model": "shared-claude"},
                                  "arvex.ai.claude.ClaudeProvider"),
                                 ({"chatgpt_account": "work"}, "arvex.ai.agent.OpenAIProvider")):
            write_json(self.shared / "config.json", {"model": "default", "credentials": {}, **settings})
            before = (self.shared / "config.json").read_bytes()
            updated = update_configuration(self.agent, model="local-model")
            with patch(target) as provider, patch("arvex.ai.chatgpt.credentials", return_value=("token", "shared-model")):
                updated._provider(False)
            self.assertEqual(provider.call_args.args[0], "local-model")
            self.assertEqual(configuration(updated)["effective_model"], "local-model")
            self.assertEqual((self.shared / "config.json").read_bytes(), before)

    def test_worker_lock_prevents_edits(self):
        with FileLock(self.agent.path / "telegram.lock", timeout=0), self.assertRaisesRegex(ArvexError, "Stop"):
            update_configuration(self.agent, model="other")

    def test_cli_selects_tools_and_menu_lists_mcp_commands(self):
        code, out, err = self.cli("aras", "--tools", "filesystem", "terminal")
        self.assertEqual((code, err), (0, ""))
        self.assertIn('"run_command"', out)
        self.assertIn('"read_file"', out)
        code, out, err = self.cli("aras", interactive=True, answers=["tools", "filesystem", ""])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("terminal (MCP stdio): run_command", out)
        self.assertEqual(configuration(load_agent("aras", self.project))["tools"], ["filesystem"])

    def test_interactive_menu_saves_and_recovers_from_validation_errors(self):
        code, out, err = self.cli("aras", interactive=True,
                                  answers=["file_access", "invalid", "model", "new-model", "name", "assistant", ""])
        self.assertEqual(code, 0)
        self.assertIn("Error:", err)
        self.assertIn("Saved.", out)
        self.assertEqual(load_agent("assistant", self.project).model, "new-model")


if __name__ == "__main__":
    unittest.main()
