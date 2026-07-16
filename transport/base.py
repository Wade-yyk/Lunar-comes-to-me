"""Transport-neutral contracts used by the bot orchestration layer."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Protocol, runtime_checkable


@dataclass(frozen=True)
class InboundMessage:
    """One normalized message delivered by a transport."""

    chat_name: str
    sender: str
    content: str
    message_id: str
    is_text: bool
    event_id: Optional[str] = None
    peer_user_id: Optional[str] = None
    context_token: Optional[str] = None
    transport_name: str = "uia"


@dataclass(frozen=True)
class OutboundPart:
    """One independently sent part of a reply group."""

    kind: str
    content: str
    delay_before: float = 0.0
    optional: bool = False


@dataclass(frozen=True)
class ReplyEnvelope:
    """A complete reply plus the inbound event that caused it."""

    chat_name: str
    parts: tuple[OutboundPart, ...]
    group_id: str
    trigger_event_id: Optional[str] = None
    trigger_message_id: Optional[str] = None
    peer_user_id: Optional[str] = None
    context_token: Optional[str] = None
    proactive: bool = False


@dataclass(frozen=True)
class SendResult:
    """Transport result without exposing backend-specific response objects."""

    complete: bool
    any_sent: bool
    text_parts_sent: int = 0
    image_sent: bool = False
    state: str = "sent"


@runtime_checkable
class MessageTransport(Protocol):
    name: str

    def start(self) -> None:
        """Initialize the selected transport."""

    def receive(self, timeout: float = 0.0) -> list[InboundMessage]:
        """Return normalized inbound messages, waiting up to timeout seconds."""

    def available_send_slots(self, chat_name: str) -> int:
        """Return the current safety-budget slots for one peer."""

    def send(self, envelope: ReplyEnvelope) -> SendResult:
        """Send one durable or immediate reply group."""

    def stop(self) -> None:
        """Stop polling and release transport resources."""

    def diagnostics(self) -> dict[str, Any]:
        """Return non-secret health information."""
