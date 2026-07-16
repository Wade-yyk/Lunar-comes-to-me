"""Current Tencent iLink image-upload protocol (no local media cache)."""

from __future__ import annotations

import base64
import hashlib
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import quote

import httpx
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad

from .client import ILinkClient
from .protocol import DEFAULT_CDN_BASE_URL


def aes_ecb_encrypt(plaintext: bytes, key: bytes) -> bytes:
    if len(key) != 16:
        raise ValueError("iLink CDN AES key must contain exactly 16 bytes")
    return AES.new(key, AES.MODE_ECB).encrypt(pad(plaintext, AES.block_size))


def aes_ecb_padded_size(plaintext_size: int) -> int:
    return ((max(0, int(plaintext_size)) // AES.block_size) + 1) * AES.block_size


@dataclass(frozen=True)
class UploadedImage:
    filekey: str
    download_encrypted_query_param: str
    aeskey_hex: str
    plaintext_size: int
    ciphertext_size: int

    def to_message_item(self) -> dict:
        # The official client base64-encodes the ASCII hex representation.
        encoded_key = base64.b64encode(self.aeskey_hex.encode("ascii")).decode("ascii")
        return {
            "type": 2,
            "image_item": {
                "media": {
                    "encrypt_query_param": self.download_encrypted_query_param,
                    "aes_key": encoded_key,
                    "encrypt_type": 1,
                },
                "mid_size": self.ciphertext_size,
            },
        }


class ILinkMediaUploader:
    def __init__(
        self,
        api_client: ILinkClient,
        *,
        cdn_base_url: str = DEFAULT_CDN_BASE_URL,
        client: Optional[httpx.Client] = None,
        max_upload_attempts: int = 3,
    ):
        self.api_client = api_client
        self.cdn_base_url = cdn_base_url.rstrip("/")
        self._client = client or httpx.Client()
        self._owns_client = client is None
        self.max_upload_attempts = max(1, int(max_upload_attempts))

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def upload_image(self, file_path: str | Path, to_user_id: str) -> UploadedImage:
        path = Path(file_path).resolve()
        plaintext = path.read_bytes()
        if not plaintext:
            raise ValueError(f"image file is empty: {path.name}")

        raw_size = len(plaintext)
        filekey = secrets.token_hex(16)
        aes_key = secrets.token_bytes(16)
        ciphertext = aes_ecb_encrypt(plaintext, aes_key)
        upload = self.api_client.get_upload_url(
            {
                "filekey": filekey,
                "media_type": 1,
                "to_user_id": to_user_id,
                "rawsize": raw_size,
                "rawfilemd5": hashlib.md5(plaintext).hexdigest(),
                "filesize": len(ciphertext),
                "no_need_thumb": True,
                "aeskey": aes_key.hex(),
            }
        )
        full_url = str(upload.get("upload_full_url") or "").strip()
        upload_param = str(upload.get("upload_param") or "").strip()
        if full_url:
            upload_url = full_url
        elif upload_param:
            upload_url = (
                f"{self.cdn_base_url}/upload?encrypted_query_param="
                f"{quote(upload_param, safe='')}&filekey={quote(filekey, safe='')}"
            )
        else:
            raise RuntimeError("getUploadUrl returned no upload URL")

        download_param = self._upload_ciphertext(upload_url, ciphertext)
        return UploadedImage(
            filekey=filekey,
            download_encrypted_query_param=download_param,
            aeskey_hex=aes_key.hex(),
            plaintext_size=raw_size,
            ciphertext_size=len(ciphertext),
        )

    def _upload_ciphertext(self, upload_url: str, ciphertext: bytes) -> str:
        last_error: Optional[Exception] = None
        for attempt in range(1, self.max_upload_attempts + 1):
            try:
                response = self._client.post(
                    upload_url,
                    headers={"Content-Type": "application/octet-stream"},
                    content=ciphertext,
                    timeout=30.0,
                )
                if 400 <= response.status_code < 500:
                    detail = response.headers.get("x-error-message") or response.text
                    raise ValueError(
                        f"CDN upload client error {response.status_code}: {detail[:300]}"
                    )
                if response.status_code != 200:
                    detail = response.headers.get("x-error-message") or "server error"
                    raise RuntimeError(
                        f"CDN upload server error {response.status_code}: {detail[:300]}"
                    )
                download_param = response.headers.get("x-encrypted-param", "").strip()
                if not download_param:
                    raise RuntimeError("CDN response missing x-encrypted-param")
                return download_param
            except ValueError:
                raise
            except (httpx.HTTPError, RuntimeError) as exc:
                last_error = exc
                if attempt < self.max_upload_attempts:
                    time.sleep(min(2.0, 0.25 * (2 ** (attempt - 1))))
        raise RuntimeError(
            f"CDN upload failed after {self.max_upload_attempts} attempts"
        ) from last_error
