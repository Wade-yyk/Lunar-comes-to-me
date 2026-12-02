"""Stable mapping between iLink user IDs and existing memory/session keys."""

from __future__ import annotations

import logging
from typing import Iterable, Mapping, Optional

from ilink.store import ILinkStore


LOGGER = logging.getLogger("moon_wechat_bot")


class IdentityMap:
    def __init__(
        self,
        store: ILinkStore,
        account_id: str,
        allowed_chats: Iterable[str],
        configured_peers: Mapping[str, str],
        scanner_user_id: str = "",
    ):
        self.store = store
        self.account_id = account_id
        self.allowed_chats = tuple(allowed_chats)
        explicit = 0
        for chat_name in self.allowed_chats:
            user_id = str(configured_peers.get(chat_name) or "").strip()
            if user_id:
                self.bind(chat_name, user_id, "config")
                explicit += 1

        scanner_user_id = scanner_user_id.strip()
        if scanner_user_id and len(self.allowed_chats) == 1 and explicit == 0:
            self.bind(self.allowed_chats[0], scanner_user_id, "qr_scanner")
            LOGGER.info(
                "Mapped sole allowed chat=%s to QR scanner iLink user",
                self.allowed_chats[0],
            )

    def bind(self, chat_name: str, peer_user_id: str, source: str) -> None:
        if chat_name not in self.allowed_chats:
            raise ValueError(f"chat is not whitelisted: {chat_name}")
        self.store.bind_identity(self.account_id, peer_user_id, chat_name, source)

    def chat_for_user(self, peer_user_id: str) -> Optional[str]:
        return self.store.resolve_chat(self.account_id, peer_user_id)

    def user_for_chat(self, chat_name: str) -> Optional[str]:
        if chat_name not in self.allowed_chats:
            return None
        return self.store.resolve_user(self.account_id, chat_name)
