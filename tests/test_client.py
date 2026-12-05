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

from arvex import ArvexError as ServerError, create_agent
from arvex.ai.configuration import update_configuration
from arvex.ai.server import create_app
from arvex.ai.tools.mcp_client import ToolConnections
try:
    from arvexclient import ArvexError, Client, ClientError, initialize
except ModuleNotFoundError as error:
    if error.name != "arvexclient":
        raise
    raise unittest.SkipTest("Install the separate arvexclient project to run cross-package integration tests.") from None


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
        self.app = create_app(self.project, "admin-token", "instance", client_token="client-token")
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
        self.client = initialize(self.url, "client-token", self.local, file_access="write", terminal_access=True)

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
        result = subprocess.run([sys.executable, "-m", "arvexclient", "agents"], cwd=self.local,
                                check=True, capture_output=True, text=True, timeout=3)
        self.assertEqual(result.stdout.strip(), "aras")
        result = subprocess.run([sys.executable, "-m", "arvexclient", "create-agent", "illegal"], cwd=self.local,
                                capture_output=True, text=True, timeout=3)
        self.assertEqual(result.returncode, 2)
        self.assertFalse((self.local / ".illegal").exists())

    def test_client_disconnect_releases_pending_turn_and_database(self):
        self.provider.step.return_value = {"status": "read", "text": "", "path": "notes.txt", "content": ""}
        response = self.client._request("/v1/client/agents/aras/chat", {
            "message": "Read", "message_id": "disconnect", "file_access": "read", "terminal_access": False,
        })
        self.assertEqual(response["status"], "tool")
        runtime = self.app.state.runtime.runtime("aras")
        turn = runtime.client_turns["disconnect"]
        turn.cancel()
        with self.assertRaisesRegex(ServerError, "cancelled"):
            turn.response()
        # A subsequent turn is no longer blocked by the abandoned transaction.
        self.provider.step.return_value = {"status": "final", "text": "Recovered.", "path": "", "content": ""}
        self.assertEqual(self.client.chat("aras", "Continue", message_id="after-disconnect"), "Recovered.")
        self.assertEqual(len(self.agent.history()), 2)


if __name__ == "__main__":
    unittest.main()
