"""Provider reuse, GUI job isolation and bounded official-Claude-CLI interaction."""

from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from arvex_server import ArvexError
from arvex_server import chatgpt
from arvex_server.connections import ConnectionManager
from arvex_server.settings import read_json, setup, write_json
from arvex_server.project_config import project_configuration, update_sandbox_configuration, sandbox_configuration


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.project.mkdir()
        self.directory = self.project / ".arvex"
        setup(self.directory)
        self.global_root = self.root / "shared"
        self.global_root.mkdir(mode=0o700)
        location = patch("arvex_server.chatgpt.shared_directory", return_value=self.global_root)
        location.start()
        self.addCleanup(location.stop)
        self.tokens = {"access_token": "fixture-access", "refresh_token": "fixture-refresh", "id_token": "fixture-id",
                       "token_type": "Bearer", "expires_in": 3600,
                       "scope": "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"}

    def record(self, client="fixture-client", subject="person", **changes):
        return {"client_id": client, "subject": subject, "host_id": "host-existing", "model": "fixture-model",
                "access_token": "fixture-access", "refresh_token": "fixture-refresh", "id_token": "fixture-id",
                "expires_at": time.time() + 3600, "scopes": list(chatgpt._PLAN_SCOPES), **changes}

    def saved(self, records, *, directory=None):
        write_json((directory or self.global_root) / "chatgpt.json", {"host_id": "host-existing", "accounts": records})

    def test_existing_connection_is_reused_across_projects_without_oauth(self):
        self.saved({"default": self.record()})
        other = self.root / "other"
        other.mkdir()
        with patch("arvex_server.chatgpt._authorize", side_effect=AssertionError("New registration")), \
             patch("arvex_server.chatgpt._available_models", side_effect=AssertionError("Unnecessary model request")):
            for directory in (self.directory, other):
                self.assertTrue(chatgpt.connect(directory, "default", None, show=Mock())["reused"])
                self.assertEqual(chatgpt.credentials(directory, "default"), ("fixture-access", "fixture-model"))
                local = read_json(directory / "chatgpt.json")
                self.assertEqual(local["accounts"]["default"], {"connection": "default"})
                self.assertNotIn("fixture-refresh", json.dumps(local))

    def test_legacy_registration_migrates_without_new_client_or_host_identity(self):
        self.saved({"default": self.record()}, directory=self.directory)
        with patch("arvex_server.chatgpt._authorize", side_effect=AssertionError("New registration")):
            chatgpt.connect(self.directory, "default", None, show=Mock())
        record = chatgpt.account_record(self.directory, "default")
        self.assertEqual(record["client_id"], "fixture-client")
        self.assertEqual(record["host_id"], "host-existing")
        self.assertEqual(read_json(self.directory / "chatgpt.json")["accounts"]["default"], {"connection": "default"})
        self.assertEqual((self.global_root / "chatgpt.json").stat().st_mode & 0o777, 0o600)

    def test_same_label_for_another_registration_never_overwrites_or_mixes_tokens(self):
        self.saved({"default": self.record(client="global-client", refresh_token="global-refresh")})
        self.saved({"default": self.record(client="legacy-client", refresh_token="legacy-refresh")}, directory=self.directory)
        with patch("arvex_server.chatgpt._authorize", side_effect=AssertionError("New registration")):
            chatgpt.connect(self.directory, "default", None, show=Mock())
        records = read_json(self.global_root / "chatgpt.json")["accounts"]
        self.assertEqual(records["default"]["client_id"], "global-client")
        self.assertEqual(records["default"]["refresh_token"], "global-refresh")
        self.assertEqual(chatgpt.account_record(self.directory, "default")["refresh_token"], "legacy-refresh")
        self.assertEqual(len(records), 2)

    def test_shared_directory_itself_is_not_replaced_with_a_self_reference(self):
        self.saved({"default": self.record()})
        chatgpt.connect(self.global_root, "default", None, show=Mock())
        self.assertEqual(chatgpt.credentials(self.global_root, "default")[0], "fixture-access")
        self.assertNotIn("connection", read_json(self.global_root / "chatgpt.json")["accounts"]["default"])

    def test_interrupted_exchange_retains_issued_client_for_retry(self):
        def interrupted(host, previous, show, *, on_registered):
            self.assertFalse(previous)
            on_registered("issued-once")
            raise ArvexError("Token exchange failed")
        with self.assertRaisesRegex(ArvexError, "exchange failed"):
            chatgpt.connect(self.directory, "default", None, show=Mock(), authorize=interrupted)
        store = read_json(self.global_root / "chatgpt.json")
        self.assertEqual(store["pending"]["default"]["client_id"], "issued-once")
        def retry(host, previous, show, *, on_registered):
            self.assertEqual(previous["client_id"], "issued-once")
            return "issued-once", "nonce", self.tokens
        with patch("arvex_server.chatgpt._identity", return_value={"sub": "person", "email": "person@example.test"}), \
             patch("arvex_server.chatgpt._available_models", return_value=["fixture-model"]):
            chatgpt.connect(self.directory, "default", None, show=Mock(), authorize=retry)
        self.assertEqual(chatgpt.account_record(self.directory, "default")["client_id"], "issued-once")
        self.assertEqual(read_json(self.global_root / "chatgpt.json").get("pending"), {})

    def test_model_discovery_failure_keeps_valid_tokens_and_does_not_reregister(self):
        def authorize(host, previous, show, *, on_registered):
            on_registered("issued-once")
            return "issued-once", "nonce", self.tokens
        with patch("arvex_server.chatgpt._identity", return_value={"sub": "person"}), \
             patch("arvex_server.chatgpt._available_models", side_effect=ArvexError("models unavailable")):
            with self.assertRaisesRegex(ArvexError, "models unavailable"):
                chatgpt.connect(self.directory, "default", None, show=Mock(), authorize=authorize)
        with patch("arvex_server.chatgpt._authorize", side_effect=AssertionError("New registration")), \
             patch("arvex_server.chatgpt._available_models", return_value=["fixture-model"]):
            chatgpt.connect(self.directory, "default", None, show=Mock())
        self.assertEqual(chatgpt.credentials(self.directory, "default")[0], "fixture-access")

    def test_network_failure_during_refresh_does_not_start_browser_registration(self):
        self.saved({"default": self.record(expires_at=0)})
        with patch("arvex_server.chatgpt._exchange", side_effect=ArvexError("network unavailable")), \
             patch("arvex_server.chatgpt._authorize", side_effect=AssertionError("Registration on network failure")):
            with self.assertRaisesRegex(ArvexError, "network unavailable"):
                chatgpt.connect(self.directory, "default", None, show=Mock())
        self.assertEqual(chatgpt.account_record(self.directory, "default")["refresh_token"], "fixture-refresh")

    def test_two_projects_refresh_one_shared_rotating_session_once(self):
        self.saved({"default": self.record()})
        other = self.root / "other"
        other.mkdir()
        chatgpt.connect(self.directory, "default", None, show=Mock())
        chatgpt.connect(other, "default", None, show=Mock())
        self.saved({"default": self.record(expires_at=0)})
        tokens = {**self.tokens, "access_token": "renewed-access", "refresh_token": "renewed-refresh"}
        with patch("arvex_server.chatgpt._exchange", return_value=tokens) as exchange, ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(chatgpt.credentials, directory, "default") for directory in (self.directory, other)]
            self.assertEqual([future.result(timeout=3)[0] for future in futures], ["renewed-access"] * 2)
        exchange.assert_called_once()
        self.assertEqual(chatgpt.account_record(other, "default")["refresh_token"], "renewed-refresh")

    def test_parallel_connect_cannot_migrate_over_an_inflight_registration(self):
        entered, release = Event(), Event()
        other = self.root / "other"
        other.mkdir()
        self.saved({"default": self.record(client="legacy-client")}, directory=other)
        original = (other / "chatgpt.json").read_bytes()
        def authorize(host, previous, show, *, on_registered):
            entered.set()
            if not release.wait(timeout=3):
                raise ArvexError("Test authorization timed out")
            on_registered("issued-once")
            return "issued-once", "nonce", self.tokens
        with patch("arvex_server.chatgpt._identity", return_value={"sub": "person"}), \
             patch("arvex_server.chatgpt._available_models", return_value=["fixture-model"]), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(chatgpt.connect, self.directory, "default", None, show=Mock(), authorize=authorize)
            try:
                self.assertTrue(entered.wait(timeout=2))
                with self.assertRaisesRegex(ArvexError, "busy"):
                    chatgpt.connect(other, "default", None, show=Mock())
                self.assertEqual(read_json(self.global_root / "chatgpt.json")["accounts"], {})
                self.assertEqual((other / "chatgpt.json").read_bytes(), original)
            finally:
                release.set()
            future.result(timeout=3)

    def test_credential_symlinks_and_hardlinks_are_rejected(self):
        outside = self.root / "outside.json"
        write_json(outside, {"host_id": "host", "accounts": {"default": self.record()}})
        target = self.global_root / "chatgpt.json"
        target.symlink_to(outside)
        with self.assertRaises(ArvexError):
            chatgpt.account_record(self.directory, "default")
        target.unlink()
        os.link(outside, target)
        with self.assertRaises(ArvexError):
            chatgpt.account_record(self.directory, "default")

    def test_gui_jobs_reuse_connections_and_expose_no_tokens(self):
        self.saved({"default": self.record(email="person@example.test")})
        manager = ConnectionManager(self.project)
        self.addCleanup(manager.close)
        identifier = manager.start("chatgpt")
        manager.jobs[identifier]["worker"].join(timeout=3)
        public = manager.status(identifier)
        self.assertEqual(public["status"], "complete", public)
        self.assertEqual(project_configuration(self.project)["provider"], "chatgpt")
        self.assertNotIn("fixture-access", json.dumps(public))
        self.assertNotIn("fixture-refresh", json.dumps(chatgpt.saved_accounts(self.directory)))
        self.assertEqual(public["url"], "")

    def test_gui_duplicate_clicks_share_attempt_cancel_stops_activation(self):
        entered = Event()
        def waiting(directory, account, model, **options):
            entered.set()
            # The manager's authorization adapter provides the cancellation event.
            options["authorize"]("host", {}, Mock())
        def authorize(host, previous, show, **options):
            options["on_ready"](lambda value: None)
            options["open_browser"]("https://auth.openai.com/api/accounts/authorize?state=fixture")
            options["cancelled"].wait(timeout=3)
            raise ArvexError("cancelled")
        manager = ConnectionManager(self.project)
        self.addCleanup(manager.close)
        with patch("arvex_server.chatgpt.connect", side_effect=waiting), patch("arvex_server.chatgpt._authorize", side_effect=authorize):
            identifier = manager.start("chatgpt")
            self.assertTrue(entered.wait(timeout=2))
            self.assertEqual(manager.start("chatgpt"), identifier)
            with self.assertRaises(ArvexError):
                manager.start("claude")
            manager.cancel(identifier)
            manager.jobs[identifier]["worker"].join(timeout=3)
        self.assertEqual(manager.status(identifier)["status"], "cancelled")
        self.assertEqual(project_configuration(self.project)["provider"], "openai")

    def test_gui_refuses_untrusted_urls_and_identity_token_hints(self):
        manager = ConnectionManager(self.project)
        self.addCleanup(manager.close)
        job = {"provider": "chatgpt"}
        for url in ("https://evil.test/login", "http://auth.openai.com/login", "https://auth.openai.com/?id_token_hint=SECRET"):
            with self.assertRaises(ArvexError):
                manager._present(job, url)

    def test_sandbox_settings_update_preserves_policy_and_rejects_escape_options(self):
        self.assertFalse(sandbox_configuration(self.project)["enabled"])
        updated = update_sandbox_configuration(self.project, {"enabled": True, "cpus": 2.0})
        self.assertTrue(updated["enabled"])
        self.assertEqual(updated["network"], "none")
        self.assertEqual(updated["cpus"], 2.0)
        before = (self.directory / "sandbox.json").read_bytes()
        for changes in ({"network": "host"}, {"enabled": "true"}, {"mounts": ["/"]}, {"memory_mb": 128}):
            with self.assertRaises(ArvexError):
                update_sandbox_configuration(self.project, changes)
            self.assertEqual((self.directory / "sandbox.json").read_bytes(), before)
        self.assertEqual((self.directory / "sandbox.json").stat().st_mode & 0o777, 0o600)


class ClaudeGUIConnectionTests(unittest.TestCase):
    def test_missing_cli_explains_external_installation_without_starting_login(self):
        from arvex_server.claude import connect_gui
        with patch("shutil.which", return_value=None), patch("arvex_server.claude._profile_connection") as profile:
            with self.assertRaisesRegex(ArvexError, "standalone ant CLI") as error:
                connect_gui("default", present=Mock(), ready=Mock(), cancelled=Event())
            self.assertIn("https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart", str(error.exception))
            self.assertIn("ant --version", str(error.exception))
            profile.assert_not_called()

    def test_official_cli_url_and_code_are_bridged_without_forwarding_output_or_env_secrets(self):
        from arvex_server.claude import connect_gui
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            ant = root / "ant"
            report = root / "report.json"
            ant.write_text(f'#!{sys.executable}\nimport json,os,sys\n'
                'if "print-credentials" in sys.argv:\n print("fixture-claude-token"); sys.exit()\n'
                'print("PRIVATE CLI OUTPUT",flush=True)\n'
                'print("https://platform.claude.com/oauth/authorize?state=fixture",flush=True)\n'
                'code=sys.stdin.readline().strip()\n'
                f'open({str(report)!r},"w").write(json.dumps({{"code":code,"api_key":os.getenv("ANTHROPIC_API_KEY"),"args":sys.argv}}))\n'
                'sys.exit(0 if code=="fixture-code" else 1)\n')
            ant.chmod(0o700)
            submitted, urls = [], []
            def present(url):
                urls.append(url)
                with self.assertRaises(ArvexError):
                    submitted[0]("bad\ncode")
                submitted[0]("fixture-code")
            with patch.dict(os.environ, {"PATH": str(root) + os.pathsep + os.environ.get("PATH", ""),
                                         "ANTHROPIC_API_KEY": "DO NOT FORWARD", "ANTHROPIC_CONFIG_DIR": str(root / "profiles")}):
                result = connect_gui("default", present=present, ready=submitted.append, cancelled=Event(), reconnect=True, timeout=3)
            self.assertFalse(result["reused"])
            self.assertEqual(urls, ["https://platform.claude.com/oauth/authorize?state=fixture"])
            data = json.loads(report.read_text())
            self.assertIsNone(data["api_key"])
            self.assertIn("--no-browser", data["args"])


class ClaudeReuseTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.profiles = self.root / "profiles"
        environment = patch.dict(os.environ, {"ANTHROPIC_CONFIG_DIR": str(self.profiles)})
        environment.start()
        self.addCleanup(environment.stop)

    def test_gui_and_cli_reuse_existing_profile_without_login(self):
        from arvex_server.claude import connect, connect_gui
        present, ready = Mock(), Mock()
        with patch("arvex_server.claude._access_token", return_value="saved-token") as access, \
             patch("arvex_server.claude._ant", side_effect=AssertionError("Unexpected login")), \
             patch("arvex_server.claude._login_gui", side_effect=AssertionError("Unexpected GUI login")), \
             patch("shutil.which", return_value="/trusted/ant"):
            self.assertTrue(connect("default")["reused"])
            self.assertTrue(connect_gui("default", present=present, ready=ready, cancelled=Event())["reused"])
            self.assertEqual([call.args for call in access.call_args_list], [("default",), ("default",)])
        present.assert_not_called()
        ready.assert_not_called()
        self.assertFalse(self.profiles.exists())

    def test_saved_credential_or_profile_failure_never_automatically_starts_login(self):
        from arvex_server.claude import connect, connect_gui
        for folder in ("credentials", "configs"):
            with self.subTest(folder=folder):
                path = self.profiles / folder / "work.json"
                path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                write_json(path, {"version": "1.0", "fixture": "saved state"})
                original = path.read_bytes()
                with patch("arvex_server.claude._access_token", side_effect=ArvexError("Temporary refresh failure")), \
                     patch("arvex_server.claude._ant", side_effect=AssertionError("Unexpected login")), \
                     patch("arvex_server.claude._login_gui", side_effect=AssertionError("Unexpected GUI login")), \
                     patch("shutil.which", return_value="/trusted/ant"):
                    with self.assertRaisesRegex(ArvexError, "No new login was started"):
                        connect("work")
                    with self.assertRaisesRegex(ArvexError, "No new login was started"):
                        connect_gui("work", present=Mock(), ready=Mock(), cancelled=Event())
                self.assertEqual(path.read_bytes(), original)
                path.unlink()

    def test_cli_setup_across_projects_and_gui_share_one_official_cli_profile(self):
        from arvex_server.claude import connect_gui, saved_profiles
        ant = self.root / "ant"
        calls = self.root / "calls.jsonl"
        ant.write_text(f'#!{sys.executable}\nimport json,os,pathlib,sys\n'
            'profile=sys.argv[sys.argv.index("--profile")+1]\n'
            'path=pathlib.Path(os.environ["ANTHROPIC_CONFIG_DIR"])/"credentials"/(profile+".json")\n'
            f'with open({str(calls)!r},"a") as log: log.write(json.dumps({{"action":sys.argv[2],"profile":profile}})+"\\n")\n'
            'if sys.argv[2]=="print-credentials":\n'
            ' if not path.exists(): sys.exit(1)\n'
            ' print(json.loads(path.read_text())["access_token"]); sys.exit()\n'
            'if sys.argv[2]=="login":\n'
            ' path.parent.mkdir(parents=True,exist_ok=True)\n'
            ' path.write_text(json.dumps({"access_token":"saved-claude-token"}))\n'
            ' path.chmod(0o600); sys.exit()\n'
            'sys.exit(1)\n')
        ant.chmod(0o700)
        with patch.dict(os.environ, {"PATH": str(self.root) + os.pathsep + os.environ.get("PATH", "")}):
            for name in ("first-project", "second-project"):
                project = self.root / name
                project.mkdir()
                result = subprocess.run([sys.executable, "-m", "arvex", "setup", "--claude"], cwd=project,
                                        capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(read_json(project / ".arvex" / "config.json")["claude_profile"], "default")
            with patch("arvex_server.claude._login_gui", side_effect=AssertionError("Unexpected GUI login")):
                self.assertTrue(connect_gui("default", present=Mock(), ready=Mock(), cancelled=Event())["reused"])
            actions = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertEqual([entry for entry in actions if entry["action"] == "login"], [{"action": "login", "profile": "default"}])
            self.assertEqual(saved_profiles(), [{"account": "default", "ready": True}])
            # Reauthorization is allowed only when requested, using the same profile.
            result = subprocess.run([sys.executable, "-m", "arvex", "setup", "--claude", "--reconnect"],
                                    cwd=project, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            actions = [json.loads(line) for line in calls.read_text().splitlines()]
            self.assertEqual([entry["profile"] for entry in actions if entry["action"] == "login"], ["default", "default"])
            self.assertEqual([path.name for path in (self.profiles / "credentials").iterdir()], ["default.json"])

    def test_explicit_gui_reconnect_uses_same_profile(self):
        from arvex_server.claude import connect_gui
        present, ready, cancelled = Mock(), Mock(), Event()
        with patch("shutil.which", return_value="/trusted/ant"), \
             patch("arvex_server.claude._access_token", return_value="saved-token") as access, \
             patch("arvex_server.claude._login_gui", return_value={"reused": False}) as login:
            self.assertFalse(connect_gui("work", present=present, ready=ready, cancelled=cancelled, reconnect=True)["reused"])
            login.assert_called_once_with("work", present=present, ready=ready, cancelled=cancelled, timeout=600)
            access.assert_not_called()

    def test_parallel_first_connections_do_not_start_duplicate_logins(self):
        from arvex_server.claude import connect, connect_gui
        entered, release, authorized = Event(), Event(), Event()
        def access(profile):
            if authorized.is_set():
                return "saved-token"
            raise ArvexError("No saved profile yet")
        def login(action, profile):
            entered.set()
            if not release.wait(timeout=3):
                raise ArvexError("Test login timed out")
            authorized.set()
        with patch("arvex_server.claude._access_token", side_effect=access), \
             patch("arvex_server.claude._ant", side_effect=login) as ant, \
             patch("arvex_server.claude._login_gui", side_effect=AssertionError("Duplicate GUI login")), \
             patch("shutil.which", return_value="/trusted/ant"), ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(connect, "default")
            try:
                self.assertTrue(entered.wait(timeout=2))
                with self.assertRaisesRegex(ArvexError, "already connecting"):
                    connect_gui("default", present=Mock(), ready=Mock(), cancelled=Event())
            finally:
                release.set()
            self.assertFalse(future.result(timeout=3)["reused"])
            self.assertTrue(connect("default")["reused"])
            ant.assert_called_once_with("login", "default")

    def test_named_profiles_are_not_replaced_by_default(self):
        from arvex_server.claude import connect
        authorized = {"default"}
        def access(profile):
            if profile not in authorized:
                raise ArvexError("No saved profile")
            return "saved-" + profile
        def login(action, profile):
            authorized.add(profile)
        with patch("arvex_server.claude._access_token", side_effect=access), \
             patch("arvex_server.claude._ant", side_effect=login) as ant:
            self.assertFalse(connect("work")["reused"])
            self.assertTrue(connect("work")["reused"])
            self.assertTrue(connect("default")["reused"])
            ant.assert_called_once_with("login", "work")

    def test_gui_lists_saved_profile_names_without_reading_tokens(self):
        from arvex_server.claude import saved_profiles
        for folder, name in (("configs", "work"), ("credentials", "default"), ("credentials", "work")):
            path = self.profiles / folder / (name + ".json")
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_text("SECRET CONTENTS ARE NOT EVEN VALID JSON")
        self.assertEqual(saved_profiles(), [{"account": "default", "ready": True}, {"account": "work", "ready": True}])


if __name__ == "__main__":
    unittest.main()
