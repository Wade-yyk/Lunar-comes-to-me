import base64
import tempfile
import unittest
from pathlib import Path

import httpx
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad

from ilink.media import ILinkMediaUploader, aes_ecb_padded_size


class FakeApiClient:
    def __init__(self):
        self.upload_requests = []

    def get_upload_url(self, body):
        self.upload_requests.append(body)
        return {"upload_param": "upload token/+"}


class ILinkMediaTests(unittest.TestCase):
    def test_current_cdn_protocol_encrypts_posts_and_builds_image_item(self):
        captured = {}

        def handler(request: httpx.Request) -> httpx.Response:
            captured["request"] = request
            return httpx.Response(
                200,
                headers={"x-encrypted-param": "download-param"},
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            image_path = Path(temp_dir) / "expression.png"
            plaintext = b"not-a-real-png-but-valid-protocol-fixture"
            image_path.write_bytes(plaintext)
            api = FakeApiClient()
            raw_client = httpx.Client(transport=httpx.MockTransport(handler))
            uploader = ILinkMediaUploader(
                api,  # type: ignore[arg-type]
                cdn_base_url="https://cdn.example/c2c",
                client=raw_client,
                max_upload_attempts=1,
            )

            uploaded = uploader.upload_image(image_path, "peer@im.wechat")

        request = captured["request"]
        self.assertEqual(request.method, "POST")
        self.assertEqual(request.headers["content-type"], "application/octet-stream")
        self.assertIn("encrypted_query_param=upload%20token%2F%2B", str(request.url))
        self.assertIn("filekey=", str(request.url))

        metadata = api.upload_requests[0]
        key = bytes.fromhex(metadata["aeskey"])
        decrypted = unpad(AES.new(key, AES.MODE_ECB).decrypt(request.content), 16)
        self.assertEqual(decrypted, plaintext)
        self.assertEqual(metadata["filesize"], aes_ecb_padded_size(len(plaintext)))
        self.assertEqual(uploaded.ciphertext_size, len(request.content))

        item = uploaded.to_message_item()
        media = item["image_item"]["media"]
        self.assertEqual(media["encrypt_query_param"], "download-param")
        self.assertEqual(
            base64.b64decode(media["aes_key"]).decode("ascii"),
            metadata["aeskey"],
        )


if __name__ == "__main__":
    unittest.main()
