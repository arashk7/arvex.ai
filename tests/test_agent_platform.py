from pathlib import Path
from queue import Empty, Queue
import shlex
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi.testclient import TestClient

from arvex_server import create_agent
from arvex_server.channels.telegram import TelegramAPI
from arvex_server.channels.catalog import change_channel
from arvex_server.configuration import update_configuration
from arvex_server.server import create_app
from arvex_server.settings import read_json, write_json


def step(status, path="", content="", text=""):
    return {"status": status, "path": path, "content": content, "text": text}


class AgentPlatformTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.agent = create_agent("builder", self.project, file_access="read")
        self.path = "/v1/agents/builder"
        self.admin = {"Authorization": "Bearer admin-test"}
        self.client = TestClient(create_app(self.project, "admin-test", "test", gui=True), headers=self.admin)
        self.client.__enter__()
        self.addCleanup(self.client.__exit__, None, None, None)

    def json(self, method, path, body=None, headers=None, status=200):
        response = self.client.request(method, path, json=body, headers=headers)
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def until(self, read, condition):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            value = read()
            if condition(value):
                return value
            time.sleep(.025)
        self.fail(f"Condition not reached. Last response: {value}")

    def test_graph_changes_the_turn_and_persists_routing_checks(self):
        path = self.path + "/graph"
        original = self.json("GET", path)
        graph = original["graph"]
        graph["edges"].remove(["agent", "filesystem"])
        graph["edges"].remove(["telegram", "agent"])
        model = next(node for node in graph["nodes"] if node["kind"] == "model")
        model.update(tier="fast", instructions="Respond in three sentences.")
        saved = self.json("PUT", path, original)
        self.assertNotEqual(saved["revision"], original["revision"])
        self.json("PUT", path, original, status=409)
        graph["edges"].append(["filesystem", "agent"])
        self.json("PUT", path, {"graph": graph, "revision": saved["revision"]}, status=400)

        check = {"name": "Chat capabilities", "trigger": "chat", "enabled": True,
                 "capabilities": ["memory", "skills", "delegation"]}
        self.json("PUT", path + "/checks", {"cases": [check]})
        self.assertEqual(self.json("GET", path + "/checks")["cases"], [check])
        self.assertTrue(self.json("POST", path + "/evaluate", {"cases": [check]})["passed"])

        provider = Mock(model="fixture", last_usage={})
        provider.step.return_value = step("final", text="Workflow ran.")
        with patch.object(type(self.agent), "_provider", return_value=provider) as factory:
            result = self.json("POST", self.path + "/chat", {"message": "Run my workflow."})
        self.assertEqual(result["answer"], "Workflow ran.")
        self.assertEqual(factory.call_args.kwargs["model_tier"], "fast")
        self.assertIn("Respond in three sentences.", provider.step.call_args.args[0])
        operations = provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"]
        self.assertNotIn("read", operations)
        self.assertNotIn("select_model", operations)
        run = self.json("GET", self.path + "/runs")["runs"][0]
        self.assertEqual((run["revision"], run["status"], run["model_calls"]), (saved["revision"], "completed", 1))

    def test_agent_ports_enforce_cardinality_and_connected_custom_components_run(self):
        ports = self.json("GET", "/v1/workbench/graph-components")["ports"]
        self.assertEqual([ports[key]["max"] for key in ("model", "harness", "context")], [1, 1, None])
        path = self.path + "/graph"
        initial = self.json("GET", path)
        graph = initial["graph"]
        instructions = []
        for text in ("Use metric units.", "Include a short example.", "Ignore this disconnected instruction."):
            identifier = f"custom-{uuid4().hex}"
            instructions.append(identifier)
            graph["nodes"].append({"kind": "instructions", "id": identifier, "name": text, "instructions": text, "x": 4, "y": 4})
        graph["edges"].extend([[identifier, "agent"] for identifier in instructions[:2]])
        harness = f"custom-{uuid4().hex}"
        graph["nodes"].append({"kind": "harness", "id": harness, "name": "Short answers", "max_model_calls": 1,
                               "context_limit": 16_000, "timeout_seconds": 25, "x": 8, "y": 8})
        graph["edges"].append([harness, "agent"])
        result = self.json("PUT", path, initial, status=400)
        self.assertIn("only one component", result["error"])
        graph["edges"].remove(["harness", "agent"])
        result = self.json("PUT", path, initial)
        self.assertEqual(result["graph"]["version"], 2)

        provider = Mock(model="fixture", last_usage={})
        provider.step.return_value = step("continue", text="Draft in progress.")
        with patch.object(type(self.agent), "_provider", return_value=provider):
            rejected = self.json("POST", self.path + "/chat", {"message": "Produce a long answer."}, status=400)
        self.assertIn("1-step limit", rejected["error"])
        provider.step.assert_called_once()
        prompt = provider.step.call_args.args[0]
        self.assertIn("Use metric units.", prompt)
        self.assertIn("Include a short example.", prompt)
        self.assertNotIn("Ignore this disconnected instruction.", prompt)

    def test_guardrails_checks_review_and_tracing_use_the_saved_connections(self):
        update_configuration(self.agent, tools=["filesystem", "terminal"], file_access="write", approval_mode="always")
        path = self.path + "/graph"
        initial = self.json("GET", path)
        graph = initial["graph"]
        graph["nodes"].extend([
            {"kind": "guardrails", "block": ["terminal"], "x": 1, "y": 1},
            {"kind": "review", "x": 1, "y": 1},
            {"kind": "checks", "x": 1, "y": 1},
        ])
        next(node for node in graph["nodes"] if node["kind"] == "tracing")["record_actions"] = False
        graph["edges"].extend([["guardrails", "agent"], ["review", "agent"], ["agent", "checks"]])
        self.json("PUT", path, initial)
        check = {"name": "No terminal", "trigger": "chat", "enabled": True,
                 "capabilities": ["memory", "skills", "filesystem", "delegation", "terminal"]}
        self.json("PUT", path + "/checks", {"cases": [check]})
        with patch.object(type(self.agent), "_provider") as factory:
            result = self.json("POST", self.path + "/chat", {"message": "Check the workflow."}, status=400)
        self.assertIn("No terminal", result["error"])
        factory.assert_not_called()
        check["capabilities"].remove("terminal")
        self.json("PUT", path + "/checks", {"cases": [check]})

        provider = Mock(model="fixture", last_usage={})
        provider.step.side_effect = [
            step("create", "approved.txt", "Human reviewed"),
            step("final", text="Done."),
        ]
        approve = Mock(return_value=True)
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("Create this file.", confirm_tool_access=approve), "Done.")
        approve.assert_called_once()
        self.assertEqual((self.project / "approved.txt").read_text(), "Human reviewed")
        operations = provider.step.call_args.kwargs["schema"]["properties"]["status"]["enum"]
        self.assertNotIn("execute", operations)
        run = self.json("GET", self.path + "/runs")["runs"][0]
        self.assertEqual((run["status"], run["model_calls"], run["actions"]), ("completed", 2, []))

    def test_telegram_pairs_a_private_chat_and_uses_the_agent_runtime(self):
        events, delivered = Queue(), Queue()

        def mock_telegram(_, method, **payload):
            if method == "getMe":
                return {"id": 13, "username": "arvex_fixture_bot"}
            if method == "getWebhookInfo":
                return {"url": ""}
            if method == "sendMessage":
                delivered.put(payload)
                return {}
            if method == "getUpdates":
                try:
                    return [events.get(timeout=.04)]
                except Empty:
                    return []
            self.fail(f"Unexpected Telegram call: {method}")

        def update(number, text, sender):
            return {"update_id": number, "message": {"message_id": number, "text": text,
                    "from": {"id": sender}, "chat": {"type": "private", "id": sender}}}

        provider = Mock(model="fixture", last_usage={})
        provider.step.return_value = step("final", text="Received from the paired chat.")
        path = self.path + "/telegram"
        channels = lambda: self.json("GET", "/v1/workbench")["agents"][0]["channels"]
        self.assertNotIn("telegram", channels())
        self.assertFalse(self.json("GET", path)["enabled"])
        with patch.object(TelegramAPI, "call", autospec=True, side_effect=mock_telegram), patch.object(
                type(self.agent), "_provider", return_value=provider):
            result = self.json("POST", path + "/pair", {"token": "13:fixture_secret"}, status=202)
            self.assertNotIn("fixture_secret", str(result))
            pairing = self.until(lambda: self.json("GET", path), lambda value: value["status"] == "pairing")
            events.put(update(1, "/pair " + pairing["pairing_code"], 27))
            self.until(lambda: self.json("GET", path), lambda value: value["status"] == "listening")
            self.assertIn("telegram", channels())
            self.assertEqual(delivered.get(timeout=2)["chat_id"], 27)
            events.put(update(2, "Unpaired prompt", 42))
            events.put(update(3, "Paired prompt", 27))
            answer = delivered.get(timeout=3)
            self.assertEqual((answer["chat_id"], answer["text"]), (27, "Received from the paired chat."))
            provider.step.assert_called_once()
            self.json("POST", path + "/stop")
            self.until(lambda: self.json("GET", path), lambda value: value["status"] == "idle")
            self.assertFalse(self.json("DELETE", path)["paired"])
            update_configuration(self.agent, disabled_channels=["telegram"])
            self.assertNotIn("telegram", channels())
            self.assertFalse(self.json("GET", path)["enabled"])

    def test_paired_telegram_approves_creating_and_running_a_python_program(self):
        update_configuration(self.agent, tools=["filesystem", "terminal"], file_access="write")
        change_channel(self.project, "telegram", operation="add")
        events, delivered, acknowledged = Queue(), Queue(), Queue()

        def mock_telegram(_, method, **payload):
            if method == "getMe":
                return {"id": 13, "username": "arvex_fixture_bot"}
            if method == "getWebhookInfo":
                return {"url": ""}
            if method == "sendMessage":
                delivered.put(payload)
                return {"message_id": 41 if "Operation: create" in payload["text"] else 42}
            if method == "answerCallbackQuery":
                acknowledged.put(payload["text"])
                return True
            if method == "getUpdates":
                try:
                    return [events.get(timeout=.04)]
                except Empty:
                    return []
            self.fail(f"Unexpected Telegram call: {method}")

        def message(number, text):
            return {"update_id": number, "message": {"message_id": number, "text": text,
                    "from": {"id": 27}, "chat": {"type": "private", "id": 27}}}

        def click(number, button, message_id, *, user=27, action=0):
            data = button["reply_markup"]["inline_keyboard"][0][action]["callback_data"]
            return {"update_id": number, "callback_query": {"id": str(number), "data": data,
                    "from": {"id": user}, "message": {"message_id": message_id, "chat": {"type": "private", "id": 27}}}}

        source = "print('arvex telegram python ready')\n"
        command = f"{shlex.quote(sys.executable)} telegram_demo.py"
        provider = Mock(model="fixture", last_usage={})
        provider.step.side_effect = [
            step("create", "telegram_demo.py", source),
            step("execute", ".", command),
            step("final", text="Python execution completed."),
            step("create", "denied.py", source),
            step("final", text="Creation declined."),
        ]
        path = self.path + "/telegram"
        with patch.object(TelegramAPI, "call", autospec=True, side_effect=mock_telegram), patch.object(
                type(self.agent), "_provider", return_value=provider):
            self.json("POST", path + "/pair", {"token": "13:fixture_secret"}, status=202)
            pairing = self.until(lambda: self.json("GET", path), lambda value: value["status"] == "pairing")
            events.put(message(1, "/pair " + pairing["pairing_code"]))
            self.assertEqual(delivered.get(timeout=3)["chat_id"], 27)
            events.put(message(2, "Create a Python program and run it."))
            create_prompt = delivered.get(timeout=3)
            self.assertIn("Operation: create", create_prompt["text"])
            events.put(click(3, create_prompt, 41, user=99))
            events.put(click(4, create_prompt, 42))
            self.assertEqual(acknowledged.get(timeout=3), "This approval is no longer available.")
            self.assertFalse((self.project / "telegram_demo.py").exists())
            events.put(click(5, create_prompt, 41))
            self.assertEqual(acknowledged.get(timeout=3), "Allowed once.")
            execute_prompt = delivered.get(timeout=3)
            self.assertIn(command, execute_prompt["text"])
            events.put(click(6, create_prompt, 41))
            self.assertEqual(acknowledged.get(timeout=3), "This approval is no longer available.")
            events.put(click(7, execute_prompt, 42))
            self.assertEqual(acknowledged.get(timeout=3), "Allowed once.")
            self.assertEqual(delivered.get(timeout=3)["text"], "Python execution completed.")
            self.assertEqual((self.project / "telegram_demo.py").read_text(), source)
            model_result = provider.step.call_args.args[1][-1]["content"]
            self.assertIn("arvex telegram python ready", model_result)
            self.assertIn('"exit_code": 0', model_result)

            events.put(message(8, "Create another Python program."))
            deny_prompt = delivered.get(timeout=3)
            events.put(click(9, deny_prompt, 41, action=1))
            self.assertEqual(acknowledged.get(timeout=3), "Denied.")
            self.assertEqual(delivered.get(timeout=3)["text"], "Creation declined.")
            self.assertFalse((self.project / "denied.py").exists())
            self.json("POST", path + "/stop")
            self.until(lambda: self.json("GET", path), lambda value: value["status"] == "idle")

    def test_workflow_with_retired_trigger_can_still_chat_and_save(self):
        config_path = self.agent.path / "agent.json"
        config = read_json(config_path)
        config["agent_graph"] = {
            "nodes": [{"kind": "computer", "x": 42, "y": 238},
                      {"kind": "model", "x": 297, "y": 116, "instructions": "Preserve my workflow."},
                      {"kind": "reply", "x": 530, "y": 116}],
            "edges": [["computer", "model"], ["model", "reply"]],
        }
        config["graph_checks"] = [
            {"name": "Old trigger", "trigger": "computer", "enabled": True, "capabilities": []},
            {"name": "Chat", "trigger": "chat", "enabled": True, "capabilities": []},
        ]
        write_json(config_path, config)

        path = self.path + "/graph"
        updated = self.json("GET", path)
        self.assertEqual(updated["graph"]["edges"], [["model", "agent"], ["chat", "agent"], ["agent", "reply"]])
        self.assertEqual(updated["graph"]["nodes"][1]["instructions"], "Preserve my workflow.")
        self.assertEqual(updated["graph"]["nodes"][1]["x"] - updated["graph"]["nodes"][0]["x"], 60 - 333)
        self.assertEqual(self.json("GET", path + "/checks")["cases"], config["graph_checks"][1:])
        provider = Mock(model="fixture", last_usage={})
        provider.step.return_value = step("final", text="Workflow ran.")
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.json("POST", self.path + "/chat", {"message": "Run my workflow."})["answer"],
                             "Workflow ran.")
        self.json("PUT", path, updated)
        self.assertEqual(read_json(config_path)["agent_graph"], updated["graph"])
        self.json("GET", self.path + "/computer", status=404)
        self.json("GET", "/v1/browser-extension", status=404)


if __name__ == "__main__":
    unittest.main()
