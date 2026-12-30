"""Exercise the shipped agent through the same stream protocol as VS Code."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

from arvex.config import install_agent, load_agent
from arvex_server.provider import DemoProvider

EXTENSION = Path(__file__).resolve().parents[1]
AGENT = EXTENSION.parent / "vexcod"


class ProjectModel:
    """Drive the real bridge and tool loop with deterministic decisions."""

    def __init__(self):
        self.phase = ""

    def step(self, instructions, messages, draft, *, schema):
        latest = messages[-1]["content"]
        if latest == "Delegate a code review":
            return self.tool("review_project", {"task": "Review math_utils.py."})
        if latest == "Review math_utils.py.":
            assert "# Vexcod reviewer" in instructions and '"replace_text"' not in instructions
            return self.tool("read_file", {"path": "math_utils.py"})
        if latest.startswith("Tool result (quoted JSON):"):
            result = json.loads(latest.split("\n", 1)[1])
            if "# Vexcod reviewer" in instructions and result.get("tool") == "read_file":
                assert "return a - b" in result["result"]["text"]
                return self.final("math_utils.py:2 subtracts although the function is named add.")
            if result.get("tool") == "review_project":
                assert result["result"]["subagent"] == "vexcod-reviewer"
                return self.final(result["result"]["answer"])
        references = [json.loads(item["content"].split("\n", 1)[1]) for item in messages
                      if item["content"].startswith("Current workspace references (quoted data):\n")]
        if latest.startswith("Record RELAY-"):
            assert latest.endswith("KEEP-END")
            assert "Owner quoted" in references[0]["editor_context"][0]["text"]
            return self.final("Earlier notes. " * 85 + " RELAY-739 requires atomic publication. " + "Later notes. " * 85)
        if latest == "Recall RELAY-739":
            assert any("requires atomic publication" in item["content"] for item in messages[:-1])
            return self.final("RELAY-739 requires atomic publication.")
        if latest.startswith("Discuss implementation"):
            return self.final("A different implementation detail. " * 75)
        if latest == "Resume the coding project":
            assert "trim parser input" in references[0]["project_checkpoint"]["text"]
            assert not any("requires atomic publication" in item["content"] for item in messages)
            self.phase = "read"
            return self.tool("read_file", {"path": "parser.py"})
        if self.phase:
            result = json.loads(latest.split("\n", 1)[1])
            assert result["status"] == "ok", result
            if self.phase == "read":
                self.phase = "edit"
                return self.tool("replace_text", {"path": "parser.py", "base": result["result"]["sha256"],
                                                  "old": "return value", "new": "return value.strip()"})
            if self.phase == "edit":
                self.phase = "test"
                return self.tool("run_command", {"argv": [sys.executable, "-m", "unittest", "-q", "test_parser"]})
            assert result["result"]["exit_code"] == 0, result
            return self.final("Resumed from the checkpoint, updated the parser, and passed its test.")
        return DemoProvider().step(instructions, messages, draft, schema=schema)

    @staticmethod
    def final(text):
        return {"status": "final", "text": text, "path": "", "content": ""}

    @staticmethod
    def tool(name, arguments):
        return {"status": "tool", "text": "", "path": name, "content": json.dumps(arguments)}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.workspace = Path(work.name)
        self.registry = self.workspace / "registry"
        self.session = str(uuid4())
        self.agent_path = AGENT

    def send(self, message, mode="review", allow=False, *, project_model=False, context=None):
        command = [sys.executable, "-u"]
        if project_model:
            command.extend(["-c", """
import runpy
import sys
from unittest.mock import patch
from bridge_test import ProjectModel
sys.argv = sys.argv[1:]
with patch("arvex.runtime._provider", return_value=(ProjectModel(), "")):
    runpy.run_path(sys.argv[0], run_name="__main__")
"""])
        command.extend([str(EXTENSION / "bridge.py"), str(self.agent_path), str(self.workspace)])
        env = {**os.environ, "ARVEX_REGISTRY": str(self.registry)}
        if project_model:
            env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(Path(__file__).parent), env.get("PYTHONPATH"))))
        with subprocess.Popen(command,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                              env=env) as child:
            child.stdin.write(json.dumps({"session": self.session, "mode": mode, "message": message, "demo": True,
                                          "context": context or []}) + "\n")
            child.stdin.flush()
            events = []
            for line in child.stdout:
                event = json.loads(line)
                events.append(event)
                if event["type"] == "approval":
                    child.stdin.write(json.dumps({"id": event["id"], "allow": allow}) + "\n")
                    child.stdin.flush()
            child.wait(timeout=15)
            return events

    def test_denial_and_reviewed_edit(self):
        message = '/tool replace_text {"path":"hello.txt","base":"","old":"","new":"hello"}'
        denied = self.send(message)
        self.assertTrue(any(event["type"] == "approval" for event in denied))
        self.assertFalse((self.workspace / "hello.txt").exists())
        accepted = self.send(message, allow=True)
        self.assertEqual((self.workspace / "hello.txt").read_text(), "hello")
        self.assertEqual(accepted[-1]["status"], "completed")
        self.assertTrue(any(event["type"] == "tool_result" and event["status"] == "ok" for event in accepted))

    def test_stale_review_and_plan_mode(self):
        target = self.workspace / "hello.txt"
        target.write_text("unchanged")
        stale = '/tool replace_text {"path":"hello.txt","base":"stale","old":"unchanged","new":"overwritten"}'
        self.assertEqual(self.send(stale, mode="plan")[-1]["type"], "bridge_error")
        events = self.send(stale, allow=True)
        self.assertTrue(any(event["type"] == "tool_result" and event["status"] == "tool_error" for event in events))
        self.assertEqual(target.read_text(), "unchanged")

    def test_context_usage_tracks_the_model_step_and_single_agent_run(self):
        short = self.send("Review this project.", mode="plan")
        long = self.send("Review these notes. " + "Example content. " * 120, mode="plan")
        short_context = next(event["context"] for event in short if event["type"] == "model_step")
        long_context = next(event["context"] for event in long if event["type"] == "model_step")
        self.assertEqual(short[0]["active_subagents"], 0)
        self.assertEqual(short_context["limit_characters"], long_context["limit_characters"])
        self.assertLess(short_context["selected_characters"], long_context["selected_characters"])
        self.assertLessEqual(long_context["selected_characters"], long_context["limit_characters"])

    def test_compact_command_archives_the_current_vexcod_conversation(self):
        self.send("Remember the workspace decisions.", mode="plan")
        compacted = self.send("/compact", mode="plan")
        self.assertEqual(compacted[-1]["status"], "completed")
        self.assertIn("Compacted 1 conversation turn", compacted[-1]["answer"])
        self.assertFalse(any(event["type"] == "model_step" for event in compacted))
        self.assertIn("no recent conversation", self.send("/compact")[-1]["answer"])
        self.assertEqual(self.send("Continue working.")[-1]["status"], "completed")

    def test_long_project_recalls_decisions_and_resumes_with_a_reviewed_edit(self):
        initial = self.send("Record RELAY-739. " + "Project requirements. " * 450 + "KEEP-END", mode="plan",
                            project_model=True, context=[{"path": "notes.txt", "text": 'Owner quoted "checklist".'}])
        self.assertEqual(initial[-1]["status"], "completed")
        for index in range(12):
            events = self.send(f"Discuss implementation detail {index}.", mode="plan", project_model=True)
            self.assertEqual(events[-1]["status"], "completed")
        self.assertIn("Compacted", self.send("/compact", mode="plan")[-1]["answer"])
        recalled = self.send("Recall RELAY-739", mode="plan", project_model=True)
        self.assertEqual(recalled[-1]["answer"], "RELAY-739 requires atomic publication.")

        checkpoint = "# Project checkpoint\nNext: trim parser input and run its test.\n"
        request = {"path": "PROJECT_STATE.md", "base": "", "old": "", "new": checkpoint}
        saved = self.send("/tool replace_text " + json.dumps(request), allow=True)
        self.assertTrue(any(event["type"] == "approval" for event in saved))
        self.assertEqual((self.workspace / "PROJECT_STATE.md").read_text(), checkpoint)
        (self.workspace / "parser.py").write_text("def parse(value):\n    return value\n")
        (self.workspace / "test_parser.py").write_text(
            "import unittest\nfrom parser import parse\n"
            "class ParserTest(unittest.TestCase):\n"
            "    def test_trims(self):\n"
            "        self.assertEqual(parse(' value '), 'value')\n"
        )
        self.session = str(uuid4())
        resumed = self.send("Resume the coding project", allow=True, project_model=True)
        self.assertEqual(resumed[-1]["answer"], "Resumed from the checkpoint, updated the parser, and passed its test.")
        self.assertEqual([event["tool"] for event in resumed if event["type"] == "approval"], ["replace_text", "run_command"])
        self.assertEqual((self.workspace / "parser.py").read_text(), "def parse(value):\n    return value.strip()\n")

    def test_installed_vexcod_launches_fresh_read_only_reviewers(self):
        with patch.dict(os.environ, {"ARVEX_REGISTRY": str(self.registry)}):
            install_agent(AGENT)
            self.agent_path = load_agent("vexcod").path
        path = self.workspace / "math_utils.py"
        original = "def add(a, b):\n    return a - b\n"
        path.write_text(original)
        launches = []
        for _ in range(2):
            events = self.send("Delegate a code review", project_model=True)
            lifecycle = [event for event in events if event["type"] in ("subagent_started", "subagent_finished")]
            self.assertEqual([event["active_subagents"] for event in lifecycle], [1, 0])
            self.assertEqual(lifecycle[0]["subagent_id"], lifecycle[1]["subagent_id"])
            launches.append(lifecycle[0]["subagent_id"])
            self.assertEqual(lifecycle[1]["status"], "completed")
            self.assertEqual(events[-1]["answer"], "math_utils.py:2 subtracts although the function is named add.")
            self.assertFalse(any(event["type"] == "approval" for event in events))
        self.assertNotEqual(*launches)
        self.assertEqual(path.read_text(), original)


if __name__ == "__main__":
    unittest.main()
