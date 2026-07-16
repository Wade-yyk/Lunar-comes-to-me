"""Adapter from the existing desktop WeChat backends to MessageTransport."""

from __future__ import annotations

import logging
import time
from collections import deque
from pathlib import Path
from typing import Any, Iterable

from .base import InboundMessage, OutboundPart, ReplyEnvelope, SendResult


LOGGER = logging.getLogger("moon_wechat_bot")
TEXT_MESSAGE_TYPE = "friend"
IGNORED_MESSAGE_TYPES = {"self", "sys", "time", "recall"}
NON_TEXT_PREFIXES = (
    "[图片]",
    "[文件]",
    "[语音]",
    "[视频]",
    "[动画表情]",
    "[位置]",
    "[链接]",
)


class RecentMessageIds:
    def __init__(self, max_size: int):
        self._items: deque[str] = deque()
        self._set: set[str] = set()
        self._max_size = max(1, max_size)

    def add_if_new(self, message_id: str) -> bool:
        if not message_id:
            return True
        if message_id in self._set:
            return False
        self._items.append(message_id)
        self._set.add(message_id)
        while len(self._items) > self._max_size:
            self._set.discard(self._items.popleft())
        return True


def _chat_name(chat: Any) -> str:
    return str(getattr(chat, "who", None) or getattr(chat, "name", None) or chat).strip()


def normalize_uia_messages(
    raw_messages: Any,
    allowed_chats: Iterable[str],
    recent_ids: RecentMessageIds,
) -> list[InboundMessage]:
    if not isinstance(raw_messages, dict):
        return []

    allowed = set(allowed_chats)
    normalized: list[InboundMessage] = []
    for chat, messages in raw_messages.items():
        chat_name = _chat_name(chat)
        if chat_name not in allowed:
            continue
        for message in messages or []:
            message_type = str(getattr(message, "type", "")).lower()
            if message_type in IGNORED_MESSAGE_TYPES or message_type != TEXT_MESSAGE_TYPE:
                continue
            content = str(getattr(message, "content", "") or "").strip()
            if not content:
                continue
            message_id = str(getattr(message, "id", "") or "")
            if not recent_ids.add_if_new(message_id):
                continue
            sender = str(getattr(message, "sender", "") or chat_name)
            normalized.append(
                InboundMessage(
                    chat_name=chat_name,
                    sender=sender,
                    content=content,
                    message_id=message_id,
                    is_text=not content.startswith(NON_TEXT_PREFIXES),
                    transport_name="uia",
                )
            )
    return normalized


class UIATransport:
    name = "uia"

    def __init__(self, backend: Any, allowed_chats: Iterable[str], dedup_cache_size: int):
        self.backend = backend
        self.allowed_chats = tuple(allowed_chats)
        self.recent_ids = RecentMessageIds(dedup_cache_size)
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        for chat_name in self.allowed_chats:
            self.backend.AddListenChat(who=chat_name)
            LOGGER.info("Listening to whitelisted chat=%s transport=uia", chat_name)
        self._started = True

    def receive(self, timeout: float = 0.0) -> list[InboundMessage]:
        messages = normalize_uia_messages(
            self.backend.GetListenMessage(),
            self.allowed_chats,
            self.recent_ids,
        )
        if not messages and timeout > 0:
            time.sleep(timeout)
        return messages

    def available_send_slots(self, chat_name: str) -> int:
        getter = getattr(self.backend, "AvailableSendSlots", None)
        if not callable(getter):
            return 1_000_000
        try:
            return max(0, int(getter(who=chat_name)))
        except Exception:
            return 1_000_000

    def send(self, envelope: ReplyEnvelope) -> SendResult:
        text_sent = 0
        image_sent = False
        for part in envelope.parts:
            if part.delay_before > 0:
                time.sleep(part.delay_before)
            if part.kind == "text":
                self.backend.SendMsg(part.content, who=envelope.chat_name)
                text_sent += 1
                continue
            if part.kind == "image":
                send_files = getattr(self.backend, "SendFiles", None)
                if not callable(send_files):
                    LOGGER.warning("Current UIA backend cannot send expression images")
                    continue
                try:
                    send_files(part.content, who=envelope.chat_name)
                    image_sent = True
                except Exception as exc:
                    if not part.optional:
                        raise
                    LOGGER.error(
                        "Failed to send optional expression chat=%s file=%s error=%s",
                        envelope.chat_name,
                        Path(part.content).name,
                        type(exc).__name__,
                    )
                continue
            raise ValueError(f"Unsupported outbound part kind: {part.kind}")
        return SendResult(
            complete=True,
            any_sent=bool(text_sent or image_sent),
            text_parts_sent=text_sent,
            image_sent=image_sent,
        )

    def stop(self) -> None:
        self._started = False

    def diagnostics(self) -> dict[str, Any]:
        diagnostics = getattr(self.backend, "diagnostics", None)
        details = diagnostics() if callable(diagnostics) else {}
        return {"transport": self.name, "backend": type(self.backend).__name__, **details}
