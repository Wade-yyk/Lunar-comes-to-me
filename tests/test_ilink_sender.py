import tempfile
import unittest
from pathlib import Path

from ilink.client import ILinkSafeConnectError, ILinkUncertainSendError
from ilink.sender import ILinkSender
from ilink.store import ILinkStore
from transport.base import OutboundPart, ReplyEnvelope


ACCOUNT_ID = "bot@im.bot"
PEER_ID = "peer@im.wechat"


class FakeClient:
    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [])
        self.calls = []

    def send_text(self, **kwargs):
        self.calls.append(kwargs)
        if self.outcomes:
            outcome = self.outcomes.pop(0)
            if isinstance(outcome, Exception):
                raise outcome
        return kwargs["client_id"]

    def send_item(self, **kwargs):
        self.calls.append(kwargs)
        return kwargs["client_id"]


class ILinkSenderTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = ILinkStore(Path(self.temp_dir.name) / "state.sqlite3")

    def tearDown(self):
        self.temp_dir.cleanup()

    def make_sender(self, client):
        return ILinkSender(
            account_id=ACCOUNT_ID,
            store=self.store,
            client=client,  # type: ignore[arg-type]
            media_uploader=None,
            min_interval_seconds=0,
            max_sends_per_minute=100,
            max_safe_retries=2,
        )

    @staticmethod
    def envelope(parts, group_id="group-1"):
        return ReplyEnvelope(
            chat_name="demo-contact",
            parts=tuple(parts),
            group_id=group_id,
            peer_user_id=PEER_ID,
            context_token="trigger-context",
        )

    def test_only_safe_connect_failures_retry_with_same_client_id(self):
        client = FakeClient([ILinkSafeConnectError("offline"), None])
        sender = self.make_sender(client)

        result = sender.send(
            self.envelope([OutboundPart(kind="text", content="hello")]),
            PEER_ID,
            "trigger-context",
        )

        self.assertTrue(result.complete)
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0]["client_id"], client.calls[1]["client_id"])
        row = self.store.outbox_group(ACCOUNT_ID, "group-1")[0]
        self.assertEqual(row.status, "sent")
        self.assertEqual(row.attempt_count, 2)

    def test_uncertain_send_is_never_retried_and_cancels_later_parts(self):
        client = FakeClient([ILinkUncertainSendError("read timeout")])
        sender = self.make_sender(client)

        result = sender.send(
            self.envelope(
                [
                    OutboundPart(kind="text", content="one"),
                    OutboundPart(kind="text", content="two"),
                ]
            ),
            PEER_ID,
            "trigger-context",
        )

        self.assertFalse(result.complete)
        self.assertEqual(result.state, "send_unknown")
        self.assertEqual(len(client.calls), 1)
        rows = self.store.outbox_group(ACCOUNT_ID, "group-1")
        self.assertEqual([row.status for row in rows], ["send_unknown", "canceled"])

        resumed = sender.deliver_group("group-1")
        self.assertEqual(resumed.state, "send_unknown")
        self.assertEqual(len(client.calls), 1)

    def test_all_bubbles_use_the_triggering_messages_context(self):
        client = FakeClient()
        sender = self.make_sender(client)

        result = sender.send(
            self.envelope(
                [
                    OutboundPart(kind="text", content="one"),
                    OutboundPart(kind="text", content="two"),
                    OutboundPart(kind="text", content="three"),
                ]
            ),
            PEER_ID,
            "ctx-from-inbound-event",
        )

        self.assertTrue(result.complete)
        self.assertEqual(
            [call["context_token"] for call in client.calls],
            ["ctx-from-inbound-event"] * 3,
        )


if __name__ == "__main__":
    unittest.main()
