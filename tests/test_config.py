import io
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from filelock import FileLock

from arvex_server import ArvexError, create_agent, load_agent, setup
from arvex_server.cli import main
from arvex_server.configuration import configuration, skill_instructions, update_configuration
from arvex_server.settings import read_json, write_json


class ConfigurationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.shared = self.project / "shared"
        self.shared.mkdir()
        self.agent = create_agent("aras", self.project, config_dir=self.shared, file_access="none")

    def cli(self, *args, interactive=False, answers=None):
        with patch("arvex_server.cli.Path.cwd", return_value=self.project), \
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
        with patch("arvex_server.cli.Path.cwd", return_value=elsewhere), patch("sys.stderr", new_callable=io.StringIO):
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

    def test_terminal_picker_uses_project_agents_and_shared_history(self):
        create_agent("writer", self.project)
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("cli_fixture.py"))],
            cwd=self.project, input="2\nHello\n/history\n/exit\n",
            text=True, capture_output=True, check=True, timeout=10,
        )
        self.assertIn("Chat with writer", result.stdout)
        self.assertIn("You: Hello", result.stdout)
        self.assertFalse((self.project / ".arvex-server").exists())
        writer = load_agent("writer", self.project)
        self.assertEqual(writer.path, self.project / "agents" / "writer")
        for item in ("instruction.md", "skill.md", ".cache"):
            self.assertTrue((writer.path / item).exists())
        self.assertEqual(writer.history()[-1]["content"], "Offline demo: Hello")
        self.assertEqual(self.agent.history(), [])

    def test_legacy_agent_can_be_renamed_and_keeps_history(self):
        self.agent.chat("Legacy message", demo=True)
        old_history = self.agent.history()
        (self.agent.path / "instruction.md").unlink()
        (self.agent.path / "skill.md").unlink()
        (self.agent.path / ".cache").rmdir()
        data = read_json(self.agent.path / "agent.json")
        write_json(self.agent.path / "agent.json", {**data, "name": "aras", "instructions": "Legacy guidance."})
        self.agent.path.rename(self.project / ".aras")
        legacy = load_agent("aras", self.project)
        moved = update_configuration(legacy, name="moved")
        self.assertEqual(moved.history(), old_history)
        self.assertEqual((moved.path / "instruction.md").read_text(), "Legacy guidance.\n")
        self.assertTrue((moved.path / ".cache").is_dir())
        self.assertTrue((moved.path / "skill.md").is_file())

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
        (root / "writing.md").write_text("---\nname: Writing\ndescription: Help with writing.\n---\nUse short sentences.", encoding="utf-8")
        (root / "review").mkdir()
        (root / "review" / "SKILL.md").write_text("---\nname: Review\ndescription: Help with reviews.\n---\nReview carefully.", encoding="utf-8")
        (root / "linked.md").symlink_to(root / "writing.md")
        self.assertEqual(configuration(self.agent)["available_skills"], ["review", "skill.md", "writing.md"])
        self.assertEqual(skill_instructions(self.agent), "")
        code, _, err = self.cli("aras", "--skills", "writing.md", "review")
        self.assertEqual((code, err), (0, ""))
        provider = Mock()
        provider.step.side_effect = [
            {"status": "load_skill", "path": "writing.md", "content": "", "text": ""},
            {"status": "final", "text": "Done.", "path": "", "content": ""},
        ]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.agent.chat("Hello")
        self.assertIn("Help with writing.", provider.step.call_args_list[0].args[0])
        self.assertIn("Help with reviews.", provider.step.call_args_list[0].args[0])
        self.assertNotIn("Use short sentences.", provider.step.call_args_list[0].args[0])
        self.assertNotIn("Review carefully.", provider.step.call_args_list[0].args[0])
        self.assertIn("Use short sentences.", provider.step.call_args.args[1][-1]["content"])
        self.assertNotIn("Review carefully.", provider.step.call_args.args[1][-1]["content"])
        self.assertEqual(self.cli("aras", "--skills")[0], 0)
        self.assertEqual(skill_instructions(self.agent), "")

    def test_provider_uses_local_model_without_changing_shared_settings(self):
        for settings, target in (({"claude_profile": "work", "claude_model": "shared-claude"},
                                  "arvex_server.claude.ClaudeProvider"),
                                 ({"chatgpt_account": "work"}, "arvex_server.agent.OpenAIProvider")):
            write_json(self.shared / "config.json", {"model": "default", "credentials": {}, **settings})
            before = (self.shared / "config.json").read_bytes()
            updated = update_configuration(self.agent, model="local-model")
            with patch(target) as provider, patch("arvex_server.chatgpt.credentials", return_value=("token", "shared-model")):
                updated._provider(False)
            self.assertEqual(provider.call_args.args[0], "local-model")
            self.assertEqual(configuration(updated)["effective_model"], "local-model")
            self.assertEqual((self.shared / "config.json").read_bytes(), before)

    def test_missing_settings_directory_uses_the_project_connection(self):
        project_settings = self.project / ".arvex"
        with patch("arvex_server.chatgpt.connect"):
            setup(project_settings, openai=True, account="project")
        # An available custom directory remains selected.
        self.assertEqual(load_agent("aras", self.project).config_dir, self.shared)
        self.shared.rmdir()
        recovered = load_agent("aras", self.project)
        self.assertEqual(recovered.config_dir, project_settings)
        self.assertEqual(configuration(recovered)["provider"], "chatgpt")
        with patch("arvex_server.chatgpt.credentials", return_value=("fixture", "project-model")) as credentials:
            self.assertEqual(recovered._provider(False).model, "project-model")
        credentials.assert_called_once_with(project_settings, "project")
        self.assertEqual(read_json(recovered.path / "agent.json")["config_dir"], str(self.shared))

        updated = update_configuration(recovered, config_dir=project_settings)
        self.assertEqual(updated.config_dir, project_settings)
        self.assertNotIn("config_dir", read_json(updated.path / "agent.json"))

    def test_worker_lock_prevents_edits(self):
        with FileLock(self.agent.path / "telegram.lock", timeout=0), self.assertRaisesRegex(ArvexError, "Stop"):
            update_configuration(self.agent, model="other")

    def test_setup_openai_uses_chatgpt_sign_in_with_optional_account(self):
        for args, account in (([], "default"), (["work"], "work")):
            with self.subTest(account=account), patch("arvex_server.chatgpt.connect") as connect, \
                    patch("sys.stdout", new_callable=io.StringIO):
                self.assertEqual(main(["setup", "--config-dir", str(self.shared), "--openai", *args]), 0)
                connect.assert_called_once_with(self.shared, account, None)
                self.assertEqual(read_json(self.shared / "config.json")["chatgpt_account"], account)
        with patch("arvex_server.chatgpt.connect") as connect:
            setup(self.shared, openai=True, account="python")
            connect.assert_called_once_with(self.shared, "python", None)
        setup(self.shared, openai=False)
        self.assertNotIn("chatgpt_account", read_json(self.shared / "config.json"))

    def test_cli_selects_local_plugins_separately_from_mcp_services(self):
        code, out, err = self.cli("aras", "--tools", "filesystem", "terminal")
        self.assertEqual((code, err), (0, ""))
        self.assertIn('"terminal"', out)
        self.assertIn('"filesystem"', out)
        self.assertIn('"mcp_servers": {}', out)
        code, out, err = self.cli("aras", interactive=True, answers=["tools", "filesystem", ""])
        self.assertEqual((code, err), (0, ""))
        self.assertIn("Tools: filesystem, terminal", out)
        self.assertIn("External MCP services: none", out)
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
