from concurrent.futures import ThreadPoolExecutor
import errno
import json
from pathlib import Path
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from arvex_clt import ArvexError as ClientArvexError, Client
from arvex_server import ArvexError, create_agent, load_agent
from arvex_server.configuration import update_configuration
from arvex_server.server import AgentRuntime, project_client
from arvex_server.tools.mcp_client import MCPConnection


class ServerTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.agent = create_agent("aras", self.project, config_dir=self.project / "config", file_access="none")
        self.opener = build_opener(ProxyHandler({}))

    def cli(self, *args, check=True):
        return subprocess.run([sys.executable, "-m", "arvex", *args],
                              cwd=self.project, capture_output=True, text=True, timeout=40, check=check)

    def interrupt(self, process):
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                self.fail("Arvex did not exit after Ctrl+C.")
        return process.communicate(timeout=1)

    def start(self, *args, gui=False):
        folder = ".arvex-gui" if gui else ".arvex-server"
        state_path = self.project / folder / "server.json"
        process = subprocess.Popen([sys.executable, str(Path(__file__).with_name("cli_fixture.py")), *args],
                                   cwd=self.project, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.interrupt, process)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and process.poll() is None:
            if state_path.exists():
                self.state = json.loads(state_path.read_text())
                self.token = (state_path.parent / "token").read_text().strip()
                self.base = f"http://127.0.0.1:{self.state['port']}"
                try:
                    if self.request("/health")[0] == 200:
                        return process
                except URLError:
                    pass
            time.sleep(0.05)
        stdout, stderr = self.interrupt(process)
        self.fail(f"Arvex did not start. {stdout}{stderr}")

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

    def test_terminal_session_serves_network_api_and_stops_on_interrupt(self):
        nested = self.project / "nested"
        nested.mkdir()
        create_agent("elsewhere", nested, config_dir=self.project / "config")
        process = self.start("--server", "--port", "0")
        self.assertEqual(self.state["host"], "0.0.0.0")
        self.assertEqual(self.request("/health")[1]["project"], str(self.project))
        self.assertEqual(self.request("/v1/agents"), (200, {"agents": ["aras"]}))
        self.assertEqual(self.request("/v1/agents/elsewhere/config")[0], 404)
        self.assertEqual(self.request("/v1/agents/aras")[1]["name"], "aras")
        self.assertEqual(self.request("/v1/agents/aras/config")[1]["tools"], [])
        local_client = project_client(self.project, protected_directory=self.agent.config_dir)
        self.assertEqual(local_client.agents(), ["aras"])
        self.agent.config_dir.mkdir(exist_ok=True)
        secret = self.agent.config_dir / "private.txt"
        secret.write_text("private server configuration", encoding="utf-8")
        with self.assertRaisesRegex(ClientArvexError, "private Arvex state"):
            local_client.tools.execute("read", str(secret))
        with self.assertRaises(ClientArvexError):
            local_client.tools.execute("read", "agents/aras/instruction.md")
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
        duplicate = self.cli("--server", check=False)
        self.assertEqual(duplicate.returncode, 1)
        self.assertIn("already running", duplicate.stderr)
        stdout, stderr = self.interrupt(process)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("Chat with aras", stdout)
        self.assertIn("Client API token:", stdout)
        self.assertFalse((self.project / ".arvex-server" / "server.json").exists())
        with self.assertRaises((URLError, OSError)):
            self.opener.open(self.base + "/health", timeout=1)
        # A stopped project can start again; its token and agent memory persist.
        previous_token = self.token
        self.start("--server", "--host", "127.0.0.1", "--port", "0")
        self.assertEqual(self.token, previous_token)
        self.assertEqual(len(self.request("/v1/agents/aras/history")[1]["messages"]), 2)

    def test_authentication_validation_and_no_request_control_of_demo_mode(self):
        self.start("--server", "--host", "127.0.0.1", "--port", "0")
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
        self.start("--server", "--host", "127.0.0.1", "--port", "0")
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
            result = self.cli("--server", "--host", "127.0.0.1", "--port", str(occupied.getsockname()[1]),
                              check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not start", result.stderr)
        self.assertFalse((self.project / ".arvex-server" / "server.json").exists())

    def test_api_uses_next_port_when_default_is_busy_and_manages_agents(self):
        with socket.socket() as occupied:
            # Match bind_listener so an old connection in TIME_WAIT does
            # not masquerade as an active listener occupying this port.
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                occupied.bind(("127.0.0.1", 8000))
                occupied.listen()
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
            process = self.start("--server", "--host", "127.0.0.1")
        self.assertGreater(self.state["port"], 8000)
        self.assertEqual(self.request("/v1/agents"), (200, {"agents": ["aras"]}))
        self.agent.chat("Before rename", demo=True)
        path = "/v1/agents/aras/config"
        changes = {"name": "renamed", "instructions": "Browser guidance."}
        self.assertEqual(self.request(path, changes, method="PATCH", auth=False)[0], 401)
        status, config = self.request(path, changes, method="PATCH")
        self.assertEqual(status, 200)
        self.assertEqual(config["instructions"], "Browser guidance.")
        self.assertEqual(self.request("/v1/agents/renamed/history")[1]["messages"][0]["content"], "Before rename")
        client = Client(self.base, (self.project / ".arvex-server" / "client-token").read_text(), self.project)
        self.assertEqual(client.chat("renamed", "Remote message"), "Offline demo: Remote message")
        self.assertEqual(project_client(self.project).history("renamed"), client.history("renamed"))
        stdout, stderr = self.interrupt(process)
        self.assertEqual(process.returncode, 0, stderr)
        self.assertIn("Client API token:", stdout)
        self.assertFalse((self.project / ".arvex-server" / "server.json").exists())
        with self.assertRaises((URLError, OSError)):
            self.opener.open(self.base + "/health", timeout=1)

    def test_gui_is_local_by_default_and_omits_client_api(self):
        process = subprocess.Popen([sys.executable, "-u", "-m", "arvex", "gui", "--demo", "--no-browser", "--port", "0"],
                                   cwd=self.project, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.interrupt, process)
        output = [process.stdout.readline(), process.stdout.readline()]
        self.base, _, self.token = output[1].removeprefix("Workbench: ").strip().partition("/#token=")
        self.assertRegex(self.base, r"^http://127\.0\.0\.1:\d+$")
        with self.opener.open(self.base) as response:
            self.assertIn(b"Arvex Workbench", response.read())
        self.assertEqual(self.request("/v1/agents", auth=False)[0], 401)
        status, response = self.request("/v1/agents/aras/chat", {"message": "Local GUI"})
        self.assertEqual((status, response["answer"]), (200, "Offline demo: Local GUI"))
        self.assertEqual(self.request("/v1/client/agents")[0], 404)
        self.assertEqual(self.request("/openapi.json")[0], 404)
        self.assertFalse((self.project / ".arvex-server" / "client-token").exists())
        with self.assertRaisesRegex(ArvexError, "--server"):
            project_client(self.project)
        self.interrupt(process)
        self.assertEqual(process.returncode, 0)
        result = self.cli("gui", "--server", check=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn("The canvas is local", result.stderr)

    def test_host_option_requires_server_mode(self):
        for command in ((), ("gui",)):
            with self.subTest(command=command):
                result = self.cli(*command, "--host", "0.0.0.0", check=False)
                self.assertEqual(result.returncode, 2)
                self.assertIn("--host requires --server", result.stderr)

    def test_runtime_uses_local_plugins_without_mcp_and_reloads_config(self):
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
        runtime = AgentRuntime(self.agent, demo=False)
        self.addCleanup(runtime.close)
        with patch.object(type(self.agent), "_provider", return_value=provider), \
                patch.object(MCPConnection, "start") as start:
            runtime.initialize()
            self.assertEqual(start.call_count, 0)
            self.assertEqual(runtime.message("one", None), "one")
            self.assertIn("hello", provider.step.call_args.args[1][-1]["content"])
            self.assertEqual(runtime.message("two", None), "two")
            self.assertIn("hello", provider.step.call_args.args[1][-1]["content"])
            self.assertEqual(start.call_count, 0)
            updated = update_configuration(self.agent, instructions="New instructions")
            self.assertEqual(runtime.message("three", None), "three")
            self.assertEqual(start.call_count, 0)
            self.assertEqual(runtime.settings["instructions"], updated.instructions)

    def test_demo_flag_is_rejected(self):
        for args in (("--demo",), ("gui", "--demo", "--server")):
            self.assertEqual(self.cli(*args, check=False).returncode, 2)

    def test_removed_command_names_are_rejected(self):
        for command in ("configure", "start", "stop", "gui-stop", "mcp"):
            with self.subTest(command=command):
                result = self.cli(command, check=False)
                self.assertEqual(result.returncode, 2)
                self.assertIn("invalid choice", result.stderr)


if __name__ == "__main__":
    unittest.main()
