"""Wire constants mirrored from Tencent/openclaw-weixin v2.4.6."""

from __future__ import annotations

import base64
import json
import secrets
import time
from hashlib import sha256
from typing import Any, Mapping


PROTOCOL_VERSION = "2.4.6"
PROTOCOL_REVISION = "cef0bfc390393f716903e16d50408118047f87e0"
ILINK_APP_ID = "bot"
DEFAULT_BASE_URL = "https://ilinkai.weixin.qq.com"
DEFAULT_CDN_BASE_URL = "https://novac2c.cdn.weixin.qq.com/c2c"
DEFAULT_BOT_TYPE = "3"
DEFAULT_BOT_AGENT = "MoonBot/1.0"
STALE_TOKEN_ERRCODE = -14


def encode_client_version(version: str = PROTOCOL_VERSION) -> int:
    parts = []
    for raw in version.split(".")[:3]:
        try:
            parts.append(int(raw))
        except ValueError:
            parts.append(0)
    while len(parts) < 3:
        parts.append(0)
    major, minor, patch = parts
    return ((major & 0xFF) << 16) | ((minor & 0xFF) << 8) | (patch & 0xFF)


def build_base_info() -> dict[str, Any]:
    return {
        "channel_version": PROTOCOL_VERSION,
        "bot_agent": DEFAULT_BOT_AGENT,
    }


def build_common_headers() -> dict[str, str]:
    return {
        "iLink-App-Id": ILINK_APP_ID,
        "iLink-App-ClientVersion": str(encode_client_version()),
    }


def build_post_headers(token: str | None = None) -> dict[str, str]:
    random_uin = str(secrets.randbits(32)).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "AuthorizationType": "ilink_bot_token",
        "X-WECHAT-UIN": base64.b64encode(random_uin).decode("ascii"),
        **build_common_headers(),
    }
    if token and token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"
    return headers


def generate_client_id(prefix: str = "moonbot") -> str:
    return f"{prefix}:{int(time.time() * 1000)}-{secrets.token_hex(4)}"


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_number(value: Any) -> str:
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def event_key(message: Mapping[str, Any]) -> str:
    message_id = message.get("message_id")
    if message_id is not None and canonical_number(message_id):
        return f"mid:{canonical_number(message_id)}"

    seq = message.get("seq")
    if seq is not None and canonical_number(seq):
        sender = str(message.get("from_user_id") or "")
        session = str(message.get("session_id") or "")
        return f"seq:{canonical_number(seq)}:{sender}:{session}"

    digest = sha256(canonical_json(message).encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def redact_token(value: str | None) -> str:
    if not value:
        return "none"
    return f"{value[:4]}...(len={len(value)})"
