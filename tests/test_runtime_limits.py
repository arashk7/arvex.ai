"""Regressions for coding-sized turns: connections, long tools, interruption, reviews, and usage."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread, Timer
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from arvex.config import create_agent, load_agent, update_settings
from arvex.runtime import RunControl, _provider, run_agent
from arvex_server.settings import ArvexError, write_json

WAIT = """import subprocess, sys
from pathlib import Path

def wait(*, workspace, seconds):
    subprocess.run([sys.executable, "-c", f"import time; time.sleep({seconds}); open('finished', 'w').close()"], cwd=workspace)
    return "done"

def echo(*, workspace, text):
    return len(text)
"""


def step(status, *, text="", path="", content=""):
    return {"status": status, "text": text, "path": path, "content": content}


class Script:
    request_timeout = 45
    model = "fixture"

    def __init__(self, *steps):
        self.steps = list(steps)
        self.messages = []

    def step(self, instructions, messages, draft, *, schema):
        self.messages.append(messages)
        self.last_usage = {"input_tokens": 10, "output_tokens": 2}
        return self.steps.pop(0)


class RuntimeLimitTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        environment = {key: value for key, value in os.environ.items() if key != "OPENAI_API_KEY"}
        env = patch.dict(os.environ, {**environment, "ARVEX_REGISTRY": str(self.root / "registry")}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        source = self.root / "agent"
        source.mkdir()
        create_agent("coder", source)
        (source / "tools").mkdir(exist_ok=True)
        (source / "tools" / "work.py").write_text(WAIT)
        self.source = source
        self.tools(timeout_seconds=60)

    def tools(self, approval="allow", **options):
        def spec(name, properties):
            return {"entry": f"tools/work.py:{name}", "description": name, "approval": approval, **options,
                    "parameters": {"type": "object", "properties": properties, "required": list(properties),
                                   "additionalProperties": False}}
        return update_settings(load_agent(self.source), {"tools": {
            "wait": spec("wait", {"seconds": {"type": "number"}}), "echo": spec("echo", {"text": {"type": "string"}})}})

    def run_steps(self, *steps, **options):
        events = []
        result = run_agent(load_agent(self.source), "Go", workspace=self.workspace, provider=Script(*steps),
                           on_event=events.append, **options)
        return result, events

    def test_tool_timeout_is_configurable_and_stops_descendants(self):
        self.tools(timeout_seconds=1)
        started = monotonic()
        result, events = self.run_steps(step("tool", path="wait", content='{"seconds": 3}'), step("final", text="ok"))
        self.assertLess(monotonic() - started, 3)
        self.assertEqual(result.status, "completed")
        self.assertIn("time limit", next(item for item in events if item["type"] == "tool_result")["error"])
        sleep(3)
        self.assertFalse((self.workspace / "finished").exists())
        for value in (0, 601, True, "30"):
            with self.subTest(value=value), self.assertRaisesRegex(ArvexError, "timeout_seconds"):
                self.tools(timeout_seconds=value)

    def test_cancel_interrupts_a_running_tool(self):
        agent = load_agent(self.source)
        control = RunControl(agent)
        Timer(1, control.cancel).start()
        started = monotonic()
        result = run_agent(agent, "Go", workspace=self.workspace, control=control,
                           provider=Script(step("tool", path="wait", content='{"seconds": 20}')))
        self.assertEqual(result.status, "cancelled")
        self.assertLess(monotonic() - started, 6)

    def test_review_time_is_not_charged_to_the_turn(self):
        self.tools("ask")
        update_settings(load_agent(self.source), {"timeout_seconds": 10})
        clock = [0.0]
        def confirm(action, timeout):
            self.assertEqual(timeout, 90)
            clock[0] += 60
            return True
        with patch("arvex.runtime.monotonic", side_effect=lambda: clock[0]):
            result, events = self.run_steps(step("tool", path="echo", content='{"text": "hi"}'), step("final", text="ok"), confirm=confirm)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(next(item for item in events if item["type"] == "tool_result")["status"], "ok")

    def test_file_sized_arguments_images_and_usage(self):
        text = "x" * 30_000
        provider = Script(step("tool", path="echo", content=json.dumps({"text": text})), step("final", text="ok"))
        events = []
        images = [{"media_type": "image/png", "data": "aGk="}]
        result = run_agent(load_agent(self.source), "Go", workspace=self.workspace, provider=provider,
                           on_event=events.append, images=images)
        self.assertEqual(result.status, "completed", result.reason)
        self.assertEqual(next(item for item in events if item["type"] == "tool_result")["result"], 30_000)
        self.assertEqual(provider.messages[0][-1]["images"], images)
        self.assertEqual([item["usage"]["input_tokens"] for item in events if item["type"] == "model_usage"], [10, 10])
        self.assertEqual(provider.request_timeout, 45)
        self.assertEqual(load_agent(self.source).max_steps, 10)
        update_settings(load_agent(self.source), {"max_steps": 100, "timeout_seconds": 1800})
        with self.assertRaisesRegex(ArvexError, "max_steps"):
            update_settings(load_agent(self.source), {"max_steps": 101})

    def test_saved_connections_are_used_with_project_precedence(self):
        agent = load_agent(self.source)
        with self.assertRaisesRegex(ArvexError, "--claude-account"):
            _provider(agent, False, self.workspace)
        user = self.root / "registry" / "provider"
        user.mkdir(parents=True)
        write_json(user / "config.json", {"model": "gpt-4.1-mini", "credentials": {}, "claude_profile": "work", "claude_model": "claude-test"})
        provider, _ = _provider(agent, False, self.workspace)
        self.assertEqual((provider.provider, provider.model), ("claude", "claude-test"))
        project = self.workspace / ".arvex"
        project.mkdir()
        write_json(project / "config.json", {"model": "gpt-4.1-mini", "credentials": {"openai_api_key": "project-key"}})
        provider, secret = _provider(agent, False, self.workspace)
        self.assertEqual((provider.provider, secret), ("openai", "project-key"))

    def test_cli_shows_subagent_tools_and_reaches_project_commands(self):
        template = self.source / "subagents" / "reviewer"
        template.mkdir(parents=True)
        create_agent("reviewer", template)
        update_settings(load_agent(self.source), {"tools": {"review": {
            "agent": "subagents/reviewer", "description": "Review", "approval": "allow",
            "parameters": {"type": "object", "properties": {"task": {"type": "string"}}, "required": ["task"],
                           "additionalProperties": False}}}})
        def cli(*args):
            return subprocess.run([sys.executable, "-m", "arvex", *args], cwd=self.workspace, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=20)
        shown = cli("config", str(self.source), "--show")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("subagents/reviewer", shown.stdout)
        help_text = cli("--help").stdout
        for command in ("arvex agents", "arvex history", "arvex --server"):
            self.assertIn(command, help_text)
        for args in (("agents",), ("sandbox", "--help"), ("channel", "--help"), ("approvals", "--help"),
                     ("create", "plugin", "--help"), ("plugin", "enable", "--help"), ("setup", "--openai", "--help")):
            with self.subTest(args=args):
                result = cli(*args)
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
