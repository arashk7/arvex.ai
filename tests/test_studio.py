from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest
from unittest.mock import patch

from starlette.testclient import TestClient

from arvex_server.agent import load_agent, load_package_agent
from arvex_server.models import connection_key
from arvex_server.registry import Registry, package, scaffold_agent
from arvex_server.server import create_app
from arvex_server.settings import ArvexError, read_json, write_json
from arvex_server.studio import catalog, studio_source, update_component


AUTH = {"Authorization": "Bearer fixture"}


class StudioTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "library" / "workbench"
        self.source.mkdir(parents=True)
        self.project = self.root / "project"
        self.project.mkdir()
        environment = patch.dict("os.environ", {"ARVEX_REGISTRY": str(self.root / "registry")})
        environment.start()
        self.addCleanup(environment.stop)
        scaffold_agent(self.source, "workbench", "Keep to the user's requested scope.")

    def app(self, project):
        return TestClient(create_app(project, "fixture", "test", demo=True, gui=True), headers=AUTH)

    def test_templates_copy_with_agent_and_attachment_controls_runtime(self):
        agent = load_package_agent(self.source)
        templates = {entry["id"]: entry for entry in catalog()}
        for kind, entry in templates.items():
            update_component(agent, f"{kind}.example", name="Example", source=entry["template"])
        hand_written = self.source / "components" / "loop" / "from_disk.py"
        hand_written.write_text(templates["loop"]["template"])
        state = update_component(agent, "loop.example", active=True)
        self.assertIn("loop.from_disk", {item["id"] for item in state["components"]})
        state = update_component(agent, "loop.from_disk", active=True)
        self.assertEqual([item["id"] for item in state["components"] if item["active"]], ["loop.from_disk"])
        code = studio_source(agent, "loop.from_disk")
        with self.assertRaisesRegex(ArvexError, "syntax"):
            update_component(agent, "loop.from_disk", source="def !", revision=code["revision"])
        self.assertEqual(studio_source(agent, "loop.from_disk"), code)
        result = Registry().install(self.source)
        installed = Registry().locate("agent", "workbench")
        self.assertEqual(result[0], "agent")
        self.assertTrue((installed / "components" / "loop" / "from_disk.py").is_file())
        self.assertEqual(package(installed)[0], "agent")
        with patch("arvex_server.plugin_runtime.plugin_worker", return_value={"decision": "stop", "message": "Loop stopped on demand."}) as worker:
            self.assertEqual(load_package_agent(installed).chat("Run", demo=True), "Loop stopped on demand.")
        self.assertEqual(worker.call_args.args[-1]["stage"], "loop")
        self.assertEqual(worker.call_args.args[-1]["payload"], {"step": 1, "operation": "continue"})

    def test_context_allocations_change_model_inputs(self):
        base = "/v1/agents/workbench"
        knowledge = self.source / "knowledge" / "fixture.md"
        knowledge.parent.mkdir(exist_ok=True)
        knowledge.write_text("Allocation marker: a walrus is the fixture.\n")
        requests = []

        class InspectProvider:
            def step(self, instructions, messages, draft, **options):
                requests.append((instructions, messages))
                return {"status": "final", "text": "Fixture response"}

        with self.app(self.source) as studio, patch("arvex_server.agent.Agent._provider", return_value=InspectProvider()):
            self.assertEqual(studio.get(base + "/studio/knowledge").json()["documents"][0]["name"], "fixture.md")
            self.assertIn("walrus", studio.get(base + "/studio/knowledge", params={"document": "fixture.md"}).json()["preview"])
            self.assertEqual(studio.post(base + "/chat", json={"message": "Earlier conversation marker"}).status_code, 200)
            runtime = base + "/studio/runtime"
            invalid = studio.put(runtime, json={"layout": {"capacity": 16_000,
                                  "volumes": [{"kind": "knowledge", "size": 12_001}]}})
            self.assertEqual(invalid.status_code, 400, invalid.text)
            included = {"capacity": 16_000, "volumes": [{"kind": "knowledge", "size": 1200}, {"kind": "history", "size": 800}]}
            response = studio.put(runtime, json={"layout": included})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertTrue(response.json()["context_configured"])
            self.assertEqual(studio.post(base + "/chat", json={"message": "Find the walrus fixture"}).status_code, 200)
            self.assertIn("Earlier conversation marker", json.dumps(requests[-1][1]))
            self.assertIn("Allocation marker", json.dumps(requests[-1][1]))
            self.assertEqual(studio.put(runtime, json={"layout": {"capacity": 18_000, "volumes": []}}).status_code, 200)
            self.assertEqual(studio.post(base + "/chat", json={"message": "Look up the walrus"}).status_code, 200)
            instructions, messages = requests[-1]
            self.assertIn("requested scope", instructions)
            self.assertEqual(messages, [{"role": "user", "content": "Look up the walrus"}])
            self.assertEqual(read_json(self.source / "agent.json")["context_limit"], 18_000)

    def test_studio_knowledge_editor_preserves_concurrent_changes(self):
        path = "/v1/agents/workbench/studio/knowledge"
        with self.app(self.source) as studio:
            created = studio.put(path, json={"name": "notes.md", "text": "first draft"})
            self.assertEqual(created.status_code, 200, created.text)
            revision = created.json()["revision"]
            update = studio.put(path, json={"name": "notes.md", "text": "second draft", "revision": revision})
            self.assertEqual(update.status_code, 200, update.text)
            stale = studio.put(path, json={"name": "notes.md", "text": "stale draft", "revision": revision})
            self.assertEqual(stale.status_code, 409, stale.text)
            invalid = studio.put(path, json={"name": "../notes.md", "text": "invalid"})
            self.assertEqual(invalid.status_code, 400, invalid.text)
            self.assertEqual((self.source / "knowledge" / "notes.md").read_text(), "second draft")

    def test_loop_requires_compatible_connections_and_changes_next_run(self):
        base = "/v1/agents/workbench"
        with self.app(self.source) as studio:
            state = studio.get(base + "/studio").json()
            graph = state["loop"]
            payload = {"graph": graph, "revision": state["loop_revision"]}
            edge = next(item for item in graph["edges"] if item["out"] == "draft")
            edge["to"] = "reply"
            self.assertEqual(studio.put(base + "/studio/loop", json=payload).status_code, 400)
            graph["edges"].remove(edge)
            self.assertEqual(studio.put(base + "/studio/loop", json=payload).status_code, 400)
            graph["nodes"].append({"id": "stop", "x": 400, "y": 430, "message": "Stopped after the draft."})
            graph["edges"].append({**edge, "to": "stop"})
            response = studio.put(base + "/studio/loop", json=payload)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(studio.put(base + "/studio/loop", json=payload).status_code, 409)
            self.assertEqual(studio.post(base + "/chat", json={"message": "Draft briefly"}).json()["answer"], "Stopped after the draft.")
        Registry().install(self.source)
        installed = Registry().locate("agent", "workbench")
        self.assertEqual(load_package_agent(installed).chat("Check package", demo=True), "Stopped after the draft.")

    def test_loop_reviews_tool_before_dispatch(self):
        from arvex_server.loop_plan import default_graph
        from arvex_server.plugin_runtime import PluginSet

        agent = load_package_agent(self.source)
        template = next(entry for entry in catalog() if entry["id"] == "tools")
        attached = update_component(agent, "tools.sample", source=template["template"], active=True)
        graph = default_graph()
        graph["nodes"].extend([{"id": "review", "x": 540, "y": 200}, {"id": "stop", "x": 520, "y": 520, "message": "Tool declined."}])
        next(edge for edge in graph["edges"] if edge["out"] == "action")["to"] = "review"
        graph["edges"] += [{"from": "review", "out": "approved", "to": "tool"}, {"from": "review", "out": "denied", "to": "stop"}]
        with self.app(self.source) as studio:
            response = studio.put("/v1/agents/workbench/studio/loop", json={"graph": graph, "revision": attached["loop_revision"]})
            self.assertEqual(response.status_code, 200, response.text)
        extensions = PluginSet(read_json(self.source / "agent.json"), project=self.source, definition=self.source)
        tool = next(iter(extensions.tools()))
        arguments = json.dumps({"text": "review fixture"})
        checked = []

        def confirm(request):
            checked.append(request)
            return len(checked) == 2

        with patch.object(PluginSet, "call_tool", return_value="Tool ran") as action:
            self.assertEqual(agent.chat(f"/tool {tool} {arguments}", demo=True, confirm_tool_access=confirm), "Tool declined.")
            action.assert_not_called()
            self.assertIn("Tool ran", agent.chat(f"/tool {tool} {arguments}", demo=True, confirm_tool_access=confirm))
            action.assert_called_once_with(tool, arguments)
        self.assertTrue(all(request.operation == "loop_review" and tool in request.content for request in checked))

    def test_project_instances_share_definition_but_isolate_chat_and_arguments(self):
        base = "/v1/agents/workbench"
        with self.app(self.source) as studio:
            self.assertEqual(studio.get("/v1/workbench/mode").json(), {"mode": "studio", "agent": "workbench"})
            published = studio.put(base + "/studio/arguments", json={"arguments": {
                "style": {"type": "choice", "label": "Style", "default": "brief", "choices": ["brief", "full"]}}})
            self.assertEqual(published.status_code, 200, published.text)
            template = next(entry for entry in published.json()["sections"] if entry["id"] == "context")
            response = studio.put(base + "/studio/components/context.reader", json={"name": "Reader", "source": template["template"], "active": True})
            self.assertEqual(response.status_code, 200, response.text)
        Registry().install(self.source)
        connections = self.project / ".arvex"
        connections.mkdir()
        provider_settings = {"model": "default-fixture", "credentials": {}}
        provider_settings["model_tiers"] = {connection_key(provider_settings): {
            "fast": "fast-fixture", "balanced": "default-fixture", "advanced": "advanced-fixture"}}
        write_json(connections / "config.json", provider_settings)
        with self.app(self.project) as gui:
            self.assertEqual(gui.get("/v1/workbench/mode").json(), {"mode": "project"})
            library = gui.post("/v1/workbench/agent-library/folders", json={"path": str(self.source.parent)}).json()
            self.assertEqual({item["origin"] for item in library["agents"]}, {"installed", "directory"})
            for x in (100, 300):
                placed = gui.post("/v1/workbench/placements", json={"source": "installed-workbench", "x": x, "y": 20})
                self.assertEqual(placed.status_code, 201, placed.text)
            self.assertEqual(gui.get("/v1/agents").json(), {"agents": ["workbench", "workbench-2"]})
            saved = gui.put(base + "/properties", json={"model": "fast-fixture", "arguments": {"style": "full"}, "disabled_channels": ["client"]})
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json()["values"], {"style": "full"})
            self.assertEqual(saved.json()["model"], "fast-fixture")
            other = gui.get("/v1/agents/workbench-2/properties").json()
            self.assertEqual(other["values"], {"style": "brief"})
            self.assertEqual(other["disabled_channels"], [])
            self.assertEqual(gui.put(base + "/placement", json={"x": -100, "y": 70}).json(), {"x": -100, "y": 70})
            self.assertEqual(gui.get("/v1/workbench").json()["agents"][0]["placement"], {"x": -100, "y": 70})
            with patch("arvex_server.plugin_runtime.plugin_worker", return_value="Evidence") as worker:
                self.assertEqual(gui.post(base + "/chat", json={"message": "First instance"}).status_code, 200)
                self.assertEqual(worker.call_args.args[-1]["arguments"], {"style": "full"})
            self.assertEqual(gui.get("/v1/agents/workbench-2/history").json()["messages"], [])
            manifest = read_json(Registry().locate("agent", "workbench") / "agent.json")
            self.assertEqual(manifest["arguments"]["style"]["default"], "brief")
        with patch.dict("os.environ", {"OPENAI_API_KEY": "fixture"}), patch("arvex_server.agent.OpenAIProvider") as provider:
            load_agent("workbench", self.project)._provider(False, model_tier="advanced")
            self.assertEqual(provider.call_args.args[0], "fast-fixture")
        self.assertNotEqual(load_agent("workbench", self.project).memory_dir, load_agent("workbench-2", self.project).memory_dir)

    def test_a_missing_external_definition_does_not_block_the_project_workbench(self):
        with self.app(self.project) as gui:
            directory = gui.post("/v1/workbench/agent-library/folders", json={"path": str(self.source.parent)}).json()
            source = directory["agents"][0]["id"]
            placed = gui.post("/v1/workbench/placements", json={"source": source, "x": 12, "y": 17})
            self.assertEqual(placed.status_code, 201)
        self.source.rename(self.source.with_name("moved"))
        with self.app(self.project) as gui:
            state = gui.get("/v1/workbench").json()["agents"][0]
            self.assertEqual((state["agent"], state["status"]), ("workbench", "disconnected"))
            self.assertEqual(gui.get("/v1/workbench/usage").status_code, 200)
            self.assertEqual(gui.get("/v1/agents/workbench/studio").status_code, 400)
