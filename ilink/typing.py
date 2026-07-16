"""Best-effort iLink typing indicator with a per-peer ticket cache."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from .client import ILinkClient


LOGGER = logging.getLogger("moon_wechat_bot")


@dataclass
class _Ticket:
    value: str
    expires_at: float


@dataclass
class _Session:
    stop_event: threading.Event
    thread: threading.Thread


class ILinkTypingManager:
    def __init__(
        self,
        client: ILinkClient,
        *,
        enabled: bool = True,
        keepalive_seconds: float = 5.0,
        ticket_ttl_seconds: float = 24 * 60 * 60,
    ):
        self.client = client
        self.enabled = bool(enabled)
        self.keepalive_seconds = max(1.0, float(keepalive_seconds))
        self.ticket_ttl_seconds = max(60.0, float(ticket_ttl_seconds))
        self._lock = threading.RLock()
        self._tickets: dict[str, _Ticket] = {}
        self._sessions: dict[str, _Session] = {}
        self._closed = False

    def start(self, peer_user_id: str, context_token: str) -> None:
        if not self.enabled or not peer_user_id or not context_token:
            return
        self.stop(peer_user_id)
        stop_event = threading.Event()
        thread = threading.Thread(
            target=self._run_session,
            args=(peer_user_id, context_token, stop_event),
            name="ilink-typing",
            daemon=True,
        )
        session = _Session(stop_event=stop_event, thread=thread)
        with self._lock:
            if self._closed:
                return
            self._sessions[peer_user_id] = session
        thread.start()

    def stop(self, peer_user_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(peer_user_id, None)
        if session is not None:
            session.stop_event.set()

    def close(self) -> None:
        with self._lock:
            self._closed = True
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.stop_event.set()
        for session in sessions:
            session.thread.join(timeout=1.0)

    def _ticket_for(self, peer_user_id: str, context_token: str) -> str:
        now = time.monotonic()
        with self._lock:
            cached = self._tickets.get(peer_user_id)
            if cached and cached.expires_at > now:
                return cached.value
        payload = self.client.get_config(peer_user_id, context_token)
        ticket = str(payload.get("typing_ticket") or "").strip()
        if ticket:
            with self._lock:
                self._tickets[peer_user_id] = _Ticket(
                    value=ticket,
                    expires_at=now + self.ticket_ttl_seconds,
                )
        return ticket

    def _run_session(
        self,
        peer_user_id: str,
        context_token: str,
        stop_event: threading.Event,
    ) -> None:
        ticket = ""
        sent_typing = False
        try:
            if stop_event.is_set():
                return
            ticket = self._ticket_for(peer_user_id, context_token)
            if not ticket or stop_event.is_set():
                return
            while not stop_event.is_set():
                self.client.send_typing(peer_user_id, ticket, 1)
                sent_typing = True
                if stop_event.wait(self.keepalive_seconds):
                    break
        except Exception as exc:
            LOGGER.warning("iLink typing indicator failed error=%s", type(exc).__name__)
        finally:
            if sent_typing:
                try:
                    self.client.send_typing(peer_user_id, ticket, 2)
                except Exception as exc:
                    LOGGER.warning(
                        "iLink typing cancel failed error=%s", type(exc).__name__
                    )
            with self._lock:
                session = self._sessions.get(peer_user_id)
                if session and session.stop_event is stop_event:
                    self._sessions.pop(peer_user_id, None)
