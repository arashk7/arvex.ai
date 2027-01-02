"""Agents reach the desktop through Vexpilot, a separate project. A stand-in takes its place here."""

import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType
import unittest
from unittest.mock import patch

from arvex.config import create_agent, load_agent, update_settings
from arvex.runtime import read_run, run_agent
from arvex_server import desktop
from arvex_server.agent import create_agent as create_project_agent
from arvex_server.configuration import configuration, update_configuration
from arvex_server.settings import ArvexError


def stand_in(sessions):
    """The part of Vexpilot's interface that Arvex uses."""
    module = ModuleType("vexpilot")
    module.INSTRUCTIONS = "Commands: click 12"

    class VexpilotError(Exception):
        pass

    class Desktop:
        def __init__(self, task, *, confirm=None, on_event=None, cancelled=None, seconds=600):
            self.task, self.confirm, self.on_event = task, confirm, on_event or (lambda event: None)
            self.waited, self.started, self.closed, self.latest = 0.0, False, False, None
            sessions.append(self)

        def ask(self, question):
            if self.confirm(question) is not True:
                raise VexpilotError("The user did not allow it.")

        def act(self, commands):
            if not self.started:
                self.ask(f"Let Vexpilot see and control your desktop? Task: {self.task}")
                self.started = True
                self.on_event({"type": "desktop", "state": "consent"})
            if "click 9" in commands:
                self.ask('Click "Send" in Mail?')
            return {"text": '9 button "Send"', "brief": "Done.", "images": [{"media_type": "image/jpeg", "data": "AAAA"}] if "look" in commands else []}

        def observation(self, result):
            if self.latest:
                self.latest["content"] = "Older view removed."
                self.latest.pop("images", None)
            self.latest = {"role": "user", "content": result["text"], **({"images": result["images"]} if result["images"] else {})}
            return self.latest

        def close(self):
            self.closed = True

    module.VexpilotError, module.Desktop = VexpilotError, Desktop
    module.parse_commands = lambda text: text.splitlines()
    module.describe = lambda command: command.split('"')[0].strip()
    return module


class Model:
    """Plays fixed steps and keeps what it was shown."""
    model, request_timeout = "scripted", 60

    def __init__(self, *steps):
        self.steps, self.seen, self.instructions = list(steps), [], ""

    def step(self, instructions, messages, draft, *, schema=None):
        self.instructions, self.schema = instructions, schema
        self.seen.append([dict(message) for message in messages])
        return self.steps.pop(0)


class AgentTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root, self.sessions = Path(temporary.name).resolve(), []
        for item in (patch.dict(sys.modules, {"vexpilot": stand_in(self.sessions)}), patch.dict("os.environ", {"ARVEX_REGISTRY": str(self.root / "registry")})):
            item.start()
            self.addCleanup(item.stop)

    def portable(self, enabled=True):
        folder = self.root / "clicker"
        folder.mkdir()
        create_agent("clicker", folder)
        return update_settings(load_agent(folder), {"desktop_access": enabled})

    def test_portable_agent_uses_the_desktop_after_consent(self):
        agent, questions = self.portable(), []
        model = Model({"status": "tool", "text": "", "path": "desktop", "content": json.dumps({"commands": 'fill 2 "private words"\nclick 9'})},
                      {"status": "tool", "text": "", "path": "desktop", "content": json.dumps({"commands": "look"})},
                      {"status": "final", "text": "Sent.", "path": "", "content": ""})
        result = run_agent(agent, "Send it", provider=model, confirm=lambda action, seconds: questions.append(action) or True)
        self.assertEqual((result.status, result.answer), ("completed", "Sent."))
        self.assertIn("clicker: Send it", questions[0]["arguments"]["request"])
        self.assertIn('Click "Send"', questions[1]["arguments"]["request"])
        self.assertIn("images", model.seen[2][-1])
        self.assertIn("Older view removed", model.seen[2][-2]["content"])
        self.assertNotIn("private words", json.dumps(read_run(agent)))
        self.assertTrue(self.sessions[0].closed)

    def test_desktop_is_off_by_default_and_needs_a_person(self):
        agent = self.portable(enabled=False)
        self.assertFalse(agent.settings()["desktop_access"])
        call = {"status": "tool", "text": "", "path": "desktop", "content": '{"commands": "look"}'}
        final = {"status": "final", "text": "No.", "path": "", "content": ""}
        model = Model(call, final)
        run_agent(agent, "Look", provider=model, confirm=lambda *_: True)
        self.assertNotIn("click 12", model.instructions)
        self.assertIn("unavailable", model.seen[1][-1]["content"])
        model = Model(call, final)
        run_agent(update_settings(agent, {"desktop_access": True}), "Look", provider=model)
        self.assertIn("needs a person", model.seen[1][-1]["content"])
        self.assertEqual(self.sessions, [])

    def test_project_agent_uses_the_desktop_only_when_enabled(self):
        project = self.root / "project"
        project.mkdir()
        agent = create_project_agent("helper", project, file_access="none")
        self.assertFalse(configuration(agent)["desktop_access"])
        final = {"status": "final", "text": "Done.", "path": "", "content": ""}
        model = Model({"status": "final", "text": "Done."})
        with patch.object(type(agent), "_provider", lambda *_args, **_options: model):
            agent.chat("Look", confirm_tool_access=lambda request: True)
        self.assertNotIn("click 12", model.instructions)
        agent = update_configuration(agent, desktop_access=True)
        questions = []
        model = Model({"status": "desktop", "text": "", "path": "", "content": "click 2\nclick 9"}, final)
        with patch.object(type(agent), "_provider", lambda *_args, **_options: model):
            self.assertEqual(agent.chat("Look", confirm_tool_access=lambda request: questions.append(request.message) or True), "Done.")
        self.assertEqual(len(questions), 2)
        self.assertIn('9 button "Send"', model.seen[1][-1]["content"])
        model = Model(final)
        with patch.object(type(agent), "_provider", lambda *_args, **_options: model):
            agent.chat("Look")  # No one can answer, so the tool is not offered.
        self.assertNotIn("click 12", model.instructions)

    def test_a_denied_or_missing_desktop_is_reported_to_the_agent(self):
        agent = self.portable()
        call = {"status": "tool", "text": "", "path": "desktop", "content": '{"commands": "look"}'}
        final = {"status": "final", "text": "No.", "path": "", "content": ""}
        model = Model(call, final)
        run_agent(agent, "Look", provider=model, confirm=lambda *_: False)
        self.assertIn("did not allow", model.seen[1][-1]["content"])
        with patch.dict(sys.modules, {"vexpilot": None}):  # Not installed.
            model = Model(call, final)
            self.assertEqual(run_agent(agent, "Look", provider=model, confirm=lambda *_: True).status, "completed")
            self.assertIn("Install it", model.instructions)
            self.assertIn("needs Vexpilot", model.seen[1][-1]["content"])
            with self.assertRaisesRegex(ArvexError, "separate project"):
                desktop.Desktop("x").act("look")


if __name__ == "__main__":
    unittest.main()
