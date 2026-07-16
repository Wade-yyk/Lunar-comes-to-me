"""Configuration objects shared by transport implementations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


@dataclass(frozen=True)
class ILinkSettings:
    credentials_file: str = "data/ilink/credentials.json"
    state_database_file: str = "data/ilink/ilink_state.db"
    long_poll_read_timeout_seconds: float = 35.0
    send_min_interval_seconds: float = 1.0
    max_sends_per_minute: int = 6
    stale_pending_hours: float = 2.0
    typing_enabled: bool = True
    typing_keepalive_seconds: float = 5.0
    peers: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, value: Any) -> "ILinkSettings":
        data = _mapping(value)
        peers: dict[str, str] = {}
        for chat_name, raw in _mapping(data.get("peers")).items():
            name = str(chat_name).strip()
            if not name:
                continue
            if isinstance(raw, Mapping):
                user_id = str(raw.get("user_id", "")).strip()
            else:
                user_id = str(raw or "").strip()
            peers[name] = user_id

        settings = cls(
            credentials_file=str(
                data.get("credentials_file", "data/ilink/credentials.json")
            ),
            state_database_file=str(
                data.get("state_database_file", "data/ilink/ilink_state.db")
            ),
            long_poll_read_timeout_seconds=float(
                data.get("long_poll_read_timeout_seconds", 35.0)
            ),
            send_min_interval_seconds=float(
                data.get("send_min_interval_seconds", 1.0)
            ),
            max_sends_per_minute=int(data.get("max_sends_per_minute", 6)),
            stale_pending_hours=float(data.get("stale_pending_hours", 2.0)),
            typing_enabled=bool(data.get("typing_enabled", True)),
            typing_keepalive_seconds=float(
                data.get("typing_keepalive_seconds", 5.0)
            ),
            peers=peers,
        )
        if settings.long_poll_read_timeout_seconds < 5:
            raise ValueError("transport.ilink.long_poll_read_timeout_seconds 不能小于 5")
        if settings.send_min_interval_seconds < 0:
            raise ValueError("transport.ilink.send_min_interval_seconds 不能小于 0")
        if settings.max_sends_per_minute < 1:
            raise ValueError("transport.ilink.max_sends_per_minute 必须大于 0")
        if settings.stale_pending_hours < 0:
            raise ValueError("transport.ilink.stale_pending_hours 不能小于 0")
        if settings.typing_keepalive_seconds < 1:
            raise ValueError("transport.ilink.typing_keepalive_seconds 不能小于 1")
        return settings


@dataclass(frozen=True)
class TransportSettings:
    mode: str = "uia"
    ilink: ILinkSettings = field(default_factory=ILinkSettings)

    @classmethod
    def from_mapping(cls, value: Any) -> "TransportSettings":
        data = _mapping(value)
        mode = str(data.get("mode", "uia")).strip().lower()
        if mode not in {"uia", "ilink"}:
            raise ValueError("transport.mode 只能是 uia 或 ilink，不支持自动回退")
        if "fallback_to_uia" in data or mode == "auto":
            raise ValueError("不支持自动回退 UIA；请显式选择 transport.mode 并重启")
        return cls(mode=mode, ilink=ILinkSettings.from_mapping(data.get("ilink")))
