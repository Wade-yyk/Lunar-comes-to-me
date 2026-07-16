"""Turn durable inbox rows into transport-neutral inbound messages."""

from __future__ import annotations

from typing import Iterable

from transport.base import InboundMessage

from .store import ILinkStore


class ILinkDispatcher:
    def __init__(
        self,
        store: ILinkStore,
        account_id: str,
        allowed_chats: Iterable[str],
        stale_pending_hours: float,
    ):
        self.store = store
        self.account_id = account_id
        self.allowed_chats = tuple(allowed_chats)
        self.stale_pending_hours = stale_pending_hours

    def recover(self) -> dict[str, int]:
        return self.store.recover(self.account_id)

    def receive(self, limit: int = 20) -> list[InboundMessage]:
        rows = self.store.claim_pending(
            self.account_id,
            self.allowed_chats,
            limit=limit,
            stale_pending_hours=self.stale_pending_hours,
        )
        return [
            InboundMessage(
                chat_name=row.chat_name,
                sender=row.chat_name,
                content=row.content,
                message_id=row.message_id or row.event_key,
                is_text=row.is_text,
                event_id=str(row.id),
                peer_user_id=row.peer_user_id,
                context_token=row.context_token,
                transport_name="ilink",
            )
            for row in rows
        ]

    def mark_dry_run(self, event_id: str) -> None:
        self.store.mark_event(int(event_id), "skipped", "iLink dry-run")
