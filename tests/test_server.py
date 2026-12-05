from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from arvex.ai import create_agent, load_agent
from arvex.ai.cli import main
from arvex.ai.configuration import update_configuration
from arvex.ai.server import AgentRuntime
from arvex.ai.tools.mcp_client import FileMCPClient


class ServerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.agent = create_agent("aras", self.project, config_dir=self.project / "config")
        self.opener = build_opener(ProxyHandler({}))
        self.addCleanup(self.stop_if_running)

    def cli(self, *args, check=True):
        return subprocess.run([sys.executable, "-m", "arvex.ai", "server", *args],
                              cwd=self.project, capture_output=True, text=True, timeout=40, check=check)

    def stop_if_running(self):
        self.cli("stop", check=False)

    def start(self, *args):
        result = self.cli("start", "--port", "0", "--demo", *args)
        self.state = json.loads((self.project / ".arvex-server" / "server.json").read_text())
        self.token = (self.project / ".arvex-server" / "token").read_text().strip()
        self.base = f"http://127.0.0.1:{self.state['port']}"
        return result

    def request(self, path, body=None, *, auth=True, method=None, raw=None):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = "Bearer " + self.token
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
        request = Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=10) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_background_server_network_api_and_project_scope(self):
        nested = self.project / "nested"
        nested.mkdir()
        create_agent("elsewhere", nested, config_dir=self.project / "config")
        result = self.start()
        self.assertIn("started in the background", result.stdout)
        self.assertIn("API token:", result.stdout)
        self.assertEqual(self.state["host"], "0.0.0.0")
        self.assertEqual(self.request("/health")[1]["project"], str(self.project))
        self.assertEqual(self.request("/v1/agents"), (200, {"agents": ["aras"]}))
        self.assertEqual(self.request("/v1/agents/elsewhere/config")[0], 404)
        self.assertEqual(self.request("/v1/agents/aras")[1]["name"], "aras")
        self.assertEqual(self.request("/v1/agents/aras/config")[1]["tools"], [])
        status, schema = self.request("/openapi.json", auth=False)
        self.assertEqual(status, 200)
        self.assertIn("/v1/agents/{name}/chat", schema["paths"])
        self.assertIn("HTTPBearer", schema["components"]["securitySchemes"])
        self.assertFalse(schema["components"]["schemas"]["ChatRequest"]["additionalProperties"])
        with self.opener.open(self.base + "/docs", timeout=10) as response:
            self.assertIn(b"swagger-ui", response.read())
        body = {"message": "Hello from another computer.", "message_id": "request-1"}
        status, response = self.request("/v1/agents/aras/chat", body)
        self.assertEqual(status, 200)
        self.assertEqual(response["answer"], "Offline demo: Hello from another computer.")
        self.assertEqual(self.request("/v1/agents/aras/chat", body), (status, response))
        self.assertEqual(self.request("/v1/agents/aras/history")[1]["messages"], load_agent("aras", self.project).history())
        self.assertEqual(len(self.agent.history()), 2)
        self.assertIn("is running", self.cli("status").stdout)
        duplicate = self.cli("start", "--demo", check=False)
        self.assertEqual(duplicate.returncode, 1)
        self.assertIn("already running", duplicate.stderr)
        self.assertIn("stopped", self.cli("stop").stdout)
        self.assertIn("not running", self.cli("status").stdout)
        with self.assertRaises((URLError, OSError)):
            self.opener.open(self.base + "/health", timeout=1)
        # A stopped project can start again; its token and agent memory persist.
        previous_token = self.token
        self.start("--host", "127.0.0.1")
        self.assertEqual(self.token, previous_token)
        self.assertEqual(len(self.request("/v1/agents/aras/history")[1]["messages"]), 2)

    def test_authentication_validation_and_no_request_control_of_demo_mode(self):
        self.start("--host", "127.0.0.1")
        self.assertEqual(self.request("/health", auth=False)[0], 401)
        self.assertEqual(self.request("/v1/agents/aras/chat", {"message": "denied"}, auth=False)[0], 401)
        for body in ({}, {"message": ""}, {"message": []}, {"message": "hi", "message_id": 1},
                     {"message": "hi", "demo": False}, {"message": "hi", "config_dir": "/tmp"}):
            with self.subTest(body=body):
                self.assertEqual(self.request("/v1/agents/aras/chat", body)[0], 400)
        self.assertEqual(self.request("/v1/agents/aras/chat", raw=b"{invalid")[0], 400)
        self.assertEqual(self.request("/v1/agents/aras/chat", raw=b"[]")[0], 400)
        self.assertEqual(self.request("/v1/agents/aras/chat", raw=b"x" * 64_001)[0], 400)
        self.assertEqual(self.request("/missing")[0], 404)
        self.assertEqual(self.request("/v1/agents/%2E%2E/config")[0], 400)
        self.assertEqual(self.request("/_shutdown", method="POST")[0], 409)
        self.assertEqual(self.request("/health")[0], 200)
        self.assertEqual(self.agent.history(), [])

    def test_concurrent_turns_and_new_agents_are_available_without_restart(self):
        self.start("--host", "127.0.0.1")
        create_agent("second", self.project, config_dir=self.project / "config")
        self.assertEqual(self.request("/v1/agents")[1]["agents"], ["aras", "second"])
        with ThreadPoolExecutor(max_workers=3) as executor:
            replies = list(executor.map(lambda value: self.request("/v1/agents/aras/chat", {"message": value}),
                                        ["first", "second", "third"]))
        self.assertTrue(all(status == 200 for status, _ in replies))
        self.assertEqual(len(self.agent.history()), 6)
        self.assertEqual(self.request("/v1/agents/second/chat", {"message": "Hello"})[0], 200)

    def test_startup_failure_is_reported_without_leaving_a_worker(self):
        with socket.socket() as occupied:
            occupied.bind(("127.0.0.1", 0))
            occupied.listen()
            result = self.cli("start", "--host", "127.0.0.1", "--port", str(occupied.getsockname()[1]), check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not start", result.stderr)
        self.assertIn("not running", self.cli("status").stdout)
        self.assertFalse((self.project / ".arvex-server" / "server.json").exists())

    def test_runtime_keeps_mcp_session_and_reloads_config(self):
        update_configuration(self.agent, tools=["filesystem", "terminal"])
        (self.project / "notes.txt").write_text("hello", encoding="utf-8")
        provider = Mock()
        provider.step.side_effect = [
            {"status": "read", "text": "", "path": "notes.txt", "content": ""},
            {"status": "final", "text": "one", "path": "", "content": ""},
            {"status": "execute", "text": "", "path": ".", "content": "printf hello"},
            {"status": "final", "text": "two", "path": "", "content": ""},
            {"status": "final", "text": "three", "path": "", "content": ""},
        ]
        runtime = AgentRuntime(self.project, "aras", demo=False)
        self.addCleanup(runtime.close)
        with patch.object(type(self.agent), "_provider", return_value=provider), \
                patch.object(FileMCPClient, "_start", autospec=True, side_effect=FileMCPClient._start) as start:
            runtime.initialize()
            self.assertEqual(start.call_count, 2)
            self.assertEqual(runtime.message("one", None), "one")
            self.assertIn("hello", provider.step.call_args.args[1][-1]["content"])
            self.assertEqual(runtime.message("two", None), "two")
            self.assertIn("hello", provider.step.call_args.args[1][-1]["content"])
            self.assertEqual(start.call_count, 2)
            updated = update_configuration(self.agent, instructions="New instructions")
            self.assertEqual(runtime.message("three", None), "three")
            self.assertEqual(start.call_count, 4)
            self.assertEqual(runtime.settings["instructions"], updated.instructions)

    def test_cli_wires_start_and_stop_to_current_project(self):
        with patch("arvex.ai.server.start_server") as start, patch("arvex.ai.server.stop_server") as stop, \
                patch("sys.stdout", new_callable=io.StringIO):
            self.assertEqual(main(["server", "start", "--port", "9000", "--demo"]), 0)
            start.assert_called_once_with(host="0.0.0.0", port=9000, demo=True)
            self.assertEqual(main(["server", "stop"]), 0)
            stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
