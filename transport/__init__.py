"""Transport-neutral message types and adapters."""

from .base import (
    InboundMessage,
    MessageTransport,
    OutboundPart,
    ReplyEnvelope,
    SendResult,
)
from .config import ILinkSettings, TransportSettings

__all__ = [
    "ILinkSettings",
    "InboundMessage",
    "MessageTransport",
    "OutboundPart",
    "ReplyEnvelope",
    "SendResult",
    "TransportSettings",
]
