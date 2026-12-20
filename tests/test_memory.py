import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from arvex_server import ArvexError, create_agent, load_agent


class MemoryTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.agent = create_agent("aras", self.project, config_dir=self.project / "config", file_access="none")

    def seed_transcript(self, turns):
        # Create history in the original schema, before memory tables exist.
        with self.agent._connect() as db, db:
            db.executemany("INSERT INTO turns(message, answer) VALUES (?, ?)", turns)

    def test_invalid_structured_recap_falls_back_to_saved_history(self):
        self.seed_transcript([("Preserve this history", "Original answer")] * 11)
        provider = Mock()
        provider.step.side_effect = [
            {"status": "final", "text": "INVALID RECAP", "unexpected": True},
            {"status": "final", "text": "Done"},
        ]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("Continue"), "Done")
        context = provider.step.call_args.args[1][0]["content"]
        self.assertNotIn("INVALID RECAP", context)
        self.assertIn("Preserve this history", context)

    def test_legacy_history_supports_keyword_and_fuzzy_recall_without_losing_turns(self):
        turns = [("ornithology", "The research reference number is BLUE-47.")]
        turns.extend((f"Unrelated note {index}", "Acknowledged.") for index in range(12))
        self.seed_transcript(turns)
        provider = Mock()
        provider.step.side_effect = [
            {"status": "final", "text": "A short recap."},
            {"status": "final", "text": "Exact match."},
            {"status": "final", "text": "Fuzzy match."},
        ]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("ornithology", message_id="exact"), "Exact match.")
            self.agent = load_agent("aras", self.project)
            self.assertEqual(self.agent.chat("ornitholgy"), "Fuzzy match.")
            self.assertEqual(self.agent.chat("ornithology", message_id="exact"), "Exact match.")

        exact = provider.step.call_args_list[1].args[1]
        fuzzy = provider.step.call_args_list[2].args[1]
        self.assertIn('"text": "ornithology"', exact[0]["content"])
        self.assertIn('"text": "ornithology"', fuzzy[0]["content"])
        self.assertIn('"assistant_context": "The research reference number is BLUE-47."', fuzzy[0]["content"])
        self.assertIn('"recap": "A short recap."', fuzzy[0]["content"])
        self.assertEqual(fuzzy[-1]["content"], "ornitholgy")
        self.assertEqual(provider.step.call_count, 3)
        self.assertEqual(len(self.agent.history()), 2 * (len(turns) + 2))
        self.assertEqual(self.agent.history()[0]["content"], "ornithology")
        with self.agent._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_fts WHERE memory_fts MATCH 'ornitholgy'")
                             .fetchone()[0], 0)
            self.assertGreater(db.execute("SELECT COUNT(*) FROM memory_fts WHERE memory_fts MATCH 'ornithology'")
                               .fetchone()[0], 0)

    def test_large_turns_are_bounded_and_the_middle_remains_retrievable(self):
        answer = "prefix " * 650 + "  reference BLUE-47  " + "suffix " * 650
        self.seed_transcript([("The reference is in the middle.", answer), ("q" * 12_000, "r" * 12_000)])
        provider = Mock()
        provider.step.side_effect = [ArvexError("Recap unavailable"), {"status": "final", "text": "Found."}]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.assertEqual(self.agent.chat("Find reference BLUE-47"), "Found.")

        archived, user, assistant, latest = provider.step.call_args.args[1]
        self.assertIn("reference BLUE-47", archived["content"])
        self.assertIn("The reference is in the middle.", archived["content"])
        self.assertLessEqual(len(user["content"]) + len(assistant["content"]), 20_000)
        self.assertEqual(latest["content"], "Find reference BLUE-47")
        self.assertEqual(self.agent.history()[1]["content"], answer)

    def test_compaction_reuses_the_saved_recap_and_summarizes_only_newly_archived_turns(self):
        self.seed_transcript([(f"Original question {index}", f"Original answer {index}") for index in range(11)])
        provider = Mock()
        provider.step.side_effect = [
            {"status": "final", "text": text}
            for text in ("First recap", "Answer 1", "Answer 2", "Answer 3", "Updated recap", "Answer 4")
        ]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            for index in range(1, 5):
                self.assertEqual(self.agent.chat(f"Question {index}"), f"Answer {index}")

        second_compaction = json.loads(provider.step.call_args_list[4].args[1][0]["content"])
        self.assertEqual(second_compaction["prior_recap"], "First recap")
        self.assertEqual([turn["user"] for turn in second_compaction["turns"]],
                         ["Original question 3", "Original question 4", "Original question 5"])
        self.assertIn('"recap": "Updated recap"', provider.step.call_args.args[1][0]["content"])

    def test_failed_turn_rolls_back_archive_and_retry_indexes_it_once(self):
        self.seed_transcript([("legacy searchable text", "Old answer.")] * 11)
        provider = Mock()
        provider.step.side_effect = [{"status": "final", "text": "Summary."}, ArvexError("Chat failed")]
        with patch.object(type(self.agent), "_provider", return_value=provider):
            with self.assertRaisesRegex(ArvexError, "Chat failed"):
                self.agent.chat("searchable", message_id="retry")
        self.assertEqual(len(self.agent.history()), 22)
        with self.agent._connect() as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name = 'memory_state'").fetchone())

        self.assertEqual(self.agent.chat("searchable", demo=True, message_id="retry"), "Offline demo: searchable")
        with self.agent._connect() as db:
            self.assertEqual(db.execute("SELECT archived_through FROM memory_state").fetchone()[0], 3)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_passages").fetchone()[0], 6)

    def test_clear_history_preserves_recent_and_archived_memory_and_unique_turn_ids(self):
        self.seed_transcript([("ornithology", "The research reference number is BLUE-47.")])
        self.assertEqual(self.agent.clear_history(), 1)
        self.assertEqual(self.agent.history(), [])
        self.assertEqual(load_agent("aras", self.project).history(), [])
        provider = Mock()
        provider.step.return_value = {"status": "final", "text": "The reference is BLUE-47."}
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.agent.chat("ornitholgy", message_id="new-chat")
        archived, latest = provider.step.call_args.args[1]
        self.assertIn("BLUE-47", archived["content"])
        self.assertIn('"text": "ornithology"', archived["content"])
        self.assertEqual(latest["content"], "ornitholgy")
        self.assertEqual(len(self.agent.history()), 2)
        with self.agent._connect() as db:
            from arvex_server.memory import _initialize
            _initialize(db)
            self.assertEqual(db.execute("SELECT id FROM turns").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_vec").fetchone()[0], 2)
        self.assertEqual(self.agent.clear_history(), 1)
        self.assertEqual(self.agent.clear_history(), 0)
        with self.agent._connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM memory_passages").fetchone()[0], 4)
        with patch.object(type(self.agent), "_provider", return_value=provider):
            self.agent.chat("ornithology", message_id="new-chat")
        with self.agent._connect() as db:
            self.assertEqual(db.execute("SELECT id FROM turns").fetchone()[0], 3)
        self.assertEqual(self.agent.history_revision(), 3)

    def test_clear_history_migrates_legacy_offset_memory_without_breaking_vector_recall(self):
        from arvex_server.memory import _initialize, _recall, _vector, _words

        self.seed_transcript([("ornithology", "A preserved reference: BLUE-47.")])
        with self.agent._connect() as db, db:
            _initialize(db)
            db.execute("DROP TABLE memory_passages")
            db.execute("""CREATE TABLE memory_passages (
                id INTEGER PRIMARY KEY, turn_id INTEGER NOT NULL REFERENCES turns(id),
                role TEXT NOT NULL, start INTEGER NOT NULL, size INTEGER NOT NULL
            )""")
            db.execute("INSERT INTO memory_passages VALUES (1, 1, 'user', 0, 11)")
            db.execute("INSERT INTO memory_fts(rowid, text) VALUES (1, 'ornithology')")
            db.execute("INSERT INTO memory_vec(rowid, embedding) VALUES (1, ?)", (_vector(_words("ornithology")),))
            db.execute("INSERT INTO memory_state VALUES (1, 1, 'Saved recap.')")
        self.assertEqual(self.agent.clear_history(), 1)
        with self.agent._connect() as db:
            db.execute("PRAGMA foreign_keys = ON")
            _initialize(db)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(), [])
            recalled = _recall(db, "ornitholgy")
            self.assertEqual(recalled[0]["text"], "ornithology")
            self.assertIn("BLUE-47", recalled[0]["assistant_context"])
            self.assertEqual(db.execute("SELECT recap FROM memory_state").fetchone()[0], "Saved recap.")

    def test_clearing_during_a_turn_fails_without_losing_messages(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event

        self.seed_transcript([("Keep this", "Acknowledged.")])
        with ThreadPoolExecutor(max_workers=1) as executor:
            locked, release = Event(), Event()

            def active_turn():
                with self.agent.chat_lock():
                    locked.set()
                    release.wait(5)

            future = executor.submit(active_turn)
            try:
                self.assertTrue(locked.wait(3))
                with self.assertRaisesRegex(ArvexError, "current chat turn"):
                    self.agent.clear_history()
                self.assertEqual(len(self.agent.history()), 2)
            finally:
                release.set()
                future.result()
