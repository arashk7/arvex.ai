from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import stat
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import uvicorn

from arvex_clt import ArvexError, Client, ClientError, initialize
from arvex_server import ArvexError as ServerError, create_agent
from arvex_server.configuration import update_configuration
from arvex_server.server import create_app
from arvex_server.tools.mcp_client import ToolConnections
from arvex_clt.tools import LocalTools
from arvex_clt.tools.permissions import command_warning


class ClientIntegrationTests(unittest.TestCase):
    def test_gui_claude_account_is_separate_from_console_and_admin_only(self):
        admin = Client(self.url, "admin-token", self.local)
        with self.assertRaisesRegex(ClientError, "403"):
            self.client._request("/v1/connections", {"provider": "claude_account"})
        with patch("arvex_server.claude_account.connect_gui", return_value={"reused": True}) as login, \
             patch("arvex_server.claude_account.account_status", return_value={"ready": True}), \
             patch("arvex_server.claude.connect_gui", side_effect=AssertionError("Console must not be used")):
            job = admin._request("/v1/connections", {"provider": "claude_account"})
            deadline = time.monotonic() + 3
            while job["status"] in ("starting", "waiting") and time.monotonic() < deadline:
                job = admin._request("/v1/connections/" + job["id"])
            self.assertEqual(job["status"], "complete", job)
            self.assertEqual(admin._request("/v1/config")["provider"], "claude_account")
            self.assertEqual(admin._request("/v1/agents/aras/config")["provider"], "claude_account")
            self.assertEqual(admin._request("/v1/models")["models"], ["haiku", "sonnet", "opus"])
            self.assertIn("claude_account", admin._request("/v1/connections"))
            login.assert_called_once()

    def test_gui_sandbox_and_connection_controls_require_admin_and_keep_credentials_private(self):
        admin = Client(self.url, "admin-token", self.local)
        for path, data in (("/v1/sandbox", {"enabled": True}),
                           ("/v1/connections", {"provider": "chatgpt"})):
            with self.assertRaisesRegex(ClientError, "403"):
                self.client._request(path, data, method="PATCH" if path.endswith("sandbox") else "POST")
        self.assertFalse(admin._request("/v1/sandbox")["enabled"])
        updated = admin._request("/v1/sandbox", {"enabled": True, "cpus": 2.0}, method="PATCH")
        self.assertTrue(updated["enabled"])
        self.assertEqual(updated["cpus"], 2.0)
        with self.assertRaisesRegex(ClientError, "400"):
            admin._request("/v1/sandbox", {"network": "host"}, method="PATCH")
        with patch("arvex_server.chatgpt.connect", return_value={"reused": True, "access_token": "NEVER RETURN"}), \
             patch("arvex_server.connections.update_project_configuration", return_value={}):
            job = admin._request("/v1/connections", {"provider": "chatgpt"})
            deadline = time.monotonic() + 3
            while job["status"] in ("starting", "waiting") and time.monotonic() < deadline:
                job = admin._request("/v1/connections/" + job["id"])
            self.assertEqual(job["status"], "complete", job)
            self.assertNotIn("NEVER RETURN", str(job))
        with self.assertRaisesRegex(ClientError, "400"):
            admin._request("/v1/connections", {"provider": "chatgpt", "reconnect": "true"})

    def test_child_history_review_api_is_owner_scoped_and_admin_only(self):
        import json
        from arvex_server.delegation import WorkSession
        from arvex_server.workflow import WorkflowStore
        self.provider.step.return_value = {"status": "final", "text": "Finished review", "path": "", "content": ""}
        with WorkSession(self.agent, None) as session:
            task = session.spawn({"task": "Retain for tests"})
            session.futures[task["id"]].result(timeout=5)
        opener = build_opener(ProxyHandler({}))
        route = f"/v1/agents/aras/subagents/{task['id']}"
        def request(path, data=None, token="admin-token"):
            response = opener.open(Request(self.url + path, data=json.dumps(data).encode() if data is not None else None,
                headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"}), timeout=5)
            with response:
                return json.load(response)
        self.assertTrue(request(route)["history"])
        with self.assertRaises(HTTPError) as denied:
            request(route + "/review", {"verified": True, "evidence": "Verified"}, token="client-token")
        self.assertEqual(denied.exception.code, 403)
        with self.assertRaises(HTTPError) as unverified:
            request(route + "/review", {"clear_history": True})
        self.assertEqual(unverified.exception.code, 400)
        create_agent("other", self.project)
        with self.assertRaises(HTTPError):
            request(route.replace("/aras/", "/other/") + "/review", {"verified": True, "evidence": "Other owner"})
        self.assertEqual(request(route + "/review", {"verified": True, "evidence": "Checked the output"})["review_status"], "verified")
        self.assertTrue(request(route + "/review", {"clear_history": True})["history_cleared"])
        self.assertEqual(request(route)["history"], [])
        self.assertEqual(WorkflowStore(self.agent).task(task["id"])["result"], "")

    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "server"
        self.local = self.root / "client"
        self.project.mkdir()
        self.local.mkdir()
        self.agent = create_agent("aras", self.project, config_dir=self.root / "preferences")
        self.agent = update_configuration(self.agent, tools=["filesystem", "terminal"], file_access="write")
        self.provider = Mock()
        provider_patch = patch.object(type(self.agent), "_provider", return_value=self.provider)
        provider_patch.start()
        self.addCleanup(provider_patch.stop)
        self.app = create_app(self.project, "admin-token", "instance", client_token="client-token", gui=True)
        self.config = uvicorn.Config(self.app, host="127.0.0.1", port=0, log_level="warning", access_log=False)
        self.server = uvicorn.Server(self.config)
        listener = self.config.bind_socket()
        self.addCleanup(listener.close)
        self.url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        self.thread = Thread(target=self.server.run, kwargs={"sockets": [listener]}, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)
        deadline = time.monotonic() + 10
        while not self.server.started and self.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(self.server.started)
        self.approvals = Mock(return_value=True)
        self.client = initialize(self.url, "client-token", self.local, file_access="write", terminal_access=True,
                                 confirm_tool_access=self.approvals)

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.assertFalse(self.thread.is_alive())

    def test_remote_agent_executes_files_and_terminal_only_on_client_and_retries_safely(self):
        (self.local / "notes.txt").write_text("CLIENT notes", encoding="utf-8")
        (self.project / "notes.txt").write_text("SERVER notes", encoding="utf-8")
        self.provider.step.side_effect = [
            {"status": "read", "text": "", "path": "notes.txt", "content": ""},
            {"status": "create", "text": "", "path": "generated.txt", "content": "created on client"},
            {"status": "execute", "text": "", "path": ".", "content": "pwd; printf terminal > terminal.txt"},
            {"status": "final", "text": "Done locally.", "path": "", "content": ""},
        ]
        with patch.object(ToolConnections, "execute", side_effect=AssertionError("Server tools must not execute")):
            self.assertEqual(self.client.chat("aras", "Work in my directory", message_id="local-work"), "Done locally.")
            self.assertEqual(self.client.chat("aras", "Work in my directory", message_id="local-work"), "Done locally.")
        self.assertEqual(self.provider.step.call_count, 4)
        self.assertIn("CLIENT notes", str(self.provider.step.call_args_list))
        self.assertNotIn("SERVER notes", str(self.provider.step.call_args_list))
        self.assertIn(str(self.local), str(self.provider.step.call_args_list))
        self.assertEqual((self.local / "generated.txt").read_text(), "created on client")
        self.assertEqual((self.local / "terminal.txt").read_text(), "terminal")
        self.assertFalse((self.project / "generated.txt").exists())
        self.assertFalse((self.project / "terminal.txt").exists())
        self.assertEqual(self.client.history("aras"), self.agent.history())
        self.assertEqual(len(self.agent.history()), 2)
        self.assertEqual(self.approvals.call_count, 2)
        self.assertEqual(self.approvals.call_args.args[0].operation, "execute")
        self.assertIn("terminal.txt", self.approvals.call_args.args[0].content)
        self.assertIsNotNone(self.approvals.call_args.args[0].warning)

    def test_client_token_cannot_manage_agents_or_execute_server_tools(self):
        opener = build_opener(ProxyHandler({}))
        for path, method in (("/v1/agents/aras/config", "GET"), ("/v1/agents/aras/chat", "POST"),
                             ("/_shutdown", "POST"), ("/v1/agents", "POST"),
                             ("/v1/config", "GET"), ("/v1/config", "PATCH"), ("/v1/models", "GET"),
                             ("/v1/agents/aras/models", "GET"),
                             ("/v1/agents/aras/skills/skill.md", "GET"),
                             ("/v1/agents/aras/skills/skill.md", "PUT"),
                             ("/v1/agents/aras/config", "PATCH")):
            with self.subTest(path=path, method=method):
                request = Request(self.url + path, method=method, headers={"Authorization": "Bearer client-token"})
                with self.assertRaises(HTTPError) as rejected:
                    opener.open(request, timeout=3)
                self.assertEqual(rejected.exception.code, 403)
                rejected.exception.close()
        self.assertEqual(self.client.agents(), ["aras"])
        with self.assertRaises(ClientError):
            self.client._request("/v1/client/agents/aras/config", {"model": "other"})
        self.assertEqual(self.agent.history(), [])
        self.assertFalse(hasattr(self.client, "create_agent"))
        self.assertFalse(hasattr(self.client, "configure"))

    def test_admin_general_settings_models_and_markdown_skills(self):
        import json

        self.agent.config_dir.mkdir(parents=True, exist_ok=True)
        opener = build_opener(ProxyHandler({}))

        def admin(path, data=None, method=None):
            request = Request(self.url + path, method=method,
                              data=json.dumps(data).encode() if data is not None else None,
                              headers={"Authorization": "Bearer admin-token", "Content-Type": "application/json"})
            with opener.open(request, timeout=3) as response:
                return json.load(response)

        saved = admin("/v1/config", {"api_key": "fixture-secret", "model": "project-model"}, "PATCH")
        self.assertNotIn("fixture-secret", json.dumps(saved))
        self.assertEqual(admin("/v1/config")["model"], "project-model")
        with patch("arvex_server.server.available_models", return_value={"provider": "openai", "models": ["model-a"]}) as listing:
            self.assertEqual(admin("/v1/models")["models"], ["model-a"])
            listing.assert_called_with(self.project / ".arvex")
            self.assertEqual(admin("/v1/agents/aras/models")["models"], ["model-a"])
            listing.assert_called_with(self.agent.config_dir)
        content = "---\nname: Review\ndescription: Check changes.\n---\nPrivate workflow instructions."
        self.assertEqual(admin("/v1/agents/aras/skills/review.md", {"content": content}, "PUT")["name"], "Review")
        self.assertEqual(admin("/v1/agents/aras/skills/review.md")["content"].strip(), content)
        config = admin("/v1/agents/aras/config")
        self.assertIn("review.md", config["available_skills"])
        self.assertNotIn("Private workflow instructions.", json.dumps(config))

    def test_client_chat_never_opens_external_mcp_connections(self):
        update_configuration(self.agent, mcp_servers={"external": {"command": "nonexistent-fixture-service"}})
        self.provider.step.return_value = {"status": "final", "text": "Client chat works.", "path": "", "content": ""}
        with patch("arvex_server.tools.mcp_client.MCPConnection.start", side_effect=AssertionError("MCP must stay on Arvex local chat")):
            self.assertEqual(self.client.chat("aras", "Hello"), "Client chat works.")
        statuses = self.provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"]
        self.assertNotIn("mcp", statuses)

    def test_precise_remote_tools_and_usage_report_keep_execution_on_client(self):
        from hashlib import sha256
        import json

        content = "".join(f"client line {number}\n" for number in range(1, 1501))
        (self.local / "large.txt").write_text(content)
        (self.project / "large.txt").write_text("SERVER PRIVATE CONTENT")
        self.provider.model = "fixture-model"
        self.provider.last_usage = {"input_tokens": 30, "output_tokens": 4}
        self.provider.step.side_effect = [
            {"status": "search", "path": "large.txt", "content": '{"query":"client line 1400"}', "text": ""},
            {"status": "read_range", "path": "large.txt", "content": '{"start":1400,"end":1401}', "text": ""},
            {"status": "patch", "path": "large.txt", "content": json.dumps({"sha256": sha256(content.encode()).hexdigest(), "old": "client line 1400\n", "new": "updated\n"}), "text": ""},
            {"status": "final", "path": "", "content": "", "text": "Updated the client file."},
        ]
        self.assertEqual(self.client.chat("aras", "Find and update line 1400"), "Updated the client file.")
        self.assertIn("updated\n", (self.local / "large.txt").read_text())
        self.assertEqual((self.project / "large.txt").read_text(), "SERVER PRIVATE CONTENT")
        self.assertNotIn("SERVER PRIVATE CONTENT", str(self.provider.step.call_args_list))
        self.approvals.assert_called_once()
        self.assertEqual(self.approvals.call_args.args[0].operation, "patch")
        with self.assertRaisesRegex(ClientError, "403"):
            self.client._request("/v1/agents/aras/execution")
        admin = Client(self.url, "admin-token", self.local)
        report = admin._request("/v1/agents/aras/execution")
        self.assertEqual(report["totals"]["calls"], 4)
        self.assertEqual(report["totals"]["input_tokens"], 120)
        self.assertNotIn("client line 1400", str(report))
        config = admin._request("/v1/agents/aras/config", {"context_limit": 24000, "max_model_calls": 5}, method="PATCH")
        self.assertEqual(config["context_limit"], 24000)
        self.assertEqual(config["max_model_calls"], 5)

    def test_legacy_client_turns_do_not_advertise_new_file_operations(self):
        self.provider.step.return_value = {"status": "final", "text": "Legacy works.", "path": "", "content": ""}
        result = self.client._request("/v1/client/agents/aras/chat", {"message": "Hello", "message_id": "legacy-client"})
        self.assertEqual(result["answer"], "Legacy works.")
        statuses = self.provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"]
        self.assertIn("read", statuses)
        self.assertNotIn("read_range", statuses)
        self.assertNotIn("next_after", self.provider.step.call_args.args[0])

    def test_remote_subagent_uses_only_scoped_client_files(self):
        import json
        from arvex_server.workflow import WorkflowStore

        (self.local / "notes.txt").write_text("CLIENT DELEGATED NOTES")
        (self.project / "notes.txt").write_text("SERVER SECRET")
        child = Mock()
        child.step.side_effect = [
            {"status": "read_range", "text": "", "path": "notes.txt", "content": '{"start":1,"end":1}'},
            {"status": "search", "text": "", "path": "notes.txt", "content": '{"query":"CLIENT"}'},
            {"status": "final", "text": "Read client notes.", "path": "", "content": ""},
        ]
        spawn = {"task": "Read the scoped notes", "name": "reader", "model_tier": "fast", "scope": [{"path": "notes.txt", "kind": "file"}]}
        self.provider.step.side_effect = [
            {"status": "spawn_subagent", "text": "", "path": "", "content": json.dumps(spawn)},
            {"status": "wait_subagents", "text": "", "path": "", "content": ""},
            {"status": "final", "text": "Delegated work completed.", "path": "", "content": ""},
        ]
        with patch.object(type(self.agent), "_provider", new=lambda agent, demo, **options: child if options.get("model_tier") else self.provider), \
             patch("arvex_server.delegation.ScopedFileManager", side_effect=AssertionError("Server files must not execute")):
            self.assertEqual(self.client.chat("aras", "Delegate reading the notes"), "Delegated work completed.")
        self.assertIn("CLIENT DELEGATED NOTES", str(child.step.call_args_list))
        self.assertNotIn("SERVER SECRET", str(child.step.call_args_list))
        self.assertEqual(WorkflowStore(self.agent).tasks()[0]["status"], "completed")
        self.assertEqual(WorkflowStore(self.agent).tasks()[0]["tier"], "fast")

    def test_client_tokens_cannot_create_unrestricted_server_subagents(self):
        import json
        request = Request(self.url + "/v1/agents/aras/subagents", method="POST",
                          data=json.dumps({"task": "Try to execute on the server"}).encode(),
                          headers={"Authorization": "Bearer client-token", "Content-Type": "application/json"})
        with self.assertRaises(HTTPError) as rejected:
            build_opener(ProxyHandler({})).open(request, timeout=3)
        self.assertEqual(rejected.exception.code, 403)
        rejected.exception.close()

    def test_client_can_clear_history_and_retries_do_not_restore_cached_answers(self):
        self.provider.step.side_effect = [
            {"status": "final", "text": "First answer.", "path": "", "content": ""},
            {"status": "final", "text": "New answer.", "path": "", "content": ""},
            {"status": "final", "text": "After CLI clear.", "path": "", "content": ""},
        ]
        self.assertEqual(self.client.chat("aras", "Keep this preference", message_id="same-id"), "First answer.")
        result = self.client.clear_history("aras")
        self.assertEqual(result, {"agent": "aras", "cleared_turns": 1, "memory_preserved": True})
        self.assertEqual(self.client.history("aras"), [])
        self.assertEqual(self.agent.history(), [])
        self.assertEqual(self.client.chat("aras", "Keep this preference", message_id="same-id"), "New answer.")
        self.assertEqual(len(self.agent.history()), 2)
        self.assertIn("First answer.", self.provider.step.call_args.args[1][0]["content"])
        # A separate CLI process also invalidates the server's completed-turn cache.
        result = subprocess.run([sys.executable, "-m", "arvex", "history", "aras", "--clear"],
                                cwd=self.project, check=True, capture_output=True, text=True, timeout=5)
        self.assertIn("Saved memory is kept", result.stdout)
        self.assertEqual(self.client.chat("aras", "Keep this preference", message_id="same-id"), "After CLI clear.")
        result = subprocess.run([sys.executable, "-m", "arvex_clt", "history", "aras", "--clear"],
                                cwd=self.local, check=True, capture_output=True, text=True, timeout=5)
        self.assertIn("Saved memory is kept", result.stdout)
        self.assertEqual(self.client.history("aras"), [])

    def test_clear_history_rejects_pending_remote_tools(self):
        self.provider.step.return_value = {"status": "read", "text": "", "path": "notes.txt", "content": ""}
        response = self.client._request("/v1/client/agents/aras/chat", {
            "message": "Read", "message_id": "pending-clear", "file_access": "read", "terminal_access": False,
        })
        self.assertEqual(response["status"], "tool")
        turn = self.app.state.runtime.runtime(self.agent).client_turns["pending-clear"]
        try:
            with self.assertRaisesRegex(ClientError, "HTTP 409"):
                self.client.clear_history("aras")
        finally:
            turn.cancel()
            with self.assertRaisesRegex(ServerError, "cancelled"):
                turn.response()

    def test_tool_results_are_bound_to_the_turn_and_idempotent(self):
        self.provider.step.side_effect = [
            {"status": "read", "text": "", "path": "notes.txt", "content": ""},
            {"status": "final", "text": "Read it.", "path": "", "content": ""},
        ]
        response = self.client._request("/v1/client/agents/aras/chat", {
            "message": "Read notes", "message_id": "bound-result", "file_access": "read", "terminal_access": False,
        })
        path = f"/v1/client/agents/aras/turns/{response['turn_id']}/results"
        with self.assertRaisesRegex(ClientError, "409"):
            self.client._request(path, {"call_id": "0" * 32, "result": "wrong call"})
        payload = {"call_id": response["tool_call"]["id"], "result": "CLIENT notes"}
        final = self.client._request(path, payload)
        self.assertEqual(final["status"], "final")
        self.assertEqual(self.client._request(path, payload), final)
        with self.assertRaisesRegex(ClientError, "409"):
            self.client._request(path, {**payload, "result": "different"})
        self.assertEqual(self.provider.step.call_count, 2)

    def test_client_and_agent_permissions_are_both_required(self):
        update_configuration(self.agent, tools=["filesystem"], file_access="read")
        self.provider.step.side_effect = [
            {"status": "create", "text": "", "path": "blocked.txt", "content": "blocked"},
            {"status": "final", "text": "No permission.", "path": "", "content": ""},
        ]
        self.assertEqual(self.client.chat("aras", "Try writing"), "No permission.")
        self.assertFalse((self.local / "blocked.txt").exists())
        self.assertNotIn("execute", self.provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"])
        self.assertIn("disabled", str(self.provider.step.call_args.args[1]))
        with self.assertRaises(ArvexError):
            self.client.tools.execute("read", "../server/notes.txt")
        self.client.tools.terminal_access = False
        with self.assertRaises(ArvexError):
            self.client.tools.execute("execute", ".", "touch denied")
        self.assertFalse((self.local / "denied").exists())

    def test_initialization_is_exactly_directory_local_and_client_cli_works(self):
        restored = Client.from_directory(self.local)
        self.assertEqual(restored.directory, self.local)
        self.assertEqual(restored.agents(), ["aras"])
        mode = stat.S_IMODE((self.local / ".arvexclient" / "config.json").stat().st_mode)
        self.assertEqual(mode, 0o600)
        child = self.local / "child"
        child.mkdir()
        with self.assertRaisesRegex(ClientError, "init"):
            Client.from_directory(child)
        result = subprocess.run([sys.executable, "-m", "arvex_clt", "agents"], cwd=self.local,
                                check=True, capture_output=True, text=True, timeout=3)
        self.assertEqual(result.stdout.strip(), "aras")
        result = subprocess.run([sys.executable, "-m", "arvex_clt", "create-agent", "illegal"], cwd=self.local,
                                capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 2)
        self.assertFalse((self.local / "agents" / "illegal").exists())

    def test_client_disconnect_releases_pending_turn_and_database(self):
        self.provider.step.return_value = {"status": "read", "text": "", "path": "notes.txt", "content": ""}
        response = self.client._request("/v1/client/agents/aras/chat", {
            "message": "Read", "message_id": "disconnect", "file_access": "read", "terminal_access": False,
        })
        self.assertEqual(response["status"], "tool")
        runtime = self.app.state.runtime.runtime(self.agent)
        turn = runtime.client_turns["disconnect"]
        turn.cancel()
        with self.assertRaisesRegex(ServerError, "cancelled"):
            turn.response()
        # A subsequent turn is no longer blocked by the abandoned transaction.
        self.provider.step.return_value = {"status": "final", "text": "Recovered.", "path": "", "content": ""}
        self.assertEqual(self.client.chat("aras", "Continue", message_id="after-disconnect"), "Recovered.")
        self.assertEqual(len(self.agent.history()), 2)

    def test_tools_are_discovered_without_exposing_server_configuration(self):
        manifest = self.client.agent_tools("aras")
        self.assertEqual(manifest["execution"], "client")
        self.assertEqual([tool["name"] for tool in manifest["tools"]], ["filesystem", "terminal"])
        self.assertIn("edit", manifest["tools"][0]["operations"])
        self.assertNotIn(str(self.project), str(manifest))
        self.assertNotIn("instructions", manifest)
        update_configuration(self.agent, tools=["filesystem"], file_access="read")
        manifest = self.client.agent_tools("aras")
        self.assertEqual(manifest["tools"][0]["operations"], ["list", "read", "read_range", "search"])
        legacy = self.client._request("/v1/client/agents/aras/tools")
        self.assertEqual(legacy["tools"][0]["operations"], ["list", "read"])
        self.assertFalse(manifest["terminal_access"])
        manifest["tools"][0]["executor"] = "download-and-execute"
        with patch.object(self.client, "_request", return_value=manifest):
            with self.assertRaisesRegex(ClientError, "unsupported tools"):
                self.client.chat("aras", "Try a tool")

    def test_remote_create_edit_delete_and_mkdir_use_only_client_files(self):
        (self.project / "target.txt").write_text("SERVER")
        self.provider.step.side_effect = [
            {"status": "create", "text": "", "path": "target.txt", "content": "original"},
            {"status": "edit", "text": "", "path": "target.txt", "content": "edited"},
            {"status": "delete", "text": "", "path": "target.txt", "content": ""},
            {"status": "mkdir", "text": "", "path": "child", "content": ""},
            {"status": "final", "text": "Done.", "path": "", "content": ""},
        ]
        with patch.object(ToolConnections, "execute", side_effect=AssertionError("Server execution")):
            self.assertEqual(self.client.chat("aras", "Create, edit, delete, and make a directory"), "Done.")
        self.assertFalse((self.local / "target.txt").exists())
        self.assertTrue((self.local / "child").is_dir())
        self.assertEqual((self.project / "target.txt").read_text(), "SERVER")
        self.assertFalse((self.project / "child").exists())
        self.assertEqual(self.approvals.call_count, 4)

    def test_default_client_fails_closed_without_a_user_approval_callback(self):
        client = Client(self.url, "client-token", self.local)
        (self.local / "target.txt").write_text("keep")
        self.provider.step.side_effect = [
            {"status": "edit", "text": "", "path": "target.txt", "content": "bad"},
            {"status": "execute", "text": "", "path": ".", "content": "touch blocked.txt"},
            {"status": "final", "text": "Approval needed.", "path": "", "content": ""},
        ]
        self.assertEqual(client.chat("aras", "Try writing"), "Approval needed.")
        self.assertEqual((self.local / "target.txt").read_text(), "keep")
        self.assertFalse((self.local / "blocked.txt").exists())
        self.assertIn("explicit confirmation", str(self.provider.step.call_args.args[1]))

    def test_always_mode_requires_both_sides_and_hazardous_commands_still_ask(self):
        self.client.tools.approval_mode = "always"
        self.approvals.return_value = False
        self.provider.step.side_effect = [
            {"status": "create", "text": "", "path": "blocked.txt", "content": "bad"},
            {"status": "final", "text": "Denied.", "path": "", "content": ""},
        ]
        self.client.chat("aras", "Create")
        self.assertFalse((self.local / "blocked.txt").exists())
        update_configuration(self.agent, approval_mode="always")
        self.approvals.reset_mock()
        self.provider.step.side_effect = [
            {"status": "create", "text": "", "path": "allowed.txt", "content": "allowed"},
            {"status": "execute", "text": "", "path": ".", "content": "rm allowed.txt"},
            {"status": "final", "text": "Kept it.", "path": "", "content": ""},
        ]
        self.client.chat("aras", "Create then remove")
        self.assertEqual((self.local / "allowed.txt").read_text(), "allowed")
        self.assertEqual(self.approvals.call_count, 1)
        self.assertIn("hazardous", self.approvals.call_args.args[0].warning)

    def test_each_outside_operation_has_its_own_approval(self):
        outside = self.root / "outside.txt"
        outside.write_text("outside")
        self.approvals.side_effect = [False, True, False, True]
        for approved in (False, True):
            if approved:
                self.assertEqual(self.client.tools.execute("read", "../outside.txt"), "outside")
            else:
                with self.assertRaises(ArvexError):
                    self.client.tools.execute("read", "../outside.txt")
        for approved in (False, True):
            if approved:
                self.client.tools.execute("edit", "../outside.txt", "approved")
            else:
                with self.assertRaises(ArvexError):
                    self.client.tools.execute("edit", "../outside.txt", "bad")
                self.assertEqual(outside.read_text(), "outside")
        self.assertEqual(outside.read_text(), "approved")
        self.assertEqual(self.approvals.call_count, 4)

    def test_browser_approvals_are_bound_to_the_message_and_apply_only_once(self):
        admin = Client(self.url, "admin-token", self.local)
        self.provider.step.side_effect = [
            {"status": "create", "text": "", "path": "approved.txt", "content": "approved"},
            {"status": "edit", "text": "", "path": "approved.txt", "content": "denied"},
            {"status": "execute", "text": "", "path": ".", "content": "touch blocked.txt"},
            {"status": "final", "text": "Reviewed.", "path": "", "content": ""},
        ]
        endpoint = "/v1/agents/aras"
        with ThreadPoolExecutor() as executor:
            future = executor.submit(admin._request, endpoint + "/chat", {
                "message": "Review these actions", "message_id": "browser-review",
            })
            seen = set()
            try:
                deadline = time.monotonic() + 20
                while not future.done() and time.monotonic() < deadline:
                    self.assertEqual(admin._request(endpoint + "/approvals?message_id=other")["approvals"], [])
                    for request in admin._request(endpoint + "/approvals?message_id=browser-review")["approvals"]:
                        if request["id"] in seen:
                            continue
                        seen.add(request["id"])
                        approval_path = endpoint + "/approvals/" + request["id"]
                        with self.assertRaisesRegex(ClientError, "409"):
                            admin._request(approval_path, {"message_id": "other", "approved": True})
                        with self.assertRaisesRegex(ClientError, "403"):
                            self.client._request(approval_path, {"message_id": "browser-review", "approved": True})
                        if "execute" in request["message"]:
                            self.assertIn("WARNING", request["message"])
                            self.assertIn("touch blocked.txt", request["message"])
                        admin._request(approval_path, {"message_id": "browser-review", "approved": len(seen) == 1})
                        with self.assertRaisesRegex(ClientError, "409"):
                            admin._request(approval_path, {"message_id": "browser-review", "approved": True})
                    time.sleep(0.01)
                self.assertTrue(future.done())
                self.assertEqual(future.result()["answer"], "Reviewed.")
            finally:
                if not future.done():
                    self.app.state.runtime.runtime(self.agent).cancel_client_turns()
        self.assertEqual(len(seen), 3)
        self.assertEqual((self.project / "approved.txt").read_text(), "approved")
        self.assertFalse((self.project / "blocked.txt").exists())
        self.assertFalse((self.local / "approved.txt").exists())


class ClientPermissionTests(unittest.TestCase):
    def test_outside_terminal_working_directory_requires_verification(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            project = root / "project"
            project.mkdir()
            approve = Mock(return_value=False)
            tools = LocalTools(project, confirm=approve)
            with self.assertRaisesRegex(ArvexError, "explicit confirmation"):
                tools.execute("execute", "..", "pwd")
            self.assertEqual(approve.call_args.args[0].path, root)
            approve.return_value = True
            self.assertEqual(tools.execute("execute", "..", "pwd")["output"].strip(), str(root))

    def test_hazardous_or_unverifiable_commands_require_review_even_in_always_mode(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            victim = root / "victim.txt"
            victim.write_text("keep")
            tools = LocalTools(root, approval_mode="always")
            for command in ("rm victim.txt", "echo $(touch escaped)", "echo ok; touch escaped",
                            "python -c 'open(\"escaped\", \"w\")'", "echo ok > escaped", "pwd\ntouch escaped"):
                with self.subTest(command=command), self.assertRaisesRegex(ArvexError, "hazardous"):
                    tools.execute("execute", ".", command)
            self.assertTrue(victim.exists())
            self.assertFalse((root / "escaped").exists())
            self.assertIsNone(command_warning("printf 'safe output'"))
            self.assertEqual(tools.execute("execute", ".", "printf 'safe output'")["output"], "safe output")
            approvals = Mock(return_value=True)
            tools.confirm = approvals
            tools.execute("execute", ".", "rm victim.txt")
            self.assertFalse(victim.exists())
            self.assertIn("rm victim.txt", approvals.call_args.args[0].message)


if __name__ == "__main__":
    unittest.main()
