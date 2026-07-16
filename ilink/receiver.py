"""Validate poll responses and atomically persist their messages and cursor."""

from __future__ import annotations

import threading
from typing import Any, Mapping, Sequence

from .store import ILinkStore


class ILinkReceiver:
    def __init__(self, store: ILinkStore, account_id: str, wake_event: threading.Event):
        self.store = store
        self.account_id = account_id
        self.wake_event = wake_event

    def accept(self, payload: Mapping[str, Any]) -> int:
        raw_messages = payload.get("msgs")
        messages: Sequence[Mapping[str, Any]]
        if isinstance(raw_messages, list):
            messages = [item for item in raw_messages if isinstance(item, Mapping)]
        else:
            messages = []
        cursor_value = payload.get("get_updates_buf")
        cursor = str(cursor_value) if cursor_value is not None else None
        inserted = self.store.ingest_updates(self.account_id, messages, cursor)
        if inserted:
            self.wake_event.set()
        return inserted
