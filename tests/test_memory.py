"""Memory regressions for the retained SQLite indexing and retrieval code."""

import sqlite3
import unittest
from unittest.mock import Mock

from arvex_server.memory import chat_context, compact_history


class MemoryTests(unittest.TestCase):
    def database(self, turns):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE turns (id INTEGER PRIMARY KEY, message TEXT NOT NULL, answer TEXT NOT NULL)")
        db.executemany("INSERT INTO turns(message, answer) VALUES (?, ?)", turns)
        return db

    def test_exact_and_fuzzy_recall_without_losing_turns(self):
        turns = [("ornithology", "The research reference number is BLUE-47.")]
        turns.extend((f"Unrelated note {index}", "Acknowledged.") for index in range(12))
        db = self.database(turns)
        provider = Mock()
        provider.step.return_value = {"status": "final", "text": "A short recap."}
        _, exact = chat_context(db, "ornithology", summary_provider=provider)
        _, fuzzy = chat_context(db, "ornitholgy", summary_provider=None)
        self.assertIn("ornithology", [passage["text"] for passage in exact["passages"]])
        recalled = next(passage for passage in fuzzy["passages"] if passage["text"] == "ornithology")
        self.assertIn("BLUE-47", recalled["assistant_context"])
        self.assertEqual(fuzzy["recap"], "A short recap.")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM turns").fetchone()[0], len(turns))

    def test_invalid_structured_recap_falls_back_to_saved_history(self):
        db = self.database([("Preserve this history", "Original answer")] * 11)
        provider = Mock()
        provider.step.return_value = {"status": "final", "text": "INVALID RECAP", "unexpected": True}
        _, recall = chat_context(db, "Continue", summary_provider=provider)
        self.assertIn("Preserve this history", recall["recap"])
        self.assertNotIn("INVALID RECAP", recall["recap"])

    def test_large_turns_are_bounded_and_middle_is_retrievable(self):
        answer = "prefix " * 650 + "  reference BLUE-47  " + "suffix " * 650
        db = self.database([("The reference is in the middle.", answer), ("q" * 12_000, "r" * 12_000)])
        recent, recall = chat_context(db, "Find reference BLUE-47", summary_provider=None)
        self.assertLessEqual(sum(len(user) + len(reply) for _, user, reply in recent), 20_000)
        self.assertTrue(any("reference BLUE-47" in item["text"] for item in recall["passages"]))
        self.assertEqual(db.execute("SELECT answer FROM turns WHERE id=1").fetchone()[0], answer)

    def test_manual_compaction_keeps_transcript_and_recall(self):
        turns = [("Find the osprey", "Field reference BLUE-47."), ("Record the decision", "Keep recording sightings.")]
        db = self.database(turns)
        with db:
            self.assertEqual(compact_history(db), 2)
            self.assertEqual(compact_history(db), 0)
            recent, memory = chat_context(db, "osprey", summary_provider=None)
        self.assertEqual(recent, [])
        self.assertIn("BLUE-47", memory["recap"])
        self.assertEqual(db.execute("SELECT message, answer FROM turns ORDER BY id").fetchall(), turns)
