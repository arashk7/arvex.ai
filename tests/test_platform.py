import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from aras.security import ArasError, Context, Denied, checked_path
from aras.storage import Platform
from aras.retrieval import import_document, retrieve
from aras.runtime import Runtime
from aras.providers import consume_stream
from aras.telegram import Telegram
from aras.oauth import callback_values, save_tokens, read_record, access_token


class BaseCase(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.platform = Platform(self.root / "data")
        self.owner = Context.terminal()
        self.telegram = Context.telegram(123, 123)
        self.store = self.platform.store("aras")


class StorageCase(BaseCase):
    def test_bootstrap_and_restart(self):
        original = self.store.agent_id
        note = self.store.remember(self.owner, "Remember the mountain expedition")
        platform = Platform(self.platform.root)
        self.assertEqual(original, platform.agent("aras")["id"])
        self.assertEqual(note, platform.store("aras").notes(self.owner)[0]["id"])

    def test_agent_and_audience_isolation(self):
        self.platform.create_agent("other")
        self.store.remember(self.owner, "Private terminal secret: ORCHID")
        self.store.remember(self.telegram, "Telegram preference: hiking")
        self.assertEqual([], self.platform.store("other").notes(self.owner))
        self.assertEqual(["Telegram preference: hiking"], [r["text"] for r in self.store.notes(self.telegram)])
        self.assertEqual([], retrieve(self.store, self.telegram, "ORCHID"))
        self.assertEqual([], retrieve(self.store, Context.telegram(456, 456), "hiking"))

    def test_revocation_applies_to_existing_store(self):
        self.store.remember(self.owner, "private note")
        self.platform.change_agent("aras", {"permissions": ["ai.invoke"]})
        with self.assertRaises(Denied):
            self.store.notes(self.owner)
        with self.assertRaises(Denied):
            self.store.remember(self.owner, "new note")
        self.assertEqual([], retrieve(self.store, self.owner, "private"))

    def test_no_remote_administration(self):
        with self.assertRaises(Denied):
            self.platform.change_agent("aras", {"permissions": []}, self.telegram)
        with self.assertRaises(Denied):
            self.platform.create_agent("hijack", context=self.telegram)
        with self.assertRaises(Denied):
            self.store.clear(self.telegram, True)

    def test_cannot_reference_other_audience_session(self):
        session = self.store.session(self.owner)
        self.store.append(self.owner, session, "user", "Secret")
        with self.assertRaises(Denied):
            self.store.history(self.telegram, session)
        with self.assertRaises(Denied):
            self.store.append(self.telegram, session, "user", "Hijack")

    def test_forget_removes_fts_and_vectors(self):
        note = self.store.remember(self.owner, "purplequartz secret", embedding=[1.0], embedding_model="test")
        self.store.forget(self.owner, note)
        self.assertEqual([], retrieve(self.store, self.owner, "purplequartz"))
        with self.store.db() as db:
            self.assertEqual(0, db.execute("SELECT count(*) FROM notes").fetchone()[0])
            self.assertEqual(0, db.execute("SELECT count(*) FROM notes_fts WHERE notes_fts MATCH 'purplequartz'").fetchone()[0])
        self.assertNotIn(b"purplequartz", self.store.path.read_bytes())

    def test_cannot_forget_other_audience(self):
        note = self.store.remember(self.owner, "protected")
        with self.assertRaises(ArasError):
            self.store.forget(self.telegram, note)
        self.assertEqual(1, len(self.store.notes(self.owner)))

    def test_clear_history_only_selected_audience(self):
        for context in (self.owner, self.telegram):
            session = self.store.session(context)
            self.store.append(context, session, "user", "a message")
            self.store.remember(context, "a memory")
        telegram_session = self.store.latest_session(self.telegram)
        self.store.clear(self.owner, True)
        self.assertEqual([], self.store.notes(self.owner))
        self.assertEqual(1, len(self.store.history(self.telegram, telegram_session)))
        self.assertEqual(1, len(self.store.notes(self.telegram)))

    def test_rename_preserves_identity(self):
        self.store.remember(self.owner, "Before rename")
        self.platform.change_agent("aras", {"name": "renamed"})
        self.assertEqual(self.store.agent_id, self.platform.agent("renamed")["id"])
        self.assertEqual(1, len(self.platform.store("renamed").notes(self.owner)))

    def test_invalid_names_and_paths(self):
        for name in ("../credentials", "/etc/passwd", "", "a/b"):
            with self.assertRaises(ArasError):
                self.platform.create_agent(name)
        with self.assertRaises(Denied):
            checked_path(self.platform.root, "..", "outside")

    def test_symlink_store_rejected(self):
        outside = self.root / "outside.sqlite"
        outside.write_bytes(b"sentinel")
        self.store.path.unlink()
        self.store.path.symlink_to(outside)
        with self.assertRaises(Denied):
            self.store.notes(self.owner)
        self.assertEqual(b"sentinel", outside.read_bytes())

    def test_owner_only_files(self):
        self.assertEqual(0o700, self.platform.root.stat().st_mode & 0o777)
        self.assertEqual(0o600, self.store.path.stat().st_mode & 0o777)
        self.assertEqual(0o600, self.platform.config_path.stat().st_mode & 0o777)

    def test_knowledge_import_atomic_replacement(self):
        source = self.root / "guide.md"
        source.write_text("# Expedition\n\nThe launch code is jadeowl.")
        import_document(self.store, self.owner, source)
        self.assertTrue(retrieve(self.store, self.owner, "jadeowl"))
        self.assertEqual([], retrieve(self.store, self.telegram, "jadeowl"))
        source.write_text("# Expedition\n\nThe launch code is amberfox.")
        import_document(self.store, self.owner, source)
        self.assertEqual([], retrieve(self.store, self.owner, "jadeowl"))
        self.assertEqual(1, len(self.store.notes(self.owner, "knowledge")))
        self.assertIn("guide.md", retrieve(self.store, self.owner, "amberfox")[0]["source"])

    def test_remote_cannot_import_documents(self):
        source = self.root / "guide.txt"
        source.write_text("Private import")
        with self.assertRaises(Denied):
            import_document(self.store, self.telegram, source)

    def test_semantic_retrieval_without_keyword_overlap(self):
        class Embedder:
            name = "fake-test-only"
            def encode(self, text):
                return [1.0, 0.0]
        self.store.remember(self.owner, "A canine companion", embedding=[1, 0], embedding_model=Embedder.name)
        self.store.remember(self.telegram, "Hidden private dog", embedding=[1, 0], embedding_model=Embedder.name)
        result = retrieve(self.store, self.owner, "puppy", embedder=Embedder())
        self.assertEqual(1, len(result))
        self.assertEqual("A canine companion", result[0]["text"])

    def test_retrieval_budget_and_permission_filter(self):
        self.store.remember(self.owner, "hiking " * 100)
        self.assertEqual([], retrieve(self.store, self.owner, "hiking", budget=10))
        source = self.root / "guide.txt"
        source.write_text("Confidential hiking knowledge")
        import_document(self.store, self.owner, source)
        permissions = set(self.store.agent["permissions"]) - {"knowledge.read"}
        self.platform.change_agent("aras", {"permissions": sorted(permissions)})
        self.assertTrue(all(r["kind"] == "memory" for r in retrieve(self.store, self.owner, "hiking")))

    def test_runtime_only_receives_authorized_context(self):
        self.store.remember(self.owner, "ORCHID is my password")
        self.store.remember(self.telegram, "ORCHID is a flower")
        self.platform.change_agent("aras", {"permissions": self.store.agent["permissions"] + ["telegram.reply"]})
        captured = {}
        class Provider:
            def generate(self, instructions, messages, on_delta):
                captured["instructions"], captured["messages"] = instructions, messages
                return "A flower [S1]"
        result = Runtime(self.platform, lambda _: Provider()).respond("aras", self.telegram, "ORCHID")
        self.assertNotIn("password", captured["instructions"])
        self.assertIn("flower", captured["instructions"])
        self.assertEqual("completed", self.store.runs(self.telegram)[0]["state"])
        self.assertEqual(2, len(self.store.history(self.telegram, result["session"])))

    def test_failed_provider_does_not_commit_partial_turn(self):
        class Provider:
            def generate(self, instructions, messages, on_delta):
                raise ArasError("fake failure")
        with self.assertRaises(ArasError):
            Runtime(self.platform, lambda _: Provider()).respond("aras", self.owner, "hello")
        session = self.store.latest_session(self.owner)
        self.assertEqual([], self.store.history(self.owner, session))
        self.assertEqual("failed", self.store.runs(self.owner)[0]["state"])

    def test_revocation_during_generation_discards_answer(self):
        platform = self.platform
        class Provider:
            def generate(self, instructions, messages, on_delta):
                platform.change_agent("aras", {"permissions": []})
                return "must not persist"
        with self.assertRaises(Denied):
            Runtime(platform, lambda _: Provider()).respond("aras", self.owner, "hi")
        with self.store.db() as db:
            self.assertEqual(0, db.execute("SELECT count(*) FROM messages").fetchone()[0])

    def test_unknown_permissions_denied(self):
        with self.assertRaises(Denied):
            self.platform.change_agent("aras", {"permissions": ["shell.execute"]})

    def test_deleting_source_removes_all_its_chunks(self):
        source = self.root / "long.txt"
        source.write_text("unique-source-word " * 250)
        import_document(self.store, self.owner, source)
        notes = self.store.notes(self.owner, "knowledge")
        self.assertGreater(len(notes), 1)
        self.store.forget(self.owner, notes[0]["id"])
        self.assertEqual([], self.store.notes(self.owner, "knowledge"))

    def test_invented_citations_fail_closed(self):
        class Provider:
            def generate(self, instructions, messages, on_delta):
                return "Invented evidence [S999]"
        with self.assertRaises(ArasError):
            Runtime(self.platform, lambda _: Provider()).respond("aras", self.owner, "hello")
        self.assertEqual("failed", self.store.runs(self.owner)[0]["state"])

    def test_abandoned_runs_marked_interrupted_before_next_turn(self):
        session = self.store.session(self.owner)
        abandoned = self.store.start_run(self.owner, session)
        Runtime(self.platform).respond("aras", self.owner, "after restart", demo=True)
        states = {r["id"]: r["state"] for r in self.store.runs(self.owner)}
        self.assertEqual("failed", states[abandoned])

    def test_explicit_preferences_survive_new_session_without_keyword_match(self):
        self.store.remember(self.owner, "I am vegetarian.")
        self.store.session(self.owner)
        captured = {}
        class Provider:
            def generate(self, instructions, messages, on_delta):
                captured["context"] = instructions
                return "A lentil dish."
        Runtime(self.platform, lambda _: Provider()).respond("aras", self.owner, "Suggest dinner")
        self.assertIn("vegetarian", captured["context"])

    def test_failed_import_preserves_previous_source(self):
        source = self.root / "guide.md"
        source.write_text("Old source silverleaf")
        import_document(self.store, self.owner, source)
        source.write_text("New source goldleaf")
        class FailingEmbedder:
            name = "failing"
            def encode(self, text):
                raise ArasError("model failure")
        with self.assertRaises(ArasError):
            import_document(self.store, self.owner, source, FailingEmbedder())
        self.assertTrue(retrieve(self.store, self.owner, "silverleaf"))
        self.assertEqual([], retrieve(self.store, self.owner, "goldleaf"))


def stream(events):
    return io.BytesIO(b"".join(b"data: " + json.dumps(event).encode() + b"\n\n" for event in events))


class StreamCase(unittest.TestCase):
    def test_completed_stream(self):
        events = [{"type": "response.output_text.delta", "delta": "hello"}, {"type": "response.completed"}]
        self.assertEqual("hello", consume_stream(stream(events)))

    def test_partial_stream_is_not_success(self):
        with self.assertRaises(ArasError):
            consume_stream(stream([{"type": "response.output_text.delta", "delta": "partial"}]))

    def test_error_after_deltas_is_not_success(self):
        with self.assertRaises(ArasError):
            consume_stream(stream([{"type": "response.output_text.delta", "delta": "partial"},
                                   {"type": "response.failed", "response": {"error": "secret"}}]))

    def test_output_limit(self):
        with self.assertRaises(ArasError):
            consume_stream(stream([{"type": "response.output_text.delta", "delta": "too long"}]), max_chars=2)


class OAuthCase(BaseCase):
    def test_callback_state_and_issued_client(self):
        self.assertEqual(("code", "oaiapp_1"), callback_values("state=s&code=code&client_id=oaiapp_1", "s"))
        for query in ("state=bad&code=x&client_id=c", "state=s&code=x", "state=s&error=access_denied",
                      "state=s&state=s&code=x&client_id=c", "state=s&code=x&client_id=dynamic_agent_client"):
            with self.assertRaises(ArasError):
                callback_values(query, "s")
        with self.assertRaises(ArasError):
            callback_values("state=s&code=x&client_id=other", "s", "original")

    def test_credentials_outside_agent_folder_and_refresh(self):
        tokens = {"access_token": "ACCESS-SENTINEL", "refresh_token": "REFRESH-SENTINEL", "token_type": "Bearer",
                  "expires_in": 1, "scope": "chatgpt.tokens.use.direct resource.invoke"}
        save_tokens(self.platform, "default", tokens, {"client_id": "client", "subject": "subject"})
        with patch("aras.oauth.json_request", return_value={**tokens, "access_token": "NEW-ACCESS",
                                                           "refresh_token": "NEW-REFRESH", "expires_in": 3600}):
            self.assertEqual("NEW-ACCESS", access_token(self.platform, "default"))
        self.assertEqual("NEW-REFRESH", read_record(self.platform, "default")["refresh_token"])
        for path in self.platform.agents_dir.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"SENTINEL", path.read_bytes())

    def test_missing_plan_scope_rejected(self):
        with self.assertRaises(ArasError):
            save_tokens(self.platform, "default", {"scope": "openid"}, {})
        self.assertEqual({}, read_record(self.platform, "default"))


class TelegramCase(BaseCase):
    def setUp(self):
        super().setUp()
        self.sent = []
        sent = self.sent
        class API:
            def send(self, chat, text):
                sent.append((chat, text))
        self.channel = Telegram(self.platform, api=API(), runtime=Runtime(self.platform))
        self.channel.install()
        self.channel.update(agent=self.store.agent_id, owner_id=123, owner_chat=123, enabled=True)
        self.platform.change_agent("aras", {"permissions": self.store.agent["permissions"] + ["telegram.reply"]})

    def message(self, number=1, text="/remember remember hiking", sender=123, chat=123, kind="private"):
        return {"update_id": number, "message": {"chat": {"id": chat, "type": kind},
                "from": {"id": sender}, "text": text}}

    def test_unpaired_and_group_messages_never_reach_memory(self):
        self.channel.ingest([self.message(1, sender=999), self.message(2, kind="group")])
        self.channel.process()
        self.assertEqual([], self.sent)
        self.assertEqual([], self.store.notes(self.telegram))

    def test_duplicate_updates_only_processed_once(self):
        self.channel.ingest([self.message(), self.message()])
        self.channel.process()
        self.channel.process()
        self.assertEqual(1, len(self.store.notes(self.telegram)))
        self.assertEqual(1, len(self.sent))
        self.assertEqual([], self.store.notes(self.owner))

    def test_disabled_channel_does_not_send_queued_response(self):
        self.channel.ingest([self.message()])
        self.channel.update(enabled=False)
        self.channel.process()
        self.assertEqual([], self.sent)
        self.assertEqual([], self.store.notes(self.telegram))

    def test_permission_revocation_blocks_delivery(self):
        self.channel.ingest([self.message()])
        self.platform.change_agent("aras", {"permissions": []})
        self.channel.process()
        self.assertEqual([], self.sent)

    def test_pairing_needs_local_approval(self):
        self.channel.update(owner_id=None, owner_chat=None, enabled=False)
        code = self.channel.pair()
        self.channel.ingest([self.message(text="/pair " + code, sender=777, chat=777)])
        self.assertIsNone(self.channel.config.get("owner_id"))
        with self.assertRaises(ArasError):
            self.channel.approve(888)
        self.channel.approve(777)
        self.assertEqual(777, self.channel.config["owner_id"])
        self.assertFalse(self.channel.config["enabled"])

    def test_interrupted_send_is_not_automatically_retried(self):
        self.channel.ingest([self.message()])
        self.channel.set_state(1, "sending", answer="may already have been sent")
        self.channel.recover()
        self.channel.process()
        self.assertEqual([], self.sent)
        with self.channel.db() as db:
            self.assertEqual("uncertain", db.execute("SELECT state FROM inbox").fetchone()[0])
        self.channel.resolve(1, retry=True)
        self.channel.process()
        self.assertEqual(1, len(self.sent))

    def test_unknown_session_identity_never_selected_from_message(self):
        self.store.remember(self.owner, "Terminal secret")
        self.channel.ingest([self.message(text="/memories")])
        self.channel.process()
        self.assertNotIn("Terminal secret", self.sent[0][1])

    def test_purge_queue_keeps_other_agent_and_prevents_replay(self):
        self.channel.ingest([self.message()])
        other = self.platform.create_agent("other")
        with self.channel.db() as db:
            db.execute("INSERT INTO inbox(update_id,chat_id,user_id,text,agent,state,created) VALUES(2,123,123,'other',?,'pending',0)",
                       (other["id"],))
        self.channel.clear_history(123, self.store.agent_id)
        with self.channel.db() as db:
            self.assertEqual(2, db.execute("SELECT update_id FROM inbox").fetchone()[0])
            self.assertEqual("2", db.execute("SELECT value FROM meta WHERE key='offset'").fetchone()[0])


if __name__ == "__main__":
    unittest.main()
