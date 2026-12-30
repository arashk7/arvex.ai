"""A builder-authored tool survives installation and requires approval to write."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from arvex.config import create_agent, create_tool, install_agent, load_agent, update_settings
from arvex.runtime import run_agent


class ReadinessTests(unittest.TestCase):
    def test_long_project_recovers_early_decision_and_checkpoint_after_restart(self):
        def final(text):
            return {"status": "final", "text": text}

        class ProjectModel:
            def step(self, instructions, messages, draft, *, schema):
                latest = messages[-1]["content"]
                if latest.startswith("Record release"):
                    return final("Meeting notes. " * 120 + " GATE-4473 requires orbit approval. " + "Working notes. " * 120)
                if latest.startswith("Recall"):
                    self.recalled = any("orbit approval" in entry["content"] for entry in messages[:-1])
                    return final("Release gate checked.")
                return final("Implementation check. " * 75)

        with TemporaryDirectory() as temporary, patch.dict("os.environ", {"ARVEX_REGISTRY": temporary + "/clean-registry"}):
            root = Path(temporary)
            source = root / "builder"
            workspace = root / "project"
            source.mkdir()
            workspace.mkdir()
            create_agent("long-project", source, "Consult saved decisions and the project checkpoint before resuming work.")
            authored = create_tool(load_agent(source), "checkpoint")
            authored.tools["checkpoint"].source_path.write_text(
                'def run(*, workspace, text):\n'
                '    checkpoint = workspace / "PROJECT_STATE.md"\n'
                '    if text:\n'
                '        checkpoint.write_text(text, encoding="utf-8")\n'
                '    return {"checkpoint": checkpoint.read_text(encoding="utf-8")}\n',
                encoding="utf-8")
            update_settings(load_agent(source), {"context_layout": {"capacity": 16_000, "volumes": [
                {"kind": "history", "size": 600}, {"kind": "recall", "size": 1_200},
            ]}})
            install_agent(source)
            agent = load_agent("long-project")
            provider = ProjectModel()
            self.assertEqual(run_agent(agent, "Record release GATE-4473.", workspace=workspace,
                                       demo=True, provider=provider).status, "completed")
            run_agent(agent, "Recall release GATE-4473.", workspace=workspace, demo=True, provider=provider)
            self.assertTrue(provider.recalled)

            checkpoint = "Next step: run the migration on staging after review."
            saved = run_agent(agent, '/tool checkpoint ' + json.dumps({"text": checkpoint}), workspace=workspace,
                              demo=True, confirm=lambda action, seconds: True)
            self.assertEqual(saved.status, "completed")
            for index in range(22):
                result = run_agent(agent, f"Discuss implementation detail {index}.", workspace=workspace,
                                   demo=True, provider=provider)
                self.assertEqual(result.status, "completed")
            self.assertIn("Compacted", run_agent(agent, "/compact", demo=True).answer)

            restart = """
import sys
from pathlib import Path
from arvex import load_agent, run_agent

class Resume:
    def step(self, instructions, messages, draft, *, schema):
        latest = messages[-1]["content"]
        if latest.startswith("Tool result (quoted JSON):"):
            assert "run the migration on staging after review" in latest
            return {"status": "final", "text": "Resume the staging migration after orbit approval."}
        assert any("orbit approval" in item["content"] for item in messages[:-1])
        return {"status": "tool", "path": "checkpoint", "content": '{"text":""}', "text": ""}

result = run_agent(load_agent("long-project"), "Resume the project. Verify GATE-4473 and read its checkpoint.",
                   workspace=Path(sys.argv[1]), demo=True, provider=Resume(), confirm=lambda *_: True)
assert result.status == "completed", result
print(result.answer)
"""
            resumed = subprocess.run([sys.executable, "-c", restart, str(workspace)], capture_output=True,
                                     text=True, timeout=20)
            self.assertEqual(resumed.returncode, 0, resumed.stderr)
            self.assertEqual(resumed.stdout.strip(), "Resume the staging migration after orbit approval.")
            self.assertEqual((workspace / "PROJECT_STATE.md").read_text(), checkpoint)

    def test_installed_custom_tool_writes_only_after_approval(self):
        with TemporaryDirectory() as temporary, patch.dict("os.environ", {"ARVEX_REGISTRY": temporary + "/clean-registry"}):
            root = Path(temporary)
            source = root / "source"
            workspace = root / "fixture-repo"
            source.mkdir()
            workspace.mkdir()
            create_agent("builder", source)
            author = create_tool(load_agent(source), "write-note")
            author.tools["write-note"].source_path.write_text(
                'def run(*, workspace, text):\n'
                '    (workspace / "note.txt").write_text(text, encoding="utf-8")\n'
                '    return {"written": "note.txt"}\n', encoding="utf-8")
            install_agent(source)
            agent = load_agent("builder")
            request = '/tool write-note {"text":"approved fixture"}'
            run_agent(agent, request, workspace=workspace, demo=True, confirm=lambda action, seconds: False)
            self.assertFalse((workspace / "note.txt").exists())
            events = []
            result = run_agent(agent, request, workspace=workspace, demo=True,
                               confirm=lambda action, seconds: True, on_event=events.append)
            self.assertEqual(result.status, "completed")
            self.assertEqual((workspace / "note.txt").read_text(), "approved fixture")
            self.assertTrue(any(event["type"] == "tool_result" and event["status"] == "ok" for event in events))

    def test_management_workflow_resumes_after_review_without_running_agent_twice(self):
        from arvex import workflow_definition, workflow_runtime

        with TemporaryDirectory() as temporary, patch.dict("os.environ", {"ARVEX_REGISTRY": temporary + "/clean-registry"}):
            root = Path(temporary)
            reviewer_source = root / "reviewer"
            manager_source = root / "manager"
            reviewer_source.mkdir()
            manager_source.mkdir()
            create_agent("reviewer", reviewer_source)
            create_agent("manager", manager_source)
            install_agent(reviewer_source)
            document = workflow_definition.read(manager_source)
            revision = workflow_definition.revision(document)
            document["nodes"][1]["settings"]["agent"] = "reviewer"
            document["nodes"].insert(2, {"id": "review", "type": "Approval", "settings": {"prompt": "Accept the report?"}})
            document["edges"][1]["to"] = "review"
            document["edges"].append({"id": "approved", "from": "review", "out": "value", "to": "end", "in": "value",
                                      "when": {"ref": "output.approved"}})
            workflow_definition.save(manager_source, document, revision)
            install_agent(manager_source)
            manager = load_agent("manager")
            report = workflow_runtime.preflight(manager, root)
            self.assertIn("reviewer", report["dependencies"]["agents"])
            paused = workflow_runtime.run(manager, workspace=root, inputs={"value": "Prepare report"}, demo=True)
            self.assertEqual(paused["status"], "paused")
            workflow_runtime.approvals(manager).decide(paused["approval"]["id"], True)
            result = workflow_runtime.run(manager, workspace=root, run_id=paused["run_id"])
            self.assertEqual(result["outputs"], {"value": "Offline demo: Prepare report"})
            events = workflow_runtime.trace(manager, paused["run_id"])
            self.assertEqual(sum(event["type"] == "node_started" and event["node"] == "agent" for event in events), 1)

    def test_assistance_properties_expose_only_the_author_selected_controls(self):
        from arvex.workspace_commands import agent_config, agent_properties, create_agent as create_project_agent
        from arvex_server.settings import ArvexError

        with TemporaryDirectory() as temporary, patch.dict("os.environ", {"ARVEX_REGISTRY": temporary + "/clean-registry"}):
            root = Path(temporary)
            create_project_agent(root, "assistant")
            agent_config(root, "assistant", {"public_properties": ["model"]})
            properties = agent_properties(root, "assistant")
            self.assertEqual(properties["public_properties"], ["model"])
            self.assertEqual(properties["channels"], [])
            self.assertIn("balanced", properties["model_tiers"])
            with self.assertRaises(ArvexError):
                agent_properties(root, "assistant", {"disabled_channels": ["chat"]})
            self.assertEqual(agent_properties(root, "assistant", {"model_tier": "advanced"})["model_tier"], "advanced")
