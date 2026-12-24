from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from starlette.testclient import TestClient

from arvex_server.agent import load_agent, load_package_agent
from arvex_server.approval_store import ApprovalPending, ApprovalStore
from arvex_server.project_config import sandbox_configuration, update_sandbox_configuration
from arvex_server.registry import Registry, package, scaffold_agent, scaffold_plugin, set_plugin
from arvex_server.server import create_app
from arvex_server.settings import ArvexError, read_json, write_json


class PackageTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "agent"
        self.plugin = self.root / "plugin"
        self.source.mkdir()
        self.plugin.mkdir()
        self.environment = patch.dict("os.environ", {"ARVEX_REGISTRY": str(self.root / "registry")})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.registry = Registry()
        scaffold_agent(self.source, "research", "Summarize the supplied material.")

    def test_scaffold_install_and_failed_upgrade_preserve_runtime(self):
        with self.assertRaisesRegex(ArvexError, "overwrite"):
            scaffold_agent(self.source, "other", "Different.")
        (self.source / "state").mkdir()
        (self.source / "state" / "accidental.log").write_text("private")
        self.registry.install(self.source)
        agent = load_package_agent(self.registry.locate("agent", "research"))
        self.assertFalse((agent.path / "state").exists())
        self.assertFalse((agent.package_runtime / "memory").exists())
        agent.chat("Keep this turn.", demo=True)
        update_sandbox_configuration(agent.path, {"enabled": True})
        self.assertTrue((agent.package_runtime / "memory" / "memory.sqlite").is_file())
        before = agent.history()
        path = self.source / "agent.json"
        manifest = read_json(path)
        write_json(path, {**manifest, "version": "0.2.0"})
        with self.assertRaisesRegex(ArvexError, "--upgrade"):
            self.registry.install(self.source)
        (self.source / "instructions.md").unlink()
        with self.assertRaisesRegex(ArvexError, "Missing package file"):
            self.registry.install(self.source, upgrade=True)
        self.assertEqual(self.registry.locate("agent", "research"), agent.path)
        (self.source / "instructions.md").write_text("New guidance.")
        self.registry.install(self.source, upgrade=True)
        upgraded = load_package_agent(self.registry.locate("agent", "research"))
        self.assertEqual(upgraded.instructions, "New guidance.")
        self.assertEqual(upgraded.history(), before)
        self.assertEqual(upgraded.package_runtime, agent.package_runtime)
        self.assertTrue(sandbox_configuration(upgraded.path)["enabled"])

    def test_plugin_settings_and_workflow_are_shared_with_gui_and_cli(self):
        scaffold_plugin(self.plugin, "source_ranker")
        self.registry.install(self.plugin)
        self.registry.install(self.source)
        path = self.registry.locate("agent", "research")
        with TestClient(create_app(path, "fixture", "test", demo=True, gui=True), headers={"Authorization": "Bearer fixture"}) as gui:
            base = "/v1/agents/research"
            self.assertEqual(gui.get("/v1/agents").json(), {"agents": ["research"]})
            activated = gui.put(base + "/plugins/source_ranker", json={"enabled": True, "settings": {"limit": 2}})
            self.assertEqual(activated.status_code, 200, activated.text)
            self.assertEqual(read_json(path / "agent.json")["plugins"]["source_ranker"]["settings"], {"limit": 2})
            instructions = gui.patch(base + "/config", json={"instructions": "Browser changes, terminal reads."})
            self.assertEqual(instructions.status_code, 200, instructions.text)
            self.assertEqual(load_agent("research", path).instructions, "Browser changes, terminal reads.")
            graph = gui.get(base + "/graph").json()
            self.assertEqual(gui.put(base + "/graph", json=graph).status_code, 200)
            self.assertTrue((path / "workflows" / "default.json").is_file())
            with patch("arvex_server.plugin_runtime.plugin_worker", return_value=["alpha", "beta"]):
                result = gui.post(base + "/chat/stream", json={"message": '/tool source_ranker/rank {"query":"alpha","sources":["beta","alpha"]}'})
            self.assertEqual(result.status_code, 200, result.text)
            self.assertIn('"type": "progress"', result.text)
            self.assertIn('"type": "final"', result.text)
            self.assertIn("alpha", result.text)

    def test_durable_preflight_approval_resumes_the_exact_request(self):
        scaffold_plugin(self.plugin, "reviewer")
        path = self.plugin / "plugin.json"
        manifest = read_json(path)
        manifest.update(capabilities=["input"], entry_points={"input": "arvex_reviewer:call"}, tools={})
        write_json(path, manifest)
        self.registry.install(self.plugin)
        agent = load_package_agent(self.source)
        set_plugin(agent, "reviewer", enabled=True)
        with patch("arvex_server.plugin_runtime.plugin_worker", return_value={"decision": "approve"}):
            with self.assertRaises(ApprovalPending):
                agent.chat("Review this prompt.", demo=True, message_id="resume")
            store = ApprovalStore(load_package_agent(self.source))
            first = store.pending()[0]
            store.decide(first["id"], True)
            with self.assertRaises(ApprovalPending):
                agent.chat("Different prompt.", demo=True, message_id="different")
            self.assertIn("Review this prompt.", agent.chat("Review this prompt.", demo=True, message_id="resume"))
            with self.assertRaisesRegex(ArvexError, "no longer pending"):
                store.decide(first["id"], True)

    def test_sqlite_knowledge_retrieval_supplies_source_and_refreshes(self):
        root = self.source / "knowledge"
        root.mkdir()
        document = root / "forest.md"
        document.write_text("Mangroves grow in tropical coastal wetlands.")
        agent = load_package_agent(self.source)
        provider = Mock(model="fixture", last_usage={})
        provider.step.return_value = {"status": "final", "path": "", "content": "", "text": "Done."}
        with patch.object(type(agent), "_provider", return_value=provider):
            agent.chat("Where do mangroves grow?")
            evidence = provider.step.call_args.args[1][-2]["content"]
            self.assertIn("knowledge/forest.md", evidence)
            self.assertIn("coastal wetlands", evidence)
            document.write_text("Mangroves are salt-tolerant trees.")
            agent.chat("Describe mangroves.")
            self.assertIn("salt-tolerant", provider.step.call_args.args[1][-2]["content"])

    def test_invalid_plugin_update_does_not_replace_the_installed_version(self):
        scaffold_plugin(self.plugin, "source_ranker")
        self.registry.install(self.plugin)
        before = self.registry.locate("plugin", "source_ranker")
        path = self.plugin / "plugin.json"
        data = read_json(path)
        write_json(path, {**data, "version": "0.2.0", "api_version": 999})
        with self.assertRaisesRegex(ArvexError, "Incompatible plugin API"):
            self.registry.install(self.plugin, upgrade=True)
        self.assertEqual(self.registry.locate("plugin", "source_ranker"), before)
        write_json(path, {**data, "version": "0.2.0"})
        (self.plugin / "src/arvex_source_ranker/__init__.py").write_text("def bad syntax")
        with self.assertRaisesRegex(ArvexError, "Invalid Python source"):
            self.registry.install(self.plugin, upgrade=True)
        self.assertEqual(self.registry.locate("plugin", "source_ranker"), before)
        (self.plugin / "agent.json").write_text("{}")
        with self.assertRaisesRegex(ArvexError, "Ambiguous package"):
            package(self.plugin)
