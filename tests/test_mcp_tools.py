import asyncio
from contextlib import closing
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from arvex_server import ArvexError, create_agent
from arvex_server.configuration import configuration, update_configuration
from arvex_server.tools.mcp_client import FileMCPClient, TerminalMCPClient, ToolConnections
from arvex_server.tools.terminal_mcp import OUTPUT_LIMIT, run_command


class MCPToolTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.agent = create_agent("aras", self.project, config_dir=self.project / "config")

    def test_config_lists_connected_servers_commands_and_permissions(self):
        self.agent = update_configuration(self.agent, tools=["filesystem", "terminal"])
        data = configuration(self.agent)
        self.assertEqual(data["tools"], ["filesystem", "terminal"])
        self.assertEqual(data["mcp_servers"]["terminal"]["tools"], ["run_command"])
        self.assertEqual(data["mcp_servers"]["filesystem"]["tools"], ["list_directory", "read_file"])
        self.assertEqual(data["mcp_servers"]["terminal"]["cwd"], str(self.project))
        self.agent = update_configuration(self.agent, file_access="write")
        self.assertIn("write_file", configuration(self.agent)["mcp_servers"]["filesystem"]["tools"])
        with self.assertRaisesRegex(ArvexError, "conflicts"):
            update_configuration(self.agent, tools=["terminal"], file_access="read")
        self.agent = update_configuration(self.agent, tools=[])
        self.assertEqual(configuration(self.agent)["mcp_servers"], {})

    def test_session_initializes_both_servers_before_any_turn_and_reuses_them(self):
        self.agent = update_configuration(self.agent, tools=["filesystem", "terminal"])
        (self.project / "notes.txt").write_text("hello", encoding="utf-8")
        with patch.object(FileMCPClient, "_start", autospec=True, side_effect=FileMCPClient._start) as start:
            with self.agent.chat_session():
                self.assertEqual(start.call_count, 2)
        with closing(ToolConnections(self.agent)) as tools:
            tools.start()
            self.assertEqual(tools.execute("read", "notes.txt", ""), "hello")
            update_configuration(self.agent, file_access="write")
            scratch_file = "agents/aras/.cache/result.txt"
            self.assertEqual(tools.execute("create", scratch_file, "scratch"), "File created.")
            self.assertEqual(tools.execute("read", scratch_file, ""), "scratch")
            with self.assertRaisesRegex(ArvexError, "private Arvex state"):
                tools.execute("read", "agents/aras/instruction.md", "")
            result = tools.execute("execute", ".", "printf 'terminal ready'")
            self.assertEqual(result["output"], "terminal ready")
            self.assertEqual(result["exit_code"], 0)
            update_configuration(self.agent, tools=[])
            with self.assertRaisesRegex(ArvexError, "disabled"):
                tools.execute("execute", ".", "echo denied")

    def test_chat_routes_terminal_steps_and_returns_output_to_model(self):
        self.agent = update_configuration(self.agent, tools=["terminal"])
        provider = Mock()
        provider.step.side_effect = [
            {"status": "execute", "text": "", "path": ".", "content": "printf 'tool output'"},
            {"status": "final", "text": "Done.", "path": "", "content": ""},
        ]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("Run the command."), "Done.")
        self.assertIn("tool output", provider.step.call_args.args[1][-1]["content"])
        self.assertIn("execute", provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"])
        self.assertNotIn("read", provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"])

    def test_terminal_server_reloads_permission_on_every_request(self):
        self.agent = update_configuration(self.agent, tools=["terminal"])
        client = TerminalMCPClient(self.agent)
        self.addCleanup(client.close)
        client.start()
        update_configuration(self.agent, tools=[])
        with self.assertRaisesRegex(ArvexError, "disabled"):
            client.execute("execute", ".", "touch should-not-exist")
        self.assertFalse((self.project / "should-not-exist").exists())

    def test_terminal_timeout_output_limit_exit_code_and_working_directory(self):
        nested = self.project / "nested"
        nested.mkdir()
        result = run_command(self.project, "pwd; printf failure >&2; exit 7", "nested")
        self.assertEqual(result["exit_code"], 7)
        self.assertIn(str(nested), result["output"])
        self.assertIn("failure", result["output"])
        result = run_command(self.project, "sleep 10", timeout=0.1)
        self.assertTrue(result["timed_out"])
        result = run_command(self.project, "yes x | head -c 20000")
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["output"]), OUTPUT_LIMIT)
        with self.assertRaisesRegex(ArvexError, "inside the project"):
            run_command(self.project, "pwd", "..")
        for timeout in (0, 121, float("nan"), float("inf")):
            with self.assertRaises(ArvexError):
                run_command(self.project, "pwd", timeout=timeout)

    def test_standalone_servers_work_without_an_agent_or_arvex_cli(self):
        (self.project / "notes.txt").write_text("standalone", encoding="utf-8")

        async def check():
            for name, tool, arguments in (
                ("filesystem", "read_file", {"path": "notes.txt"}),
                ("terminal", "run_command", {"command": "printf standalone"}),
            ):
                server = StdioServerParameters(command=sys.executable,
                    args=["-P", "-m", f"arvex_server.tools.{name}_mcp", "--project", str(self.project)])
                async with Client(server, mode="legacy", read_timeout_seconds=10) as client:
                    listing = await client.list_tools()
                    self.assertIn(tool, [entry.name for entry in listing.tools])
                    reply = await client.call_tool(tool, arguments)
                    self.assertFalse(reply.is_error)
                    result = reply.structured_content["result"]
                    self.assertEqual(result if name == "filesystem" else result["output"], "standalone")
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
