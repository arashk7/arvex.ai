from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import RLock
import unittest
from unittest.mock import Mock, patch

from arvex_clt import Client
from arvex_clt.sandbox import SandboxConfig, ToolExecutor
from arvex_server import ArvexError, create_agent, load_agent
from arvex_server.configuration import update_configuration
from arvex_server.tools.mcp_client import ToolConnections
from arvex_server.turn_safety import TurnSafety


def step(status, path="", content="", text=""):
    return {"status": status, "path": path, "content": content, "text": text}


class LoopSafetyTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.agent = create_agent("audit", self.project, config_dir=self.project / "config")
        self.agent = update_configuration(self.agent, subagents_enabled=False, planning_enabled=False)

    def test_cancellation_after_inference_never_commits_an_answer(self):
        for enabled in (False, True):
            self.agent = update_configuration(self.agent, subagents_enabled=enabled)
            with self.subTest(delegation=enabled), closing(ToolConnections(self.agent)) as files:
                provider = Mock(model="fixture", last_usage={})
                def cancel(*args, **kwargs):
                    files.cancelled = True
                    return step("final", text="Must not be committed")
                provider.step.side_effect = cancel
                with patch.object(type(self.agent), "_provider", return_value=provider), self.assertRaisesRegex(ArvexError, "cancelled"):
                    self.agent._chat("Cancel this turn", demo=False, files=files)
                self.assertEqual(self.agent.history(), [])

    def test_cancelled_turn_does_not_make_another_model_request(self):
        with closing(ToolConnections(self.agent)) as files:
            files.cancelled = True
            with patch.object(type(self.agent), "_provider") as provider, self.assertRaisesRegex(ArvexError, "cancelled"):
                self.agent._chat("Already cancelled", demo=False, files=files)
            provider.assert_not_called()

    def test_deadline_is_enforced_without_planning_or_delegation(self):
        provider = Mock(model="fixture", last_usage={})
        with patch("arvex_server.turn_safety.time.monotonic", return_value=100) as now:
            def finish_late(*args, **kwargs):
                now.return_value = 341
                return step("final", text="Too late")
            provider.step.side_effect = finish_late
            with closing(ToolConnections(self.agent)) as files, \
                    patch.object(type(self.agent), "_provider", return_value=provider), self.assertRaisesRegex(ArvexError, "time limit"):
                self.agent._chat("Answer", demo=False, files=files)
        self.assertEqual(self.agent.history(), [])

    def test_cancellation_during_checkpoint_rolls_back_the_transcript(self):
        provider = Mock(model="fixture", last_usage={}, step=Mock(return_value=step("final", text="Done")))
        with closing(ToolConnections(self.agent)) as files:
            with patch.object(files, "checkpoint", side_effect=lambda: setattr(files, "cancelled", True)), \
                    patch.object(type(self.agent), "_provider", return_value=provider), self.assertRaisesRegex(ArvexError, "cancelled"):
                self.agent._chat("Do work", demo=False, files=files, message_id="checkpoint")
        self.assertEqual(self.agent.history(), [])

    def test_permissions_are_rechecked_after_file_approval(self):
        def approve(request):
            update_configuration(self.agent, file_access="none")
            return True
        with closing(ToolConnections(self.agent, approve)) as files, self.assertRaisesRegex(ArvexError, "permissions changed"):
            files.execute("create", "revoked.txt", "Must not be written")
        self.assertFalse((self.project / "revoked.txt").exists())

    def test_cancellation_during_approval_prevents_the_write(self):
        with closing(ToolConnections(self.agent)) as files:
            def approve(request):
                files.cancelled = True
                return True
            files.plugins.tools.confirm = approve
            with self.assertRaisesRegex(ArvexError, "cancelled"):
                files.execute("create", "cancelled.txt", "Must not be written")
        self.assertFalse((self.project / "cancelled.txt").exists())

    def test_terminal_permissions_are_rechecked_before_starting_a_process(self):
        self.agent = update_configuration(self.agent, tools=["terminal"])
        def approve(request):
            update_configuration(self.agent, tools=[])
            return True
        with closing(ToolConnections(self.agent, approve)) as files, patch("arvex_clt.tools.terminal.run_process") as process:
            with self.assertRaisesRegex(ArvexError, "permissions changed"):
                files.execute("execute", ".", "echo test")
            process.assert_not_called()

    def test_mcp_revocation_and_cancellation_during_approval_prevent_execution(self):
        for cancelled in (False, True):
            config = {"command": "fixture"}
            self.agent = update_configuration(self.agent, mcp_servers={"service": config})
            with self.subTest(cancelled=cancelled), closing(ToolConnections(self.agent)) as files:
                client = Mock(config=config, tools={"tool": {"inputSchema": {"type": "object"}}})
                files.clients["service"] = client
                def approve(request):
                    if cancelled:
                        files.cancelled = True
                    else:
                        update_configuration(self.agent, mcp_servers={})
                    return True
                files.confirm = approve
                with self.assertRaises(ArvexError):
                    files.call_mcp("service/tool", "{}")
                client.call.assert_not_called()

    def test_sandbox_rechecks_after_authorization_and_startup(self):
        for boundary in ("authorize", "ensure"):
            with self.subTest(boundary=boundary):
                executor = ToolExecutor.__new__(ToolExecutor)
                executor.config = SandboxConfig(enabled=True)
                executor.permissions = Mock()
                executor.permissions.authorize.return_value = {"operation": "create"}
                executor.manager = Mock(lock=RLock(), closed=False, id="fixture")
                revoked = False
                def revoke(*args, **kwargs):
                    nonlocal revoked
                    revoked = True
                    return {"operation": "create"}
                def check():
                    if revoked:
                        raise ArvexError("permissions changed")
                if boundary == "authorize":
                    executor.permissions.authorize.side_effect = revoke
                else:
                    executor.manager.ensure.side_effect = revoke
                result = executor.execute("create", "test.txt", "test", check=check)
                self.assertFalse(result["ok"])
                executor.manager.backend.execute.assert_not_called()

    def test_client_rechecks_server_permissions_after_local_approval(self):
        manifest = {"protocol_version": 1, "execution": "client", "file_access": "write", "terminal_access": False,
                    "approval_mode": "ask", "internet_access": False,
                    "tools": [{"name": "filesystem", "operations": ["create"]}]}
        current = dict(manifest)
        def approve(request):
            current["file_access"] = "none"
            return True
        client = Client("https://example.test", "fixture", self.project, confirm_tool_access=approve)
        self.addCleanup(client.tools.close)
        call = {"id": "b" * 32, "operation": "create", "path": "client.txt", "content": "Denied", "approval_mode": "ask"}
        client.agent_tools = Mock(side_effect=lambda *a: dict(current))
        client._request = Mock(side_effect=[{"turn_id": "a" * 32, "status": "tool", "tool_call": call},
                                           {"turn_id": "a" * 32, "status": "final", "answer": "Denied"}])
        self.assertEqual(client.chat("audit", "Create"), "Denied")
        self.assertFalse((self.project / "client.txt").exists())
        self.assertIn("permissions changed", client._request.call_args.args[1]["error"])

    def test_failed_turn_retry_does_not_repeat_a_successful_write_after_reload(self):
        provider = Mock(model="fixture", last_usage={})
        provider.step.side_effect = [step("create", "once.txt", "Written once"), ArvexError("Model unavailable")]
        with patch.object(type(self.agent), "_provider", return_value=provider), closing(ToolConnections(self.agent, lambda r: True)) as files:
            with self.assertRaisesRegex(ArvexError, "Model unavailable"):
                self.agent._chat("Create once", demo=False, files=files, message_id="once")
        self.assertEqual((self.project / "once.txt").read_text(), "Written once")
        self.assertEqual(self.agent.history(), [])
        agent = load_agent("audit", self.project)
        with patch.object(type(agent), "_provider") as retry, closing(ToolConnections(agent, lambda r: True)) as files:
            for message in ("Create once", "Different payload"):
                with self.subTest(message=message), self.assertRaisesRegex(ArvexError, "automatic replay was blocked"):
                    agent._chat(message, demo=False, files=files, message_id="once")
            retry.assert_not_called()

    def test_unknown_tool_outcome_blocks_retry(self):
        provider = Mock(model="fixture", last_usage={}, step=Mock(return_value=step("create", "unknown.txt", "content")))
        with patch.object(type(self.agent), "_provider", return_value=provider), closing(ToolConnections(self.agent)) as files:
            with patch.object(files, "execute", side_effect=OSError("Connection lost")), self.assertRaises(OSError):
                self.agent._chat("Create", demo=False, files=files, message_id="unknown")
            with self.assertRaisesRegex(ArvexError, "automatic replay was blocked"):
                self.agent._chat("Create", demo=False, files=files, message_id="unknown")
        self.assertEqual(provider.step.call_count, 1)

    def test_crash_between_recording_and_dispatch_is_conservatively_blocked(self):
        with closing(ToolConnections(self.agent)) as files:
            safety = TurnSafety(self.agent, files, "crashed", "Create")
            safety.before_action("create", "test.txt", "test")
            with self.assertRaisesRegex(ArvexError, "automatic replay was blocked"):
                TurnSafety(load_agent("audit", self.project), files, "crashed", "Create")

    def test_read_only_turn_cannot_complete_another_attempts_action_record(self):
        with closing(ToolConnections(self.agent)) as files:
            old = TurnSafety(self.agent, files, "same", "Request")
            active = TurnSafety(self.agent, files, "same", "Request")
            active.before_action("create", "test.txt", "test")
            old.complete()
            with self.assertRaisesRegex(ArvexError, "automatic replay was blocked"):
                TurnSafety(self.agent, files, "same", "Request")

    def test_successful_turn_returns_saved_answer_without_repeating_the_action(self):
        provider = Mock(model="fixture", last_usage={})
        provider.step.side_effect = [step("create", "success.txt", "once"), step("final", text="Done")]
        with patch.object(type(self.agent), "_provider", return_value=provider), closing(ToolConnections(self.agent, lambda r: True)) as files:
            for _ in range(2):
                self.assertEqual(self.agent._chat("Create once", demo=False, files=files, message_id="success"), "Done")
        self.assertEqual(provider.step.call_count, 2)

    def test_failure_before_any_action_allows_a_safe_retry(self):
        provider = Mock(model="fixture", last_usage={})
        provider.step.side_effect = [ArvexError("Model unavailable"), step("final", text="Recovered")]
        with patch.object(type(self.agent), "_provider", return_value=provider), closing(ToolConnections(self.agent)) as files:
            with self.assertRaisesRegex(ArvexError, "Model unavailable"):
                self.agent._chat("Answer", demo=False, files=files, message_id="safe")
            self.assertEqual(self.agent._chat("Answer", demo=False, files=files, message_id="safe"), "Recovered")


if __name__ == "__main__":
    unittest.main()
