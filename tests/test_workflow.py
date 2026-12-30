"""Offline workflow acceptance tests using the same API and command entry points."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from arvex import workflow_definition as definition
from arvex_server.registry import scaffold_agent


REPOSITORY = Path(__file__).resolve().parents[1]


def node(key, type_, **settings):
    return {"id": key, "type": type_, "settings": settings}


def edge(key, source, target, out="value", into="value", **fields):
    return {"id": key, "from": source, "to": target, "out": out, "in": into, **fields}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        env = patch.dict(os.environ, {"ARVEX_REGISTRY": str(self.root / "registry")})
        env.start()
        self.addCleanup(env.stop)
        self.agent = self.root / "agent"
        self.agent.mkdir()
        scaffold_agent(self.agent, "worker")

    def cli(self, *args, status=0):
        result = subprocess.run([sys.executable, "-m", "arvex", "workflow", "--agent", str(self.agent), "--json", *args],
                                env={**os.environ, "PYTHONPATH": str(REPOSITORY / "src")}, text=True,
                                capture_output=True, timeout=30)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        return json.loads(result.stdout) if result.stdout else None

    def save(self, document, name="workflow"):
        existing = definition.read(self.agent, name)
        return definition.save(self.agent, document, definition.revision(existing) if existing else None, name=name)

    def test_python_node_library_and_legacy_graph_location(self):
        from arvex import wnodes
        from arvex_server.remote import TurnConflict

        legacy = self.agent / "workflows" / "workflow.json"
        legacy.parent.mkdir()
        document = definition.template("agent")
        legacy.write_text(json.dumps(document))
        (self.agent / "workflow" / "workflow.json").unlink()
        manifest_path = self.agent / "agent.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["resources"].pop("workflow")
        manifest_path.write_text(json.dumps(manifest))
        old_revision = definition.revision(document)
        created = self.cli("wnode", "create", "format-text")
        self.assertIn('def run(request):', created["source"])
        self.assertTrue((self.agent / "workflow" / "workflow-nodes" / "format-text.py").is_file())
        installed = self.cli("wnode", "install", "format-text")
        self.assertEqual(installed["kind"], "wnode:installed:format-text@0.1.0")
        self.assertTrue((self.root / "registry" / "workflow" / "wnodes" / "format-text" / "0.1.0.py").is_file())
        source = created["source"].replace("prefix + text", "prefix + text.upper()")
        wnodes.save(self.agent, "format-text", source, created["revision"])
        with self.assertRaises(TurnConflict):
            wnodes.save(self.agent, "format-text", source, created["revision"])
        self.assertEqual(wnodes.library()[0][installed["kind"]]["revision"], installed["revision"])
        self.assertNotIn("source", definition.catalog(self.agent)[installed["kind"]])

        document["nodes"][1].update(type=installed["kind"], settings={"prefix": "> "})
        document["edges"][0]["in"] = "value"
        definition.save(self.agent, document, old_revision)
        self.assertTrue(self.cli("validate")["valid"])
        self.assertTrue((self.agent / "workflow" / "workflow.json").is_file())
        self.assertEqual(json.loads(legacy.read_text())["nodes"][1]["type"], "Agent")

    def test_api_deletes_only_local_node_at_requested_revision(self):
        from fastapi.testclient import TestClient
        from arvex import wnodes
        from arvex.workbench import workspace_app

        created = wnodes.create(self.agent, "format-text")
        installed = wnodes.install(self.agent, "format-text")
        document = definition.template("agent")
        document["nodes"][1].update(type=created["kind"], settings={"prefix": "> "})
        document["edges"][0]["in"] = "value"
        revision = self.save(document)
        edited = wnodes.save(self.agent, "format-text", created["source"] + "\n", created["revision"])

        workflow = "/v1/agents/worker/workflow"
        path = workflow + "/wnodes/format-text"
        with TestClient(workspace_app(self.agent, "workflow-fixture", demo=True),
                        headers={"Authorization": "Bearer workflow-fixture"}) as client:
            self.assertEqual(client.delete(path, params={"revision": created["revision"]}).status_code, 409)
            self.assertEqual(client.get(path).json()["revision"], edited["revision"])
            response = client.delete(path, params={"revision": edited["revision"]})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json(), {"name": "format-text"})
            self.assertEqual(client.delete(path, params={"revision": edited["revision"]}).status_code, 409)
            remaining = client.get(workflow).json()
            self.assertNotIn(created["kind"], remaining["catalog"])
            self.assertIn(installed["kind"], remaining["catalog"])
            self.assertEqual(remaining["revision"], revision)
            self.assertTrue(any(created["kind"] in issue["message"] for issue in remaining["diagnostics"]))

    def test_installed_loop_node_transforms_the_reply_without_changing_approval_routes(self):
        from arvex import wnodes
        from arvex.loop_cli import persist, resolve_agent
        from arvex_server import loop_plan
        from arvex_server.agent_graph import revision
        from arvex_server.settings import ArvexError

        created = wnodes.create(self.agent, "format-reply", loop=True)
        source = created["source"].replace('request["payload"]["inputs"]["value"]',
                                           '"Formatted: " + request["payload"]["inputs"]["value"]')
        wnodes.save(self.agent, "format-reply", source, created["revision"], loop=True)
        installed = wnodes.install(self.agent, "format-reply", loop=True)
        self.assertNotIn(installed["kind"], definition.catalog(self.agent))
        agent = resolve_agent(str(self.agent))
        graph = loop_plan.read_graph(self.agent)
        expected = revision(graph)
        graph["nodes"].append({"id": "format", "type": installed["kind"], "output": "value", "x": 300, "y": 90})
        graph["edges"].append({"from": "format", "out": "next", "to": "reply"})
        action = next(edge for edge in graph["edges"] if edge["out"] == "action")
        action["to"] = "format"
        with self.assertRaises(ArvexError):
            persist(agent, graph, None, expected)
        action["to"] = "tool"
        next(edge for edge in graph["edges"] if edge["out"] == "final")["to"] = "format"
        persist(agent, graph, None, expected)
        result = subprocess.run([sys.executable, "-m", "arvex", "loop", "--agent", str(self.agent), "--json", "run",
                                 "--demo", "-m", "loop fixture"], text=True, capture_output=True, check=True, timeout=30)
        self.assertEqual(json.loads(result.stdout)["answer"], "Formatted: Offline demo: loop fixture")

    def test_scaffold_and_active_resource_selection(self):
        manifest = json.loads((self.agent / "agent.json").read_text())
        self.assertEqual(manifest["resources"], {
            "workflow": "workflow/workflow.json", "loop": "loops/default.json",
            "context": "context/default.json", "guardrails": "guardrails/default.json",
        })
        self.assertTrue(all((self.agent / relative).is_file() for relative in manifest["resources"].values()))
        self.cli("--name", "tool-run", "create", "--template", "model-tool")
        self.cli("select", "tool-run")
        self.assertEqual(self.cli("list")["active"], "tool-run")
        result = self.cli("run", "--demo", "--inputs", '{"value":"chosen workflow"}')
        self.assertEqual(result["outputs"], {"value": "chosen workflow"})
        command = [sys.executable, "-m", "arvex", "loop", "--agent", str(self.agent), "--json"]
        common = {"text": True, "capture_output": True, "check": True, "timeout": 30}
        subprocess.run([*command, "--name", "simple", "create", "--template", "basic-llm"], **common)
        subprocess.run([*command, "select", "simple"], **common)
        result = subprocess.run([*command, "run", "--demo", "-m", "loop fixture"], **common)
        self.assertEqual(json.loads(result.stdout)["answer"], "Offline demo: loop fixture")
        self.assertEqual(json.loads((self.agent / "agent.json").read_text())["resources"]["loop"], "loops/simple.json")

    def test_workflow_agent_node_uses_named_agents_guardrails(self):
        worker = self.root / "agents" / "reviewer"
        worker.mkdir(parents=True)
        scaffold_agent(worker, "reviewer")
        document = definition.template("agent")
        document["nodes"][1]["settings"]["agent"] = "reviewer"
        self.save(document)
        (worker / "guardrails" / "default.json").write_text(json.dumps({"version": 1, "max_input_chars": 4}))
        flags = ("--workspace", str(self.root), "run", "--demo", "--inputs")
        rejected = self.cli(*flags, '{"value":"too long"}', status=1)
        self.assertIn("guardrail limit", rejected["error"])
        completed = self.cli(*flags, '{"value":"pass"}')
        self.assertEqual(completed["outputs"], {"value": "Offline demo: pass"})
        events = self.cli("--workspace", str(self.root), "trace", completed["run_id"])
        self.assertTrue(any(event.get("agent") == "reviewer" for event in events))

    def test_cli_trace_approval_resume_and_layout_revision(self):
        document = definition.template("agent")
        document["nodes"] = [node("start", "Start"), node("gate", "Approval", prompt="Proceed with the fixture?"),
                             node("approved", "End"), node("denied", "End")]
        document["edges"] = [edge("start-gate", "start", "gate"),
                             edge("yes", "gate", "approved", when={"ref": "output.approved"}),
                             edge("no", "gate", "denied", **{"default": True})]
        self.save(document)
        paused = self.cli("run", "--demo", "--inputs", '{"value":"check"}', status=3)
        approvals = self.cli("approvals")
        self.assertEqual(approvals[0]["id"], paused["approval"]["id"])
        self.assertEqual(self.cli("trace", paused["run_id"])[-2]["type"], "approval_pending")
        self.cli("layout", "edge", "yes", '[{"x":77,"y":44},{"x":21,"y":42},{"x":100,"y":110}]')
        self.cli("approve", paused["approval"]["id"], "allow")
        result = self.cli("resume", paused["run_id"])
        self.assertEqual(result["outputs"], {"value": "check"})
        events = self.cli("trace", paused["run_id"])
        self.assertEqual([event["edge"] for event in events if event["type"] == "edge_taken"], ["start-gate", "yes"])
        self.assertEqual(sum(event["type"] == "approval_pending" for event in events), 1)
        self.cli("resume", paused["run_id"], status=1)

    def test_cycle_steps_and_agent_turn_limits_are_independent(self):
        self.cli("create", "--template", "agent")
        document = definition.read(self.agent)
        document["nodes"][1]["settings"]["max_turns"] = 1
        self.save(document)
        result = self.cli("run", "--demo", "--inputs", '{"value":"regression"}', status=1)
        self.assertEqual(result["limit"], "agent_turns")
        document["limits"]["steps"] = 1
        self.save(document)
        result = self.cli("run", "--demo", "--inputs", '{"value":"regression"}', status=1)
        self.assertEqual(result["limit"], "workflow_steps")
        loop = definition.template("model-tool")
        loop["limits"]["cycle_iterations"] = 1
        self.save(loop)
        result = self.cli("run", "--demo", "--inputs", '{"value":"regression"}', status=1)
        self.assertEqual(result["limit"], "cycle_iterations")

    def test_fanout_state_conflicts_policy_and_nested_subworkflow(self):
        document = definition.template("agent")
        left, right = node("left", "Transform", expression={"ref": "input.value"}), node("right", "Transform", expression={"ref": "input.value"})
        left["assign"], right["assign"] = {"winner": "left"}, {"winner": "right"}
        join = node("merge", "Join", policy="all", conflicts="error")
        end = node("end", "End")
        end["bindings"] = {"value": {"ref": "state.winner"}}
        document["nodes"] = [node("start", "Start"), node("split", "Fan-out", join="merge"), left, right, join, end]
        document["edges"] = [edge("start-split", "start", "split"), edge("split-left", "split", "left"),
                             edge("split-right", "split", "right"), edge("left-merge", "left", "merge"),
                             edge("right-merge", "right", "merge"), edge("merge-end", "merge", "end")]
        self.assertFalse(definition.validate(document))
        self.save(document)
        self.assertIn("conflicting state", self.cli("run", "--demo", "--inputs", '{"value":"fixture"}', status=1)["error"])
        join["settings"]["conflicts"] = "last"
        self.save(document)
        result = self.cli("run", "--demo", "--inputs", '{"value":"fixture"}')
        self.assertEqual(result["outputs"]["value"], "right")
        self.save(document, "nested")
        parent = definition.template("agent")
        parent["nodes"][1].update(type="Subworkflow", settings={"name": "nested"})
        parent["edges"][0]["in"] = "value"
        self.save(parent)
        self.assertEqual(self.cli("run", "--demo", "--inputs", '{"value":"fixture"}')["outputs"]["value"], "right")

    def test_api_drafts_compatible_ports_and_conflicting_revisions(self):
        from fastapi.testclient import TestClient
        from arvex.workbench import workspace_app

        self.cli("create", "--template", "agent")
        endpoint = "/v1/agents/worker/workflow"
        with TestClient(workspace_app(self.agent, "workflow-fixture", demo=True),
                        headers={"Authorization": "Bearer workflow-fixture"}) as client:
            response = client.get(endpoint)
            self.assertEqual(response.status_code, 200, response.text)
            current = response.json()
            document = current["document"]
            prior = current["revision"]
            document["edges"][0]["in"] = "wrong"
            result = client.put(endpoint, json={"document": document, "revision": prior})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertTrue(any("Incompatible" in item["message"] for item in result.json()["diagnostics"]))
            self.cli("validate", status=1)
            document["edges"][0]["in"] = "message"
            self.assertEqual(client.put(endpoint, json={"document": document, "revision": prior}).status_code, 409)
            result = client.put(endpoint, json={"document": document, "revision": result.json()["revision"]})
            self.assertEqual(result.status_code, 200)
            self.assertFalse(result.json()["diagnostics"])
            response = client.post(endpoint + "/run", json={"inputs": {"value": "fixture"}, "demo": True})
            events = [json.loads(line) for line in response.text.splitlines()]
            self.assertEqual(events[-1]["result"]["outputs"], {"value": "Offline demo: fixture"})
