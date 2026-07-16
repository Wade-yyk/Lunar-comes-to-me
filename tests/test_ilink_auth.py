import io
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx

from ilink.auth import (
    ILinkCredentials,
    ILinkCredentialsStore,
    ILinkQRLogin,
)


class ILinkAuthTests(unittest.TestCase):
    def test_qr_renderer_creates_the_credentials_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir)
            store = ILinkCredentialsStore(
                project / "missing" / "directory" / "credentials.json",
                project,
            )
            login = ILinkQRLogin(store, client=httpx.Client())
            try:
                with patch("ilink.auth.sys.stdout", new=io.StringIO()):
                    output = login._display_qr("https://qr.example/test")
                self.assertTrue(output.is_file())
            finally:
                login.close()

    def test_credentials_are_saved_and_loaded_atomically(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir)
            store = ILinkCredentialsStore(project / "data" / "ilink" / "credentials.json", project)
            credentials = ILinkCredentials(
                bot_token="token",
                ilink_bot_id="bot@im.bot",
                base_url="https://api.example",
                ilink_user_id="user@im.wechat",
                saved_at=datetime.now(timezone.utc).isoformat(),
            )
            store.save(credentials)
            self.assertEqual(store.load(), credentials)

    def test_failed_replace_keeps_previous_credentials(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir)
            store = ILinkCredentialsStore(project / "credentials.json", project)
            original = ILinkCredentials("old", "old@im.bot", "https://old")
            store.save(original)
            with patch("ilink.auth.os.replace", side_effect=OSError("disk")):
                with self.assertRaises(OSError):
                    store.save(ILinkCredentials("new", "new@im.bot", "https://new"))
            self.assertEqual(store.load(), original)

    def test_qr_login_follows_official_confirmed_flow(self):
        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path.endswith("get_bot_qrcode"):
                return httpx.Response(
                    200,
                    json={"qrcode": "qr-key", "qrcode_img_content": "https://qr.example/x"},
                )
            if request.url.path.endswith("get_qrcode_status"):
                return httpx.Response(
                    200,
                    json={
                        "status": "confirmed",
                        "bot_token": "secret",
                        "ilink_bot_id": "bot@im.bot",
                        "baseurl": "https://api.example",
                        "ilink_user_id": "owner@im.wechat",
                    },
                )
            return httpx.Response(404)

        with tempfile.TemporaryDirectory() as temp_dir:
            project = Path(temp_dir)
            store = ILinkCredentialsStore(project / "data" / "ilink" / "credentials.json", project)
            raw_client = httpx.Client(transport=httpx.MockTransport(handler))
            login = ILinkQRLogin(store, client=raw_client)
            with patch.object(login, "_display_qr", return_value=project / "qr.png"):
                credentials = login.login(timeout_seconds=30)

            self.assertEqual(credentials.bot_token, "secret")
            self.assertEqual(store.load(), credentials)
            self.assertEqual(requests[0].method, "POST")
            self.assertEqual(requests[1].method, "GET")
            self.assertNotIn("Authorization", requests[1].headers)


if __name__ == "__main__":
    unittest.main()
