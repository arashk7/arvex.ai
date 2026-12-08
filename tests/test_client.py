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
        self.assertEqual(manifest["tools"][0]["operations"], ["list", "read"])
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
