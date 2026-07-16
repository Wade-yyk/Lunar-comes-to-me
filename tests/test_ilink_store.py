import tempfile
import unittest
from pathlib import Path

from ilink.dispatcher import ILinkDispatcher
from ilink.store import ILinkStore
from transport.base import OutboundPart


ACCOUNT_ID = "bot@im.bot"
PEER_ID = "owner@im.wechat"
CHAT_NAME = "demo-contact"


def text_message(message_id: int, text: str, token: str, seq: int | None = None):
    return {
        "message_id": message_id,
        "seq": message_id if seq is None else seq,
        "from_user_id": PEER_ID,
        "message_type": 1,
        "context_token": token,
        "item_list": [{"type": 1, "text_item": {"text": text}}],
    }


class ILinkStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = ILinkStore(Path(self.temp_dir.name) / "ilink.sqlite3")
        self.store.bind_identity(ACCOUNT_ID, PEER_ID, CHAT_NAME, "test")

    def tearDown(self):
        self.temp_dir.cleanup()

    def test_inbox_context_and_cursor_commit_together(self):
        self.store.ingest_updates(ACCOUNT_ID, [], "cursor-before")

        def fail_after_writes():
            raise RuntimeError("simulated crash")

        with self.assertRaises(RuntimeError):
            self.store.ingest_updates(
                ACCOUNT_ID,
                [text_message(1, "hello", "ctx-1")],
                "cursor-after",
                fault_hook=fail_after_writes,
            )

        self.assertEqual(self.store.get_cursor(ACCOUNT_ID), "cursor-before")
        self.assertEqual(self.store.latest_context_token(ACCOUNT_ID, PEER_ID), None)
        self.assertEqual(self.store.diagnostics(ACCOUNT_ID), {})

    def test_duplicate_poll_does_not_create_duplicate_reply(self):
        message = text_message(11, "hello", "ctx-11")
        self.assertEqual(
            self.store.ingest_updates(ACCOUNT_ID, [message], "cursor-1"),
            1,
        )
        self.assertEqual(
            self.store.ingest_updates(ACCOUNT_ID, [message], "cursor-2"),
            0,
        )
        self.assertEqual(self.store.get_cursor(ACCOUNT_ID), "cursor-2")

        dispatcher = ILinkDispatcher(self.store, ACCOUNT_ID, [CHAT_NAME], 2.0)
        claimed = dispatcher.receive()
        self.assertEqual(len(claimed), 1)
        self.assertEqual(claimed[0].content, "hello")
        self.assertEqual(dispatcher.receive(), [])

    def test_reply_keeps_trigger_token_when_newer_message_arrives(self):
        self.store.ingest_updates(
            ACCOUNT_ID,
            [text_message(21, "first", "ctx-first")],
            "cursor-1",
        )
        first = ILinkDispatcher(
            self.store, ACCOUNT_ID, [CHAT_NAME], 2.0
        ).receive(limit=1)[0]
        self.store.ingest_updates(
            ACCOUNT_ID,
            [text_message(22, "second", "ctx-second")],
            "cursor-2",
        )

        self.assertEqual(first.context_token, "ctx-first")
        self.assertEqual(
            self.store.latest_context_token(ACCOUNT_ID, PEER_ID),
            "ctx-second",
        )
        self.store.ingest_updates(
            ACCOUNT_ID,
            [text_message(21, "first", "ctx-first")],
            "cursor-3",
        )
        self.assertEqual(
            self.store.latest_context_token(ACCOUNT_ID, PEER_ID),
            "ctx-second",
        )
        self.store.prepare_outbox(
            account_id=ACCOUNT_ID,
            peer_user_id=PEER_ID,
            trigger_event_id=int(first.event_id),
            group_id="group-first",
            run_id="run-first",
            context_token=first.context_token,
            parts=[OutboundPart(kind="text", content="reply")],
        )
        row = self.store.outbox_group(ACCOUNT_ID, "group-first")[0]
        self.assertEqual(row.context_token, "ctx-first")

    def test_only_user_messages_enter_the_dispatch_queue(self):
        message = text_message(25, "not a user event", "ctx-25")
        message["message_type"] = 0
        self.store.ingest_updates(ACCOUNT_ID, [message], "cursor-25")
        dispatcher = ILinkDispatcher(self.store, ACCOUNT_ID, [CHAT_NAME], 2.0)
        self.assertEqual(dispatcher.receive(), [])
        self.assertEqual(self.store.diagnostics(ACCOUNT_ID)["inbound_skipped"], 1)

    def test_restart_never_blindly_retries_an_inflight_send(self):
        self.store.ingest_updates(
            ACCOUNT_ID,
            [text_message(31, "hello", "ctx-31")],
            "cursor-31",
        )
        inbound = ILinkDispatcher(
            self.store, ACCOUNT_ID, [CHAT_NAME], 2.0
        ).receive(limit=1)[0]
        self.store.prepare_outbox(
            account_id=ACCOUNT_ID,
            peer_user_id=PEER_ID,
            trigger_event_id=int(inbound.event_id),
            group_id="group-31",
            run_id="run-31",
            context_token=inbound.context_token,
            parts=[
                OutboundPart(kind="text", content="one"),
                OutboundPart(kind="text", content="two"),
            ],
        )
        first, _second = self.store.outbox_group(ACCOUNT_ID, "group-31")
        self.assertTrue(self.store.claim_outbound(first.id))

        result = self.store.recover(ACCOUNT_ID)

        self.assertEqual(result["sending_to_unknown"], 1)
        rows = self.store.outbox_group(ACCOUNT_ID, "group-31")
        self.assertEqual([row.status for row in rows], ["send_unknown", "canceled"])
        self.assertEqual(
            self.store.diagnostics(ACCOUNT_ID)["inbound_send_unknown"],
            1,
        )

    def test_restart_requeues_model_task_that_never_reached_outbox(self):
        self.store.ingest_updates(
            ACCOUNT_ID,
            [text_message(41, "hello", "ctx-41")],
            "cursor-41",
        )
        dispatcher = ILinkDispatcher(self.store, ACCOUNT_ID, [CHAT_NAME], 2.0)
        first = dispatcher.receive(limit=1)
        self.assertEqual(len(first), 1)

        result = self.store.recover(ACCOUNT_ID)

        self.assertEqual(result["processing_to_pending"], 1)
        second = dispatcher.receive(limit=1)
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0].message_id, first[0].message_id)


if __name__ == "__main__":
    unittest.main()
