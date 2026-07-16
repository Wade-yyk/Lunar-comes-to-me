import threading
import time
import unittest

from ilink.typing import ILinkTypingManager


class FakeTypingClient:
    def __init__(self):
        self.config_calls = 0
        self.statuses = []
        self.typing_sent = threading.Event()
        self.cancel_sent = threading.Event()

    def get_config(self, peer_user_id, context_token):
        self.config_calls += 1
        return {"ret": 0, "typing_ticket": "ticket"}

    def send_typing(self, peer_user_id, ticket, status):
        self.statuses.append(status)
        if status == 1:
            self.typing_sent.set()
        if status == 2:
            self.cancel_sent.set()


class ILinkTypingTests(unittest.TestCase):
    def test_typing_starts_cancels_and_reuses_cached_ticket(self):
        client = FakeTypingClient()
        manager = ILinkTypingManager(
            client,  # type: ignore[arg-type]
            keepalive_seconds=1,
        )
        try:
            manager.start("peer", "ctx-1")
            self.assertTrue(client.typing_sent.wait(2.0))
            manager.stop("peer")
            self.assertTrue(client.cancel_sent.wait(2.0))

            client.typing_sent.clear()
            client.cancel_sent.clear()
            manager.start("peer", "ctx-2")
            self.assertTrue(client.typing_sent.wait(2.0))
            manager.stop("peer")
            self.assertTrue(client.cancel_sent.wait(2.0))
            self.assertEqual(client.config_calls, 1)
        finally:
            manager.close()

    def test_typing_failure_never_reaches_the_chat_pipeline(self):
        class BrokenClient(FakeTypingClient):
            def get_config(self, peer_user_id, context_token):
                raise RuntimeError("offline")

        manager = ILinkTypingManager(
            BrokenClient(),  # type: ignore[arg-type]
            keepalive_seconds=1,
        )
        try:
            manager.start("peer", "ctx")
            time.sleep(0.05)
        finally:
            manager.close()


if __name__ == "__main__":
    unittest.main()
