import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

import httpx

from ilink.poller import ILinkPoller
from ilink.receiver import ILinkReceiver
from ilink.store import ILinkStore


ACCOUNT_ID = "bot@im.bot"


class ILinkPollerTests(unittest.TestCase):
    def make_poller(self, handler):
        temp_dir = tempfile.TemporaryDirectory()
        store = ILinkStore(Path(temp_dir.name) / "ilink.sqlite3")
        wake_event = threading.Event()
        receiver = ILinkReceiver(store, ACCOUNT_ID, wake_event)
        poller = ILinkPoller(
            base_url="https://api.example",
            token="secret",
            account_id=ACCOUNT_ID,
            store=store,
            receiver=receiver,
            transport=httpx.MockTransport(handler),
            initial_timeout_ms=1_000,
            min_backoff_seconds=0.01,
            max_backoff_seconds=0.02,
        )
        return temp_dir, store, wake_event, poller

    def test_poll_persists_message_and_cursor_before_next_request(self):
        requests = []
        second_request = threading.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content)
            requests.append(body)
            if len(requests) == 1:
                return httpx.Response(
                    200,
                    json={
                        "ret": 0,
                        "get_updates_buf": "cursor-1",
                        "msgs": [
                            {
                                "message_id": 1,
                                "from_user_id": "peer",
                                "message_type": 1,
                                "context_token": "ctx-1",
                                "item_list": [
                                    {"type": 1, "text_item": {"text": "hello"}}
                                ],
                            }
                        ],
                    },
                )
            second_request.set()
            await __import__("asyncio").sleep(60)
            return httpx.Response(200, json={"ret": 0})

        temp_dir, store, wake_event, poller = self.make_poller(handler)
        try:
            poller.start()
            self.assertTrue(wake_event.wait(2.0))
            self.assertTrue(second_request.wait(2.0))
            self.assertEqual(store.get_cursor(ACCOUNT_ID), "cursor-1")
            self.assertEqual(requests[0]["get_updates_buf"], "")
            self.assertEqual(requests[1]["get_updates_buf"], "cursor-1")
        finally:
            self.assertTrue(poller.stop())
            temp_dir.cleanup()

    def test_stop_cancels_active_long_poll_within_two_seconds(self):
        entered = threading.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            entered.set()
            await __import__("asyncio").sleep(60)
            return httpx.Response(200, json={"ret": 0})

        temp_dir, _store, _wake_event, poller = self.make_poller(handler)
        try:
            poller.start()
            self.assertTrue(entered.wait(2.0))
            started = time.monotonic()
            self.assertTrue(poller.stop(timeout=2.0))
            self.assertLess(time.monotonic() - started, 2.0)
        finally:
            poller.stop()
            temp_dir.cleanup()

    def test_stale_session_stops_instead_of_retrying_forever(self):
        async def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={"ret": -14, "errmsg": "expired"},
            )

        temp_dir, _store, _wake_event, poller = self.make_poller(handler)
        try:
            poller.start()
            deadline = time.monotonic() + 2.0
            while poller.running and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertFalse(poller.running)
            self.assertTrue(poller.session_expired)
            self.assertIn("expired", poller.fatal_error)
            self.assertEqual(poller.diagnostics()["poll_count"], 1)
        finally:
            poller.stop()
            temp_dir.cleanup()

    def test_http_server_error_backs_off_and_recovers(self):
        request_count = 0
        recovered = threading.Event()

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal request_count
            request_count += 1
            if request_count == 1:
                return httpx.Response(500, text="temporary")
            recovered.set()
            await __import__("asyncio").sleep(60)
            return httpx.Response(200, json={"ret": 0})

        temp_dir, _store, _wake_event, poller = self.make_poller(handler)
        try:
            poller.start()
            self.assertTrue(recovered.wait(2.0))
            self.assertTrue(poller.running)
            self.assertEqual(poller.fatal_error, "")
            self.assertGreaterEqual(poller.diagnostics()["network_error_count"], 1)
        finally:
            self.assertTrue(poller.stop())
            temp_dir.cleanup()


if __name__ == "__main__":
    unittest.main()
