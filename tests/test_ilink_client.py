import base64
import json
import unittest

import httpx

from ilink.client import (
    ILinkClient,
    ILinkDefiniteSendError,
    ILinkSafeConnectError,
    ILinkSessionExpired,
    ILinkUncertainSendError,
)
from ilink.protocol import (
    build_post_headers,
    encode_client_version,
    event_key,
)


class ILinkClientTests(unittest.TestCase):
    def test_official_client_version_encoding(self):
        self.assertEqual(encode_client_version("2.4.6"), 132102)

    def test_post_headers_match_official_shape(self):
        headers = build_post_headers("secret")
        self.assertEqual(headers["AuthorizationType"], "ilink_bot_token")
        self.assertEqual(headers["Authorization"], "Bearer secret")
        self.assertEqual(headers["iLink-App-Id"], "bot")
        self.assertTrue(base64.b64decode(headers["X-WECHAT-UIN"]).decode().isdigit())

    def test_event_key_prefers_message_id_and_has_stable_fallbacks(self):
        self.assertEqual(event_key({"message_id": 123, "seq": 9}), "mid:123")
        self.assertEqual(
            event_key({"seq": 9, "from_user_id": "u", "session_id": "s"}),
            "seq:9:u:s",
        )
        self.assertEqual(event_key({"x": 1}), event_key({"x": 1}))

    def test_send_text_uses_persisted_client_id_and_trigger_token(self):
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["request"] = request
            return httpx.Response(200, json={"ret": 0})

        raw_client = httpx.Client(transport=httpx.MockTransport(handler))
        client = ILinkClient("https://api.example", "token", client=raw_client)
        result = client.send_text(
            to_user_id="peer@im.wechat",
            text="你好",
            context_token="ctx-1",
            client_id="moonbot:test-id",
            run_id="run-1",
        )

        self.assertEqual(result, "moonbot:test-id")
        request = captured["request"]
        self.assertEqual(request.url.path, "/ilink/bot/sendmessage")
        body = json.loads(request.content)
        self.assertEqual(body["msg"]["client_id"], "moonbot:test-id")
        self.assertEqual(body["msg"]["context_token"], "ctx-1")
        self.assertEqual(body["msg"]["item_list"][0]["text_item"]["text"], "你好")
        self.assertEqual(body["base_info"]["channel_version"], "2.4.6")

    def test_nonzero_send_result_is_definite_failure(self):
        raw_client = httpx.Client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"ret": 23, "errmsg": "no"})
            )
        )
        client = ILinkClient("https://api.example", "token", client=raw_client)
        with self.assertRaises(ILinkDefiniteSendError):
            client.send_text(
                to_user_id="peer",
                text="x",
                context_token="ctx",
            )

    def test_stale_token_is_reported_separately(self):
        raw_client = httpx.Client(
            transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json={"ret": -14, "errmsg": "stale"})
            )
        )
        client = ILinkClient("https://api.example", "token", client=raw_client)
        with self.assertRaises(ILinkSessionExpired):
            client.send_text(to_user_id="peer", text="x", context_token="ctx")

    def test_connect_failure_is_safe_but_read_timeout_is_unknown(self):
        def connect_failure(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("offline", request=request)

        client = ILinkClient(
            "https://api.example",
            "token",
            client=httpx.Client(transport=httpx.MockTransport(connect_failure)),
        )
        with self.assertRaises(ILinkSafeConnectError):
            client.send_text(to_user_id="peer", text="x", context_token="ctx")

        def read_timeout(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("unknown", request=request)

        client = ILinkClient(
            "https://api.example",
            "token",
            client=httpx.Client(transport=httpx.MockTransport(read_timeout)),
        )
        with self.assertRaises(ILinkUncertainSendError):
            client.send_text(to_user_id="peer", text="x", context_token="ctx")


if __name__ == "__main__":
    unittest.main()
