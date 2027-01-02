from importlib.metadata import PackageNotFoundError
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import Mock, patch

from arvex_server import ArvexError, create_agent
from arvex_server import claude_account as account
from arvex_server.configuration import configuration
from arvex_server.connections import ConnectionManager
from arvex_server.models import connection_key
from arvex_server.project_config import available_models, project_configuration, update_project_configuration
from arvex_server.settings import setup, shared_settings
from arvex_clt.tools.file_manager import FileManager
from arvex_clt.sandbox import PermissionManager, SandboxConfig


class ClaudeAccountTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "project"
        self.project.mkdir()
        self.profile = self.root / "claude"
        self.env = patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.profile), "XDG_CONFIG_HOME": str(self.root / "config")})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.status = {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty",
                       "email": "PRIVATE@example.test", "access_token": "PRIVATE TOKEN"}

    def gui(self, **options):
        return account.connect_gui(present=Mock(), ready=Mock(), cancelled=Event(), **options)

    def test_bundled_cli_is_preferred_and_missing_extra_is_actionable(self):
        native = self.root / "claude"
        native.write_text("fixture")
        sdk = Mock()
        sdk.locate_file.return_value = native
        with patch.object(account, "distribution", return_value=sdk), patch.object(account, "which") as path:
            self.assertEqual(account.cli_path(), str(native))
            path.assert_not_called()
        with patch.object(account, "distribution", side_effect=PackageNotFoundError), patch.object(account, "which", return_value=None), \
                patch.object(account.Path, "home", return_value=self.root):
            with self.assertRaisesRegex(ArvexError, "uv sync --extra claude-account"):
                account.cli_path()

    @unittest.skipIf(os.name == "nt", "uses POSIX file modes")
    def test_the_newest_editor_extension_supplies_the_cli_when_nothing_else_does(self):
        def extension(version, mode=0o700, editor=".vscode"):
            program = self.root / editor / "extensions" / f"anthropic.claude-code-{version}-linux-x64/resources/native-binary/claude"
            program.parent.mkdir(parents=True)
            program.write_text("fixture")
            program.chmod(mode)
            return program
        extension("2.1.9")
        newest = extension("2.1.10", editor=".cursor")
        extension("2.1.11", mode=0o600)  # Not a program.
        linked = extension("2.1.12")
        linked.unlink()
        linked.symlink_to(newest)
        with patch.object(account, "distribution", side_effect=PackageNotFoundError), patch.object(account.Path, "home", return_value=self.root):
            with patch.object(account, "which", return_value=None):
                self.assertEqual(account.cli_path(), str(newest))
            with patch.object(account, "which", return_value="/usr/bin/true"):
                self.assertNotEqual(account.cli_path(), str(newest))

    def test_environment_cannot_inherit_api_credentials_or_provider_overrides(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "SECRET", "ANTHROPIC_AUTH_TOKEN": "SECRET",
                                    "ANTHROPIC_BASE_URL": "https://evil.test", "CLAUDE_CODE_OAUTH_TOKEN": "SECRET",
                                    "CLAUDE_CODE_USE_BEDROCK": "1", "CLAUDECODE": "nested", "AWS_SECRET_ACCESS_KEY": "SECRET"}):
            env = account.environment()
        for key in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN",
                    "CLAUDE_CODE_USE_BEDROCK", "CLAUDECODE", "AWS_SECRET_ACCESS_KEY"):
            self.assertNotIn(key, env)
        self.assertEqual(env["CLAUDE_CONFIG_DIR"], str(self.profile))

    def test_native_provider_credentials_are_never_exposed_as_project_tools_or_sandbox_files(self):
        native = self.project / "native-store"
        native.mkdir()
        (native / "tokens.json").write_text("SECRET")
        (self.project / ".credentials.json").write_text("SECRET")
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(native)}):
            files = FileManager(self.project, "write", config_dir=self.project / ".arvex", approval_mode="always")
            permissions = PermissionManager(self.project, SandboxConfig.parse({"enabled": True}))
            for path in ("native-store/tokens.json", ".credentials.json", ".claude.json"):
                with self.subTest(path=path), self.assertRaisesRegex(ArvexError, "private"):
                    files.execute("read", path)
                self.assertFalse(permissions.exposed(path))

    def test_claude_status_accepts_only_native_account_and_returns_no_credentials(self):
        with patch.object(account, "_json_command", return_value=(0, self.status)):
            self.assertEqual(account.account_status(), {"ready": True})
        for method in ("api_key", "api_key_helper", "oauth_token", "third_party", "none"):
            with self.subTest(method=method), patch.object(account, "_json_command", return_value=(0, {**self.status, "authMethod": method})):
                with self.assertRaisesRegex(ArvexError, "not a Claude account login"):
                    account.account_status()
        with patch.object(account, "_json_command", return_value=(1, {"loggedIn": False})):
            self.assertEqual(account.account_status(), {"ready": False})
        with patch.object(account, "_json_command", return_value=(9, {"loggedIn": False})):
            with self.assertRaisesRegex(ArvexError, "No new login"):
                account.account_status()

    def test_saved_account_is_reused_by_gui_and_cli_without_new_login(self):
        with patch.object(account, "cli_path", return_value="/trusted/claude"), \
             patch.object(account, "account_status", return_value={"ready": True}), \
             patch("arvex_server.claude._run_login") as gui_login, patch.object(account.subprocess, "run") as cli_login:
            self.assertEqual(self.gui(), {"reused": True})
            self.assertEqual(account.connect(), {"reused": True})
            gui_login.assert_not_called()
            cli_login.assert_not_called()

    def test_first_gui_login_uses_subscription_flag_and_shared_bridge(self):
        with patch.object(account, "cli_path", return_value="/trusted/claude"), \
             patch.object(account, "account_status", side_effect=[{"ready": False}, {"ready": True}]), \
             patch("arvex_server.claude._run_login") as login:
            self.assertEqual(self.gui(), {"reused": False})
            self.assertEqual(login.call_args.args[0], ["/trusted/claude", "auth", "login", "--claudeai"])
            self.assertNotIn("ANTHROPIC_API_KEY", login.call_args.args[1])
            self.assertFalse(Path(login.call_args.kwargs["cwd"]).exists())

    def test_native_gui_url_and_code_bridge_and_later_connection_reuse(self):
        cli = self.root / "fixture-claude"
        authenticated = self.root / "authenticated"
        report = self.root / "login.json"
        cli.write_text(f'#!{sys.executable}\nimport json,os,sys,pathlib\n'
                       f'authenticated=pathlib.Path({str(authenticated)!r})\n'
                       'if "status" in sys.argv:\n'
                       ' print(json.dumps({"loggedIn":authenticated.exists(),"authMethod":"claude.ai","apiProvider":"firstParty"})); sys.exit(0 if authenticated.exists() else 1)\n'
                       'assert "--claudeai" in sys.argv\n'
                       'print("https://claude.ai/oauth/authorize?state=fixture",flush=True)\n'
                       'code=sys.stdin.readline().strip()\n'
                       f'pathlib.Path({str(report)!r}).write_text(json.dumps({{"code":code,"api_key":os.getenv("ANTHROPIC_API_KEY")}}))\n'
                       'authenticated.touch(); sys.exit(0 if code=="fixture-code" else 1)\n')
        cli.chmod(0o700)
        codes, urls = [], []
        def present(url):
            urls.append(url)
            codes[0]("fixture-code")
        with patch.object(account, "cli_path", return_value=str(cli)), patch.dict(os.environ, {"ANTHROPIC_API_KEY": "DO NOT SEND"}):
            result = account.connect_gui(present=present, ready=codes.append, cancelled=Event(), timeout=3)
            self.assertFalse(result["reused"])
            self.assertTrue(self.gui()["reused"])
        self.assertEqual(urls, ["https://claude.ai/oauth/authorize?state=fixture"])
        self.assertEqual(json.loads(report.read_text()), {"code": "fixture-code", "api_key": None})

    def test_saved_credential_failures_require_explicit_reconnect(self):
        self.profile.mkdir(mode=0o700)
        (self.profile / ".credentials.json").write_text("DO NOT READ")
        with patch.object(account, "cli_path", return_value="/trusted/claude"), \
             patch.object(account, "account_status", return_value={"ready": False}), patch("arvex_server.claude._run_login") as login:
            with self.assertRaisesRegex(ArvexError, "Reconnect explicitly"):
                self.gui()
            login.assert_not_called()
        with patch.object(account, "cli_path", return_value="/trusted/claude"), \
             patch.object(account, "account_status", return_value={"ready": True}), patch("arvex_server.claude._run_login") as login:
            self.assertEqual(self.gui(reconnect=True), {"reused": False})
            login.assert_called_once()

    def test_default_and_named_accounts_are_shared_across_projects(self):
        original = account.account_directory()
        self.assertEqual(account.account_directory(), original)
        self.assertEqual(account.account_directory("work"), self.root / "config" / "arvex" / "claude-accounts" / "work")
        for value in ("../escape", "/etc/passwd", "", "bad/name"):
            with self.assertRaises(ArvexError):
                account.account_directory(value)

    def test_model_provider_runs_toolless_in_clean_directory_and_preserves_usage(self):
        report = self.root / "report.json"
        cli = self.root / "fixture-claude"
        cli.write_text(f'#!{sys.executable}\nimport json,os,sys\n'
                       f'open({str(report)!r}, "w").write(json.dumps({{"argv":sys.argv,"env":dict(os.environ),"cwd":os.getcwd(),"prompt":sys.stdin.read()}}))\n'
                       'print(json.dumps({"subtype":"success","is_error":False,"structured_output":{"status":"final","text":"Done"},'
                       '"usage":{"input_tokens":20,"output_tokens":4,"cache_read_input_tokens":10}}))\n')
        cli.chmod(0o700)
        with patch.object(account, "cli_path", return_value=str(cli)), patch.object(account, "account_status", return_value={"ready": True}), \
             patch.dict(os.environ, {"ANTHROPIC_API_KEY": "DO NOT SEND", "ANTHROPIC_BASE_URL": "https://evil.test"}):
            provider = account.ClaudeAccountProvider("sonnet")
            result = provider.step("PRIVATE INSTRUCTIONS", [{"role": "user", "content": "PRIVATE REQUEST"}], None)
        self.assertEqual(result, {"status": "final", "text": "Done"})
        captured = json.loads(report.read_text())
        args = captured["argv"]
        self.assertEqual(args[args.index("--tools") + 1], "")
        self.assertEqual(args[args.index("--disallowedTools") + 1], "mcp__*")
        self.assertIn("--strict-mcp-config", args)
        self.assertEqual(args[args.index("--mcp-config") + 1], '{"mcpServers":{}}')
        self.assertEqual(args[args.index("--setting-sources") + 1], "")
        settings = json.loads(args[args.index("--settings") + 1])
        self.assertTrue(settings["disableAllHooks"])
        self.assertEqual(settings["forceLoginMethod"], "claudeai")
        self.assertNotIn("PRIVATE INSTRUCTIONS", str(args))
        self.assertNotIn("PRIVATE REQUEST", str(args))
        self.assertIn("PRIVATE REQUEST", captured["prompt"])
        self.assertNotIn("ANTHROPIC_API_KEY", captured["env"])
        self.assertNotIn("ANTHROPIC_BASE_URL", captured["env"])
        self.assertIn("--no-session-persistence", args)
        self.assertIn("--disable-slash-commands", args)
        self.assertNotIn("--dangerously-skip-permissions", args)
        self.assertFalse(Path(captured["cwd"]).exists())
        self.assertEqual(provider.last_usage, {"input_tokens": 20, "output_tokens": 4, "cached_input_tokens": 10})

    def test_model_provider_streams_image_blocks_through_the_native_cli(self):
        image = {"media_type": "image/png", "data": "aW1hZ2U="}

        def run(arguments, *, stdin, **options):
            self.assertIn("--input-format", arguments)
            self.assertEqual(arguments[arguments.index("--output-format") + 1], "stream-json")
            message = json.load(stdin)["message"]
            self.assertEqual(message["content"][1], {"type": "image", "source": {"type": "base64", **image}})
            self.assertNotIn(image["data"], message["content"][0]["text"])
            return {"timed_out": False, "truncated": False, "exit_code": 0,
                    "output": '{"type":"system"}\n{"type":"result","subtype":"success",'
                              '"structured_output":{"status":"final","text":"Done"}}\n'}

        with patch.object(account, "account_status", return_value={"ready": True}), \
                patch.object(account, "cli_path", return_value="/trusted/claude"), patch.object(account, "run_process", side_effect=run):
            provider = account.ClaudeAccountProvider()
            result = provider.step("", [{"role": "user", "content": "Describe it.", "images": [image]}], None)
        self.assertEqual(result, {"status": "final", "text": "Done"})

    def test_model_failure_never_falls_back_to_api_or_returns_raw_cli_errors(self):
        provider = account.ClaudeAccountProvider()
        with patch.object(account, "account_status", return_value={"ready": True}), \
             patch.object(account, "_json_command", return_value=(1, {"subtype": "error", "result": "PRIVATE TOKEN"})):
            with self.assertRaisesRegex(ArvexError, "No API-key or Console fallback") as error:
                provider.step("instructions", [], None)
            self.assertNotIn("PRIVATE TOKEN", str(error.exception))
        with patch.object(account, "account_status", return_value={"ready": False}), patch.object(account, "_json_command") as call:
            with self.assertRaises(ArvexError):
                provider.step("instructions", [], None)
            call.assert_not_called()

    def test_provider_rejects_missing_structured_output(self):
        with patch.object(account, "account_status", return_value={"ready": True}), \
             patch.object(account, "_json_command", return_value=(0, {"subtype": "success", "result": "arbitrary text"})):
            with self.assertRaisesRegex(ArvexError, "no structured output"):
                account.ClaudeAccountProvider().step("instructions", [], None)

    def test_project_and_agent_select_account_provider_and_preserve_console_compatibility(self):
        agent = create_agent("worker", self.project)
        with patch.object(account, "account_status", return_value={"ready": True}), patch("arvex_server.project_config.build_opener") as network:
            result = update_project_configuration(self.project, provider="claude_account")
            self.assertEqual(result["provider"], "claude_account")
            self.assertEqual(result["model"], "sonnet")
            self.assertEqual(available_models(agent.config_dir)["models"], ["haiku", "sonnet", "opus"])
            self.assertEqual(configuration(agent)["provider"], "claude_account")
            self.assertIsInstance(agent._provider(False), account.ClaudeAccountProvider)
            self.assertEqual(connection_key(shared_settings(agent.config_dir)), "claude_account:default")
            network.assert_not_called()
            update_project_configuration(self.project, model_tiers={"fast": "haiku", "balanced": "sonnet", "advanced": "opus"})
        with patch("arvex_server.claude._access_token", return_value="fixture"):
            update_project_configuration(self.project, provider="claude", account="console")
        self.assertEqual(project_configuration(self.project)["provider"], "claude")
        self.assertNotIn("claude_account", shared_settings(agent.config_dir))

    def test_python_setup_connects_account_and_switching_clears_it(self):
        with patch.object(account, "connect", return_value={"reused": True}) as login:
            setup(self.project / ".arvex", claude_account=True)
            login.assert_called_once_with("default")
        self.assertEqual(shared_settings(self.project / ".arvex")["claude_account"], "default")
        setup(self.project / ".arvex", api_key="fixture-openai")
        self.assertNotIn("claude_account", shared_settings(self.project / ".arvex"))
        with self.assertRaises(ArvexError):
            setup(self.project / ".arvex", claude=True, claude_account=True)

    def test_connection_manager_uses_account_backend_without_console(self):
        manager = ConnectionManager(self.project)
        self.addCleanup(manager.close)
        with patch.object(account, "connect_gui", return_value={"reused": True}) as login, \
             patch("arvex_server.connections.update_project_configuration") as update, \
             patch("arvex_server.claude.connect_gui", side_effect=AssertionError("Console must not be used")):
            identifier = manager.start("claude_account")
            manager.jobs[identifier]["worker"].join(timeout=3)
            result = manager.status(identifier)
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["provider"], "claude_account")
        login.assert_called_once()
        update.assert_called_once_with(self.project, provider="claude_account", account="default")
        self.assertNotIn("token", str(result))


if __name__ == "__main__":
    unittest.main()
