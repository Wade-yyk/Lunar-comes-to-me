"""Durable inbox, outbox, cursor, identity, and context storage for iLink."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from transport.base import OutboundPart

from .protocol import canonical_json, canonical_number, event_key, generate_client_id


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime] = None) -> str:
    return (value or _utc_now()).isoformat()


@dataclass(frozen=True)
class StoredInbound:
    id: int
    account_id: str
    event_key: str
    message_id: str
    seq: str
    peer_user_id: str
    chat_name: str
    content: str
    is_text: bool
    context_token: Optional[str]
    received_at: str


@dataclass(frozen=True)
class StoredOutbound:
    id: int
    account_id: str
    peer_user_id: str
    trigger_event_id: Optional[int]
    group_id: str
    seq_in_group: int
    kind: str
    content: str
    context_token: Optional[str]
    client_id: str
    run_id: str
    delay_before: float
    optional: bool
    status: str
    attempt_count: int


def _message_content(message: Mapping[str, Any]) -> tuple[str, bool, str]:
    items = message.get("item_list")
    if not isinstance(items, list):
        return "", False, "empty item_list"

    for item in items:
        if not isinstance(item, Mapping) or int(item.get("type") or 0) != 1:
            continue
        text_item = item.get("text_item")
        if isinstance(text_item, Mapping):
            text = str(text_item.get("text") or "").strip()
            if text:
                return text, True, ""

    placeholders = {2: "[图片]", 3: "[语音]", 4: "[文件]", 5: "[视频]"}
    for item in items:
        if not isinstance(item, Mapping):
            continue
        item_type = int(item.get("type") or 0)
        if item_type in placeholders:
            return placeholders[item_type], False, f"unsupported item type {item_type}"
    return "[不支持的消息]", False, "unsupported item type"


class ILinkStore:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn

    def _initialize(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sync_state (
                    account_id TEXT PRIMARY KEY,
                    get_updates_buf TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS peer_identity (
                    account_id TEXT NOT NULL,
                    peer_user_id TEXT NOT NULL,
                    chat_name TEXT NOT NULL,
                    source TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, peer_user_id),
                    UNIQUE (account_id, chat_name)
                );

                CREATE TABLE IF NOT EXISTS peer_context (
                    account_id TEXT NOT NULL,
                    peer_user_id TEXT NOT NULL,
                    latest_context_token TEXT NOT NULL,
                    token_updated_at TEXT NOT NULL,
                    PRIMARY KEY (account_id, peer_user_id)
                );

                CREATE TABLE IF NOT EXISTS inbound_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    event_key TEXT NOT NULL,
                    message_id TEXT NOT NULL DEFAULT '',
                    seq TEXT NOT NULL DEFAULT '',
                    peer_user_id TEXT NOT NULL DEFAULT '',
                    chat_name TEXT,
                    message_type INTEGER NOT NULL DEFAULT 0,
                    content TEXT NOT NULL DEFAULT '',
                    is_text INTEGER NOT NULL DEFAULT 0,
                    context_token TEXT,
                    raw_json TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    claimed_at TEXT,
                    finished_at TEXT,
                    note TEXT,
                    UNIQUE (account_id, event_key)
                );

                CREATE INDEX IF NOT EXISTS idx_inbound_pending
                    ON inbound_events(account_id, status, id);

                CREATE TABLE IF NOT EXISTS outbound_messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    account_id TEXT NOT NULL,
                    peer_user_id TEXT NOT NULL,
                    trigger_event_id INTEGER,
                    group_id TEXT NOT NULL,
                    seq_in_group INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    content TEXT NOT NULL,
                    context_token TEXT,
                    client_id TEXT NOT NULL,
                    run_id TEXT NOT NULL,
                    delay_before REAL NOT NULL DEFAULT 0,
                    optional INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    last_errcode INTEGER,
                    last_error TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (trigger_event_id) REFERENCES inbound_events(id),
                    UNIQUE (account_id, group_id, seq_in_group)
                );

                CREATE INDEX IF NOT EXISTS idx_outbound_group
                    ON outbound_messages(account_id, group_id, seq_in_group);
                CREATE INDEX IF NOT EXISTS idx_outbound_recent
                    ON outbound_messages(account_id, peer_user_id, status, updated_at);
                """
            )

    def get_cursor(self, account_id: str) -> str:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT get_updates_buf FROM sync_state WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        return str(row["get_updates_buf"]) if row else ""

    def bind_identity(
        self,
        account_id: str,
        peer_user_id: str,
        chat_name: str,
        source: str,
    ) -> None:
        peer_user_id = peer_user_id.strip()
        chat_name = chat_name.strip()
        if not peer_user_id or not chat_name:
            raise ValueError("peer_user_id and chat_name are required")
        now = _iso()
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "DELETE FROM peer_identity WHERE account_id = ? AND chat_name = ? AND peer_user_id != ?",
                (account_id, chat_name, peer_user_id),
            )
            conn.execute(
                """INSERT INTO peer_identity(
                       account_id, peer_user_id, chat_name, source, updated_at
                   ) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(account_id, peer_user_id) DO UPDATE SET
                       chat_name = excluded.chat_name,
                       source = excluded.source,
                       updated_at = excluded.updated_at""",
                (account_id, peer_user_id, chat_name, source, now),
            )
            conn.execute(
                """UPDATE inbound_events SET chat_name = ?
                   WHERE account_id = ? AND peer_user_id = ?
                     AND status = 'pending'""",
                (chat_name, account_id, peer_user_id),
            )
            conn.commit()

    def resolve_chat(self, account_id: str, peer_user_id: str) -> Optional[str]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """SELECT chat_name FROM peer_identity
                   WHERE account_id = ? AND peer_user_id = ?""",
                (account_id, peer_user_id),
            ).fetchone()
        return str(row["chat_name"]) if row else None

    def resolve_user(self, account_id: str, chat_name: str) -> Optional[str]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """SELECT peer_user_id FROM peer_identity
                   WHERE account_id = ? AND chat_name = ?""",
                (account_id, chat_name),
            ).fetchone()
        return str(row["peer_user_id"]) if row else None

    def latest_context_token(self, account_id: str, peer_user_id: str) -> Optional[str]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """SELECT latest_context_token FROM peer_context
                   WHERE account_id = ? AND peer_user_id = ?""",
                (account_id, peer_user_id),
            ).fetchone()
        return str(row["latest_context_token"]) if row else None

    def ingest_updates(
        self,
        account_id: str,
        messages: Sequence[Mapping[str, Any]],
        get_updates_buf: Optional[str],
        *,
        fault_hook: Optional[Callable[[], None]] = None,
    ) -> int:
        now = _iso()
        inserted = 0
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for message in messages:
                    peer_user_id = str(message.get("from_user_id") or "").strip()
                    token = str(message.get("context_token") or "").strip()
                    message_type = int(message.get("message_type") or 0)
                    content, is_text, note = _message_content(message)
                    identity = conn.execute(
                        """SELECT chat_name FROM peer_identity
                           WHERE account_id = ? AND peer_user_id = ?""",
                        (account_id, peer_user_id),
                    ).fetchone()
                    chat_name = str(identity["chat_name"]) if identity else None
                    status = "pending"
                    if message_type != 1:
                        status = "skipped"
                        note = f"ignored message_type={message_type}"
                    elif not peer_user_id:
                        status = "skipped"
                        note = "missing from_user_id"
                    cursor = conn.execute(
                        """INSERT OR IGNORE INTO inbound_events(
                               account_id, event_key, message_id, seq,
                               peer_user_id, chat_name, message_type, content,
                               is_text, context_token, raw_json, received_at,
                               status, finished_at, note
                           ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            account_id,
                            event_key(message),
                            canonical_number(message.get("message_id"))
                            if message.get("message_id") is not None
                            else "",
                            canonical_number(message.get("seq"))
                            if message.get("seq") is not None
                            else "",
                            peer_user_id,
                            chat_name,
                            message_type,
                            content,
                            int(is_text),
                            token or None,
                            canonical_json(message),
                            now,
                            status,
                            now if status == "skipped" else None,
                            note or None,
                        ),
                    )
                    was_inserted = max(0, cursor.rowcount)
                    inserted += was_inserted
                    if was_inserted and peer_user_id and token:
                        conn.execute(
                            """INSERT INTO peer_context(
                                   account_id, peer_user_id,
                                   latest_context_token, token_updated_at
                               ) VALUES (?, ?, ?, ?)
                               ON CONFLICT(account_id, peer_user_id) DO UPDATE SET
                                   latest_context_token = excluded.latest_context_token,
                                   token_updated_at = excluded.token_updated_at""",
                            (account_id, peer_user_id, token, now),
                        )
                if get_updates_buf is not None:
                    conn.execute(
                        """INSERT INTO sync_state(account_id, get_updates_buf, updated_at)
                           VALUES (?, ?, ?)
                           ON CONFLICT(account_id) DO UPDATE SET
                               get_updates_buf = excluded.get_updates_buf,
                               updated_at = excluded.updated_at""",
                        (account_id, str(get_updates_buf), now),
                    )
                if fault_hook is not None:
                    fault_hook()
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return inserted

    def claim_pending(
        self,
        account_id: str,
        allowed_chats: Iterable[str],
        *,
        limit: int = 20,
        stale_pending_hours: float = 2.0,
    ) -> list[StoredInbound]:
        allowed = tuple(dict.fromkeys(str(item) for item in allowed_chats if str(item)))
        if not allowed:
            return []
        now = _iso()
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if stale_pending_hours > 0:
                cutoff = _iso(_utc_now() - timedelta(hours=stale_pending_hours))
                conn.execute(
                    """UPDATE inbound_events
                       SET status = 'skipped', finished_at = ?, note = 'stale pending event'
                       WHERE account_id = ? AND status = 'pending' AND received_at < ?""",
                    (now, account_id, cutoff),
                )
            placeholders = ",".join("?" for _ in allowed)
            rows = conn.execute(
                f"""SELECT * FROM inbound_events
                    WHERE account_id = ? AND status = 'pending'
                      AND chat_name IN ({placeholders})
                    ORDER BY id LIMIT ?""",
                (account_id, *allowed, max(1, int(limit))),
            ).fetchall()
            for row in rows:
                conn.execute(
                    """UPDATE inbound_events SET status = 'processing', claimed_at = ?
                       WHERE id = ? AND status = 'pending'""",
                    (now, row["id"]),
                )
            conn.commit()
        return [
            StoredInbound(
                id=int(row["id"]),
                account_id=str(row["account_id"]),
                event_key=str(row["event_key"]),
                message_id=str(row["message_id"]),
                seq=str(row["seq"]),
                peer_user_id=str(row["peer_user_id"]),
                chat_name=str(row["chat_name"]),
                content=str(row["content"]),
                is_text=bool(row["is_text"]),
                context_token=str(row["context_token"]) if row["context_token"] else None,
                received_at=str(row["received_at"]),
            )
            for row in rows
        ]

    def mark_event(self, event_id: int, status: str, note: str = "") -> None:
        finished = _iso() if status in {"sent", "failed", "skipped", "send_unknown"} else None
        with self._lock, self._connect() as conn:
            conn.execute(
                """UPDATE inbound_events SET status = ?, finished_at = ?, note = ?
                   WHERE id = ?""",
                (status, finished, note or None, int(event_id)),
            )

    def recover(self, account_id: str) -> dict[str, int]:
        now = _iso()
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            uncertain = conn.execute(
                """UPDATE outbound_messages
                   SET status = 'send_unknown', updated_at = ?,
                       last_error = 'process stopped while send was in progress'
                   WHERE account_id = ? AND status = 'sending'""",
                (now, account_id),
            ).rowcount
            conn.execute(
                """UPDATE outbound_messages SET status = 'canceled', updated_at = ?
                   WHERE account_id = ? AND status = 'pending'
                     AND group_id IN (
                         SELECT group_id FROM outbound_messages
                         WHERE account_id = ? AND status IN ('send_unknown', 'failed')
                     )""",
                (now, account_id, account_id),
            )
            conn.execute(
                """UPDATE inbound_events SET status = 'send_unknown', finished_at = ?,
                       note = 'outbound result unknown after restart'
                   WHERE account_id = ? AND id IN (
                       SELECT trigger_event_id FROM outbound_messages
                       WHERE account_id = ? AND status = 'send_unknown'
                         AND trigger_event_id IS NOT NULL
                   )""",
                (now, account_id, account_id),
            )
            reset = conn.execute(
                """UPDATE inbound_events SET status = 'pending', claimed_at = NULL,
                       note = 'recovered unfinished model task'
                   WHERE account_id = ? AND status = 'processing'
                     AND NOT EXISTS (
                         SELECT 1 FROM outbound_messages o
                         WHERE o.trigger_event_id = inbound_events.id
                     )""",
                (account_id,),
            ).rowcount
            conn.commit()
        return {"sending_to_unknown": max(0, uncertain), "processing_to_pending": max(0, reset)}

    def prepare_outbox(
        self,
        *,
        account_id: str,
        peer_user_id: str,
        trigger_event_id: Optional[int],
        group_id: str,
        run_id: str,
        context_token: Optional[str],
        parts: Sequence[OutboundPart],
    ) -> str:
        if not parts:
            if trigger_event_id is not None:
                self.mark_event(trigger_event_id, "skipped", "empty reply")
            return group_id
        now = _iso()
        with self._lock, self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if trigger_event_id is not None:
                existing = conn.execute(
                    """SELECT group_id FROM outbound_messages
                       WHERE account_id = ? AND trigger_event_id = ?
                       ORDER BY id LIMIT 1""",
                    (account_id, trigger_event_id),
                ).fetchone()
                if existing:
                    conn.commit()
                    return str(existing["group_id"])
            for index, part in enumerate(parts):
                conn.execute(
                    """INSERT INTO outbound_messages(
                           account_id, peer_user_id, trigger_event_id, group_id,
                           seq_in_group, kind, content, context_token, client_id,
                           run_id, delay_before, optional, status,
                           created_at, updated_at
                       ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                    (
                        account_id,
                        peer_user_id,
                        trigger_event_id,
                        group_id,
                        index,
                        part.kind,
                        part.content,
                        context_token,
                        generate_client_id(),
                        run_id,
                        max(0.0, float(part.delay_before)),
                        int(part.optional),
                        now,
                        now,
                    ),
                )
            if trigger_event_id is not None:
                conn.execute(
                    """UPDATE inbound_events SET status = 'reply_ready'
                       WHERE id = ? AND status IN ('processing', 'reply_ready')""",
                    (trigger_event_id,),
                )
            conn.commit()
        return group_id

    @staticmethod
    def _outbound_from_row(row: sqlite3.Row) -> StoredOutbound:
        return StoredOutbound(
            id=int(row["id"]),
            account_id=str(row["account_id"]),
            peer_user_id=str(row["peer_user_id"]),
            trigger_event_id=int(row["trigger_event_id"])
            if row["trigger_event_id"] is not None
            else None,
            group_id=str(row["group_id"]),
            seq_in_group=int(row["seq_in_group"]),
            kind=str(row["kind"]),
            content=str(row["content"]),
            context_token=str(row["context_token"]) if row["context_token"] else None,
            client_id=str(row["client_id"]),
            run_id=str(row["run_id"]),
            delay_before=float(row["delay_before"]),
            optional=bool(row["optional"]),
            status=str(row["status"]),
            attempt_count=int(row["attempt_count"]),
        )

    def outbox_group(self, account_id: str, group_id: str) -> list[StoredOutbound]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """SELECT * FROM outbound_messages
                   WHERE account_id = ? AND group_id = ?
                   ORDER BY seq_in_group""",
                (account_id, group_id),
            ).fetchall()
        return [self._outbound_from_row(row) for row in rows]

    def pending_groups(self, account_id: str) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """SELECT group_id, MIN(id) AS first_id FROM outbound_messages
                   WHERE account_id = ? AND status = 'pending'
                   GROUP BY group_id ORDER BY first_id""",
                (account_id,),
            ).fetchall()
        return [str(row["group_id"]) for row in rows]

    def claim_outbound(self, outbound_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """UPDATE outbound_messages
                   SET status = 'sending', attempt_count = attempt_count + 1,
                       updated_at = ?
                   WHERE id = ? AND status = 'pending'""",
                (_iso(), int(outbound_id)),
            )
        return cursor.rowcount == 1

    def mark_outbound(
        self,
        outbound_id: int,
        status: str,
        *,
        error: str = "",
        errcode: Optional[int] = None,
    ) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """UPDATE outbound_messages
                   SET status = ?, last_error = ?, last_errcode = ?, updated_at = ?
                   WHERE id = ?""",
                (status, error[:1000] or None, errcode, _iso(), int(outbound_id)),
            )

    def reset_outbound_for_safe_retry(self, outbound_id: int, error: str) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """UPDATE outbound_messages SET status = 'pending',
                       last_error = ?, updated_at = ?
                   WHERE id = ? AND status = 'sending'""",
                (error[:1000], _iso(), int(outbound_id)),
            )

    def cancel_group_after(self, account_id: str, group_id: str, seq_in_group: int) -> int:
        with self._lock, self._connect() as conn:
            cursor = conn.execute(
                """UPDATE outbound_messages SET status = 'canceled', updated_at = ?
                   WHERE account_id = ? AND group_id = ?
                     AND seq_in_group > ? AND status = 'pending'""",
                (_iso(), account_id, group_id, int(seq_in_group)),
            )
        return max(0, cursor.rowcount)

    def finalize_group(self, account_id: str, group_id: str, status: str) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """SELECT trigger_event_id FROM outbound_messages
                   WHERE account_id = ? AND group_id = ?
                     AND trigger_event_id IS NOT NULL LIMIT 1""",
                (account_id, group_id),
            ).fetchone()
            if row:
                conn.execute(
                    """UPDATE inbound_events SET status = ?, finished_at = ?, note = ?
                       WHERE id = ?""",
                    (
                        status,
                        _iso(),
                        "outbound group result unknown" if status == "send_unknown" else None,
                        int(row["trigger_event_id"]),
                    ),
                )

    def recent_send_count(self, account_id: str, peer_user_id: str, seconds: float = 60.0) -> int:
        cutoff = _iso(_utc_now() - timedelta(seconds=max(0.0, seconds)))
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """SELECT COUNT(*) AS count FROM outbound_messages
                   WHERE account_id = ? AND peer_user_id = ?
                     AND status IN ('sent', 'send_unknown') AND updated_at >= ?""",
                (account_id, peer_user_id, cutoff),
            ).fetchone()
        return int(row["count"]) if row else 0

    def seconds_since_last_send(self, account_id: str) -> Optional[float]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """SELECT updated_at FROM outbound_messages
                   WHERE account_id = ? AND status IN ('sent', 'send_unknown')
                   ORDER BY updated_at DESC LIMIT 1""",
                (account_id,),
            ).fetchone()
        if not row:
            return None
        try:
            value = datetime.fromisoformat(str(row["updated_at"]))
            return max(0.0, (_utc_now() - value).total_seconds())
        except ValueError:
            return None

    def seconds_until_send_allowed(
        self,
        account_id: str,
        peer_user_id: str,
        *,
        max_per_window: int,
        window_seconds: float,
        min_interval_seconds: float,
    ) -> float:
        now = _utc_now()
        window_seconds = max(0.001, float(window_seconds))
        cutoff = _iso(now - timedelta(seconds=window_seconds))
        with self._lock, self._connect() as conn:
            peer_rows = conn.execute(
                """SELECT updated_at FROM outbound_messages
                   WHERE account_id = ? AND peer_user_id = ?
                     AND status IN ('sent', 'send_unknown') AND updated_at >= ?
                   ORDER BY updated_at""",
                (account_id, peer_user_id, cutoff),
            ).fetchall()
            last_row = conn.execute(
                """SELECT updated_at FROM outbound_messages
                   WHERE account_id = ? AND status IN ('sent', 'send_unknown')
                   ORDER BY updated_at DESC LIMIT 1""",
                (account_id,),
            ).fetchone()

        delay = 0.0
        if len(peer_rows) >= max(1, int(max_per_window)):
            try:
                oldest = datetime.fromisoformat(str(peer_rows[0]["updated_at"]))
                delay = max(delay, (oldest + timedelta(seconds=window_seconds) - now).total_seconds())
            except ValueError:
                delay = max(delay, window_seconds)
        if last_row and min_interval_seconds > 0:
            try:
                last = datetime.fromisoformat(str(last_row["updated_at"]))
                delay = max(
                    delay,
                    (last + timedelta(seconds=min_interval_seconds) - now).total_seconds(),
                )
            except ValueError:
                delay = max(delay, float(min_interval_seconds))
        return max(0.0, delay)

    def outbox_report(self, account_id: str, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """SELECT id, peer_user_id, group_id, seq_in_group, kind, status,
                          attempt_count, last_errcode, last_error, updated_at
                   FROM outbound_messages WHERE account_id = ?
                     AND status IN ('failed', 'send_unknown')
                   ORDER BY id DESC LIMIT ?""",
                (account_id, max(1, int(limit))),
            ).fetchall()
        return [dict(row) for row in rows]

    def diagnostics(self, account_id: str) -> dict[str, int]:
        with self._lock, self._connect() as conn:
            inbound = conn.execute(
                """SELECT status, COUNT(*) AS count FROM inbound_events
                   WHERE account_id = ? GROUP BY status""",
                (account_id,),
            ).fetchall()
            outbound = conn.execute(
                """SELECT status, COUNT(*) AS count FROM outbound_messages
                   WHERE account_id = ? GROUP BY status""",
                (account_id,),
            ).fetchall()
        result = {f"inbound_{row['status']}": int(row["count"]) for row in inbound}
        result.update({f"outbound_{row['status']}": int(row["count"]) for row in outbound})
        return result
