import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from arvex_server import ArvexError, create_agent
from arvex_server.configuration import configuration, update_configuration
from arvex_server.project_config import available_models, project_configuration, update_project_configuration
from arvex_server.settings import read_json, setup
from arvex_server.skills import load_skill, save_skill, skill_instructions
from arvex_server.tools.mcp_client import ToolConnections
from arvex_server.models import connection_key


class ProjectConfigurationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.agent = create_agent("helper", self.project, file_access="none")

    def save_model_tiers(self, tiers=None, **changes):
        tiers = tiers or {"fast": "light-model", "balanced": "average-model", "advanced": "complex-model"}
        with patch("arvex_server.project_config.available_models", return_value={"provider": "openai", "models": [*tiers.values()]}):
            return update_project_configuration(self.project, model_tiers=tiers, **changes)

    def test_theme_persists_without_contacting_the_model_provider(self):
        self.assertEqual(project_configuration(self.project)["theme"], "light")
        with patch("arvex_server.claude._access_token", side_effect=AssertionError("Theme changes must not authenticate")), \
             patch("arvex_server.project_config.available_models", side_effect=AssertionError("Theme changes must not list models")):
            self.assertEqual(update_project_configuration(self.project, theme="dark")["theme"], "dark")
            self.assertEqual(project_configuration(self.project)["theme"], "dark")
            from arvex_server.settings import write_json
            data = read_json(self.project / ".arvex" / "config.json")
            data["claude_profile"] = "unavailable-profile"
            write_json(self.project / ".arvex" / "config.json", data)
            self.assertEqual(update_project_configuration(self.project, theme="light")["theme"], "light")
        before = (self.project / ".arvex" / "config.json").read_bytes()
        with self.assertRaises(ArvexError):
            update_project_configuration(self.project, theme="invalid")
        self.assertEqual((self.project / ".arvex" / "config.json").read_bytes(), before)

    def test_agents_default_to_balanced_and_follow_general_tier_changes(self):
        setup(self.project / ".arvex", api_key="fixture-token")
        result = self.save_model_tiers()
        self.assertEqual(result["default_model_tier"], "balanced")
        self.assertEqual(configuration(self.agent)["model_tier"], "balanced")
        self.assertEqual(configuration(self.agent)["effective_model"], "average-model")
        self.assertEqual(self.agent._provider(False).model, "average-model")
        updated = update_configuration(self.agent, model_tier="advanced")
        self.assertEqual(updated._provider(False).model, "complex-model")
        self.save_model_tiers({"fast": "light-model", "balanced": "average-model", "advanced": "new-complex-model"})
        self.assertEqual(updated._provider(False).model, "new-complex-model")
        self.assertEqual(configuration(updated)["effective_model"], "new-complex-model")
        fast = create_agent("fast-helper", self.project, model_tier="fast")
        self.assertEqual(fast._provider(False).model, "light-model")
        self.assertNotIn("fixture-token", json.dumps(result))

    def test_tiers_follow_selected_chatgpt_account_and_claude_profile(self):
        from arvex_server.settings import write_json

        root = self.project / ".arvex"
        setup(root)
        tiers = {"fast": "light", "balanced": "average", "advanced": "complex"}
        for connection in ({"chatgpt_account": "work"}, {"claude_profile": "work"}):
            data = {"model": "default", "credentials": {}, **connection}
            data["model_tiers"] = {connection_key(data): tiers}
            write_json(root / "config.json", data)
            agent = update_configuration(self.agent, model_tier="advanced")
            with patch("arvex_server.chatgpt.credentials", return_value=("token", "account-default")):
                self.assertEqual(agent._provider(False).model, "complex")
                self.assertEqual(configuration(agent)["effective_model"], "complex")
                self.assertEqual(project_configuration(self.project)["model_tiers"], tiers)
            # Another account/profile has independent tier assignments.
            key = next(iter(connection))
            data[key] = "personal"
            write_json(root / "config.json", data)
            self.assertNotEqual(configuration(agent)["effective_model"], "complex")

    def test_tiers_are_scoped_to_api_tokens_and_environment_override(self):
        root = self.project / ".arvex"
        setup(root, api_key="token-one", model="fallback")
        first = self.save_model_tiers()
        update_project_configuration(self.project, api_key="token-two")
        self.assertEqual(project_configuration(self.project)["model_tiers"]["balanced"], "fallback")
        self.save_model_tiers({"fast": "two-light", "balanced": "two-average", "advanced": "two-complex"})
        self.assertEqual(self.agent._provider(False).model, "two-average")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "token-one"}):
            self.assertEqual(self.agent._provider(False).model, "average-model")
            self.assertEqual(project_configuration(self.project)["model_tiers"], first["model_tiers"])

    def test_invalid_or_unavailable_tiers_leave_connection_and_agent_unchanged(self):
        root = self.project / ".arvex"
        setup(root, api_key="old-token")
        before = (root / "config.json").read_bytes()
        for tiers in ({"fast": "light"}, {"fast": "light", "balanced": "", "advanced": "complex"},
                      {"fast": "light", "balanced": "average", "advanced": "unavailable"}):
            with self.subTest(tiers=tiers), patch("arvex_server.project_config.available_models", return_value={"models": ["light", "average", "complex"]}), self.assertRaises(ArvexError):
                update_project_configuration(self.project, api_key="new-token", model_tiers=tiers)
            self.assertEqual((root / "config.json").read_bytes(), before)
        with self.assertRaises(ArvexError):
            update_configuration(self.agent, model_tier="invalid")
        self.assertEqual(configuration(self.agent)["model_tier"], "balanced")

    def test_tier_validation_uses_proposed_api_token_before_saving(self):
        setup(self.project / ".arvex", api_key="old-token")
        response = Mock()
        response.read.return_value = b'{"data":[{"id":"light"},{"id":"average"},{"id":"complex"}]}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        with patch.dict("os.environ", {"OPENAI_API_KEY": ""}), patch("arvex_server.project_config.build_opener", return_value=opener):
            update_project_configuration(self.project, api_key="new-token", model_tiers={"fast": "light", "balanced": "average", "advanced": "complex"})
        self.assertEqual(opener.open.call_args.args[0].get_header("Authorization"), "Bearer new-token")

    def test_general_settings_are_private_and_model_overrides_can_be_reset(self):
        result = update_project_configuration(self.project, api_key="fixture-secret", model="shared-model")
        self.assertNotIn("fixture-secret", json.dumps(result))
        self.assertTrue(result["connected"])
        self.assertEqual(configuration(self.agent)["effective_model"], "shared-model")
        updated = update_configuration(self.agent, model="agent-model")
        self.assertEqual(configuration(updated)["effective_model"], "agent-model")
        updated = update_configuration(updated, model_source="shared")
        self.assertEqual(configuration(updated)["effective_model"], "shared-model")

    def test_api_models_use_the_current_connection_and_do_not_save_tokens_in_results(self):
        setup(self.project / ".arvex", api_key="fixture-token")
        response = Mock()
        response.read.return_value = b'{"data":[{"id":"model-z"},{"id":"model-a"},{"id":"model-z"}]}'
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        with patch.dict("os.environ", {"OPENAI_API_KEY": "environment-token"}), patch("arvex_server.project_config.build_opener", return_value=opener):
            result = available_models(self.project / ".arvex")
        self.assertEqual(result, {"provider": "openai", "models": ["model-a", "model-z"]})
        request = opener.open.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer environment-token")
        self.assertEqual(request.full_url, "https://api.openai.com/v1/models")

    def test_chatgpt_models_use_selected_account_credentials(self):
        root = self.project / ".arvex"
        setup(root)
        from arvex_server.settings import write_json
        write_json(root / "config.json", {"model": "default", "credentials": {}, "chatgpt_account": "work"})
        with patch("arvex_server.chatgpt.credentials", return_value=("account-token", "chosen")) as credentials, \
             patch("arvex_server.chatgpt._available_models", return_value=["chosen", "other"]) as listing:
            self.assertEqual(available_models(root)["models"], ["chosen", "other"])
        credentials.assert_called_once_with(root, "work")
        listing.assert_called_once_with("account-token")

    def test_invalid_mcp_connections_do_not_change_agent(self):
        before = (self.agent.path / "agent.json").read_bytes()
        for servers in ({"bad": {"command": ""}}, {"bad": {"transport": "http", "url": "file:///tmp/x"}},
                        {"bad": {"command": "server", "args": "--flag"}}, {"bad/name": {"command": "server"}}):
            with self.subTest(servers=servers), self.assertRaises(ArvexError):
                update_configuration(self.agent, mcp_servers=servers)
            self.assertEqual((self.agent.path / "agent.json").read_bytes(), before)

    def test_skill_body_is_loaded_only_when_selected_and_explicitly_requested(self):
        save_skill(self.agent, "review.md", "---\nname: Review\ndescription: Check code changes.\n---\nSECRET WORKFLOW BODY")
        self.assertEqual(skill_instructions(self.agent), "")
        with self.assertRaises(ArvexError):
            load_skill(self.agent, "review.md")
        updated = update_configuration(self.agent, skills=["review.md"])
        self.assertIn("Check code changes.", skill_instructions(updated))
        self.assertNotIn("SECRET WORKFLOW BODY", skill_instructions(updated))
        self.assertIn("SECRET WORKFLOW BODY", load_skill(updated, "review.md"))
        for name in ("../escape.md", "nested/escape.md", ".hidden.md"):
            with self.assertRaises(ArvexError):
                save_skill(updated, name, "body")
        link = updated.path / "skills" / "link.md"
        link.symlink_to(updated.path / "instruction.md")
        with self.assertRaises(ArvexError):
            save_skill(updated, "link.md", "replacement")

    def test_external_mcp_discovery_calls_approval_and_revocation(self):
        fixture = self.project / "mcp_fixture.py"
        fixture.write_text('from mcp.server.mcpserver import MCPServer\n'
                           'server = MCPServer("fixture")\n'
                           '@server.tool()\n'
                           'def echo(text: str) -> dict:\n'
                           '    return {"echo": text}\n'
                           'server.run(transport="stdio")\n')
        import sys
        self.agent = update_configuration(self.agent, mcp_servers={"external": {
            "command": sys.executable, "args": [str(fixture)]}})
        confirm = Mock(return_value=False)
        with self.agent.chat_session(confirm_tool_access=confirm):
            pass
        from contextlib import closing
        with closing(ToolConnections(self.agent, confirm)) as tools:
            tools.start()
            self.assertIn("external/echo", tools.catalog())
            with self.assertRaisesRegex(ArvexError, "explicit confirmation"):
                tools.call_mcp("external/echo", '{"text":"hello"}')
            confirm.return_value = True
            result = tools.call_mcp("external/echo", '{"text":"hello"}')
            self.assertIn("hello", json.dumps(result))
            with self.assertRaisesRegex(ArvexError, "JSON object"):
                tools.call_mcp("external/echo", '[]')
            update_configuration(self.agent, mcp_servers={})
            with self.assertRaisesRegex(ArvexError, "unavailable"):
                tools.call_mcp("external/echo", '{"text":"revoked"}')


class ExistingFolderTests(unittest.TestCase):
    def test_existing_canvas_folder_opens_in_the_project_editor_before_it_has_settings(self):
        from tempfile import TemporaryDirectory
        from arvex.canvas import Canvas
        from arvex.workspace_commands import project_details

        with TemporaryDirectory() as temporary:
            workspace = Path(temporary).resolve()
            folder = workspace / "repo"
            folder.mkdir()
            Canvas(workspace).create({"kind": "project", "name": "repo", "existing": True, "x": 28, "y": 29})
            details = project_details(folder)
            self.assertEqual(details["name"], "repo")
            self.assertEqual(list(folder.iterdir()), [])
            saved = project_details(folder, {**details, "name": "My repo"})
            self.assertEqual((saved["name"], project_details(folder)["name"]), ("My repo", "My repo"))
