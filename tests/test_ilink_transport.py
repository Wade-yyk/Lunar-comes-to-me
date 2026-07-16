import tempfile
import unittest
from pathlib import Path

from ilink.auth import ILinkCredentials, ILinkCredentialsStore
from ilink.transport import ILinkTransport
from transport.base import OutboundPart, ReplyEnvelope, SendResult
from transport.config import ILinkSettings


ACCOUNT_ID = "bot@im.bot"
PEER_ID = "owner@im.wechat"


class FakeSender:
    def __init__(self):
        self.calls = []

    def send(self, envelope, peer_user_id, context_token):
        self.calls.append((envelope, peer_user_id, context_token))
        return SendResult(complete=True, any_sent=True, text_parts_sent=1)

    def available_send_slots(self, peer_user_id):
        return 6


class ILinkTransportTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        project = Path(self.temp_dir.name)
        credentials_path = project / "credentials.json"
        ILinkCredentialsStore(credentials_path, project).save(
            ILinkCredentials(
                bot_token="secret",
                ilink_bot_id=ACCOUNT_ID,
                base_url="https://api.example",
                ilink_user_id=PEER_ID,
            )
        )
        settings = ILinkSettings(
            credentials_file="credentials.json",
            state_database_file="state.sqlite3",
            long_poll_read_timeout_seconds=5,
            send_min_interval_seconds=0,
            max_sends_per_minute=6,
            peers={"demo-contact": ""},
        )
        self.transport = ILinkTransport(
            project_dir=project,
            allowed_chats=["demo-contact"],
            settings=settings,
        )
        self.fake_sender = FakeSender()
        self.transport.sender = self.fake_sender  # type: ignore[assignment]
        self.transport.store.ingest_updates(
            ACCOUNT_ID,
            [
                {
                    "message_id": 1,
                    "from_user_id": PEER_ID,
                    "message_type": 1,
                    "context_token": "latest-token",
                    "item_list": [
                        {"type": 1, "text_item": {"text": "hello"}}
                    ],
                }
            ],
            "cursor-1",
        )

    def tearDown(self):
        self.transport.stop()
        self.temp_dir.cleanup()

    @staticmethod
    def envelope(*, proactive=False, context_token="trigger-token", peer=PEER_ID):
        return ReplyEnvelope(
            chat_name="demo-contact",
            parts=(OutboundPart(kind="text", content="reply"),),
            group_id="group-1",
            peer_user_id=peer,
            context_token=context_token,
            proactive=proactive,
        )

    def test_passive_reply_uses_trigger_token_not_latest_token(self):
        result = self.transport.send(self.envelope())
        self.assertTrue(result.complete)
        self.assertEqual(self.fake_sender.calls[0][2], "trigger-token")

    def test_proactive_send_uses_latest_durable_token(self):
        self.transport.send(self.envelope(proactive=True, context_token="ignored"))
        self.assertEqual(self.fake_sender.calls[0][2], "latest-token")

    def test_passive_reply_never_falls_back_when_trigger_token_is_missing(self):
        with self.assertRaisesRegex(RuntimeError, "triggering context token"):
            self.transport.send(self.envelope(context_token=""))
        self.assertEqual(self.fake_sender.calls, [])

    def test_mismatched_peer_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "does not match"):
            self.transport.send(self.envelope(peer="different@im.wechat"))


if __name__ == "__main__":
    unittest.main()
