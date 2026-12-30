"""Daily schedules preserve occurrence identity across DST and worker restarts."""

from datetime import datetime, time, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from arvex.cli import main
from arvex.config import create_agent
from arvex.schedule import ScheduleStore, due_slot
from arvex_server.settings import write_json


class ScheduleTests(unittest.TestCase):
    def test_timezone_gap_and_fold(self):
        berlin = ZoneInfo("Europe/Berlin")
        self.assertIsNone(due_slot(datetime(2026, 3, 29, 10, tzinfo=timezone.utc), time(2, 30), berlin))
        for hour in (0, 1):
            self.assertEqual(due_slot(datetime(2026, 10, 25, hour, 31, tzinfo=timezone.utc), time(2, 30), berlin),
                             "2026-10-25")

    def test_restart_does_not_repeat_an_occurrence(self):
        with TemporaryDirectory() as temporary, patch.dict("os.environ", {"ARVEX_REGISTRY": temporary + "/registry"}):
            root = Path(temporary)
            create_agent("worker", root)
            self.assertEqual(main(["schedule", "add", "daily", "--at", "07:00", "--timezone", "UTC",
                                   "--agent", str(root), "--workflow", "workflow", "--workspace", str(root),
                                   "--inputs", '{"value":"schedule fixture"}']), 0)
            now = datetime(2026, 12, 29, 7, tzinfo=timezone.utc)
            store = ScheduleStore()
            identifier, = store.tick(now)
            state = store.state()
            self.assertEqual(state["runs"][identifier]["status"], "completed")
            state["runs"][identifier]["status"] = "running"
            write_json(store.path, state)
            reopened = ScheduleStore()
            self.assertEqual(reopened.tick(now), [])
            self.assertEqual(reopened.state()["runs"][identifier]["status"], "interrupted")

    def test_paused_schedule_skips_overlap_and_cancels_checkpoint(self):
        from arvex import workflow_definition, workflow_runtime
        from arvex.config import load_agent
        from arvex_server.settings import ArvexError

        with TemporaryDirectory() as temporary, patch.dict("os.environ", {"ARVEX_REGISTRY": temporary + "/registry"}):
            root = Path(temporary)
            create_agent("worker", root)
            document = workflow_definition.read(root)
            revision = workflow_definition.revision(document)
            document["nodes"][1].update(type="Approval", settings={"prompt": "Approve the scheduled task?"})
            document["edges"][0]["in"] = "value"
            workflow_definition.save(root, document, revision)
            self.assertEqual(main(["schedule", "add", "daily", "--at", "07:00", "--timezone", "UTC",
                                   "--agent", str(root), "--workflow", "workflow", "--workspace", str(root),
                                   "--inputs", '{"value":"schedule fixture"}']), 0)
            store = ScheduleStore()
            identifier, = store.tick(datetime(2026, 12, 29, 7, tzinfo=timezone.utc))
            paused = store.state()["runs"][identifier]
            self.assertEqual(paused["status"], "paused")
            skipped, = store.tick(datetime(2026, 12, 30, 7, tzinfo=timezone.utc))
            self.assertEqual(store.state()["runs"][skipped]["status"], "skipped")
            store.cancel(identifier)
            self.assertEqual(store.state()["runs"][identifier]["status"], "cancelled")
            self.assertEqual(workflow_runtime.approvals(load_agent(root)).workflow_pending(), [])
            with self.assertRaises(ArvexError):
                workflow_runtime.run(load_agent(root), workspace=root, run_id=paused["workflow_run"])
