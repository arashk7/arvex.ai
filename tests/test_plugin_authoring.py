"""A workbench draft can be edited, fixture-tested, then installed."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from arvex.workbench import workspace_app
from arvex_server.registry import scaffold_agent


class PluginAuthoringTests(unittest.TestCase):
    def test_edit_test_install_and_duplicate_protection(self):
        with TemporaryDirectory() as temporary, patch.dict("os.environ", {"ARVEX_REGISTRY": temporary + "/registry"}):
            root = Path(temporary) / "agent"
            root.mkdir()
            scaffold_agent(root, "worker")
            headers = {"Authorization": "Bearer plugin-fixture"}
            with TestClient(workspace_app(root, "plugin-fixture", demo=True), headers=headers) as client:
                path = "/v1/agents/worker/studio/plugin-drafts"
                request = {"name": "references", "template": "knowledge"}
                response = client.post(path, json=request)
                self.assertEqual(response.status_code, 200, response.text)
                created = response.json()
                self.assertEqual(client.post(path, json=request).status_code, 400)
                resource = path + "/references"
                source = created["source"].replace("component-reference", "fixture-reference")
                data = {"source": source, "revision": created["revision"]}
                self.assertEqual(client.put(resource, json=data).status_code, 200)
                self.assertEqual(client.put(resource, json=data).status_code, 409)
                with patch("arvex_server.plugin_runtime.plugin_worker", return_value=[]) as worker:
                    fixture = client.post(resource + "/test", json={"payload": {"query": "example"}})
                    self.assertEqual(fixture.json(), {"result": []})
                    self.assertEqual(worker.call_args.args[3]["stage"], "retrieve")
                result = client.post(resource + "/install", json={})
                self.assertEqual(result.status_code, 200, result.text)
                self.assertEqual(result.json()["name"], "references")
