"""MessageTransport implementation backed by Tencent's direct iLink protocol."""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any, Iterable

from bot_core.identity_map import IdentityMap
from transport.base import InboundMessage, ReplyEnvelope, SendResult
from transport.config import ILinkSettings

from .auth import ILinkCredentialsStore
from .client import ILinkClient
from .dispatcher import ILinkDispatcher
from .media import ILinkMediaUploader
from .poller import ILinkPoller
from .receiver import ILinkReceiver
from .sender import ILinkSender
from .store import ILinkStore
from .typing import ILinkTypingManager


LOGGER = logging.getLogger("moon_wechat_bot")


def _project_path(project_dir: Path, configured: str) -> Path:
    path = Path(configured)
    return path.resolve() if path.is_absolute() else (project_dir / path).resolve()


class ILinkTransport:
    name = "ilink"

    def __init__(
        self,
        *,
        project_dir: Path,
        allowed_chats: Iterable[str],
        settings: ILinkSettings,
        dry_run: bool = False,
    ):
        self.project_dir = project_dir.resolve()
        self.allowed_chats = tuple(
            dict.fromkeys(str(chat).strip() for chat in allowed_chats if str(chat).strip())
        )
        self.settings = settings
        self.dry_run = bool(dry_run)
        self._started = False
        self._closed = False
        self._wake_event = threading.Event()

        credentials_path = _project_path(
            self.project_dir, settings.credentials_file
        )
        credentials_store = ILinkCredentialsStore(credentials_path, self.project_dir)
        credentials_store.assert_not_tracked()
        credentials = credentials_store.load()
        if credentials is None:
            raise RuntimeError(
                "iLink is not logged in. Run the QR login command before starting the bot."
            )
        self.credentials = credentials
        self.account_id = credentials.ilink_bot_id

        database_path = _project_path(
            self.project_dir, settings.state_database_file
        )
        self.store = ILinkStore(database_path)
        self.identity = IdentityMap(
            self.store,
            self.account_id,
            self.allowed_chats,
            settings.peers,
            scanner_user_id=credentials.ilink_user_id,
        )
        missing = [
            chat for chat in self.allowed_chats if self.identity.user_for_chat(chat) is None
        ]
        if missing:
            raise RuntimeError(
                "iLink peer mapping is missing for: " + ", ".join(missing)
            )

        self.receiver = ILinkReceiver(self.store, self.account_id, self._wake_event)
        self.dispatcher = ILinkDispatcher(
            self.store,
            self.account_id,
            self.allowed_chats,
            settings.stale_pending_hours,
        )
        self.client = ILinkClient(credentials.base_url, credentials.bot_token)
        self.media_uploader = ILinkMediaUploader(self.client)
        self.sender = ILinkSender(
            account_id=self.account_id,
            store=self.store,
            client=self.client,
            media_uploader=self.media_uploader,
            min_interval_seconds=settings.send_min_interval_seconds,
            max_sends_per_minute=settings.max_sends_per_minute,
        )
        self.typing = ILinkTypingManager(
            self.client,
            enabled=settings.typing_enabled,
            keepalive_seconds=settings.typing_keepalive_seconds,
        )
        self.poller = ILinkPoller(
            base_url=credentials.base_url,
            token=credentials.bot_token,
            account_id=self.account_id,
            store=self.store,
            receiver=self.receiver,
            initial_timeout_ms=int(
                settings.long_poll_read_timeout_seconds * 1000
            ),
        )

    def start(self) -> None:
        if self._started:
            return
        if self._closed:
            raise RuntimeError("iLink transport cannot be restarted after stop")
        recovery = self.dispatcher.recover()
        LOGGER.info(
            "iLink recovery send_unknown=%d model_tasks_requeued=%d",
            recovery["sending_to_unknown"],
            recovery["processing_to_pending"],
        )
        try:
            self.client.notify_start()
        except Exception as exc:
            LOGGER.warning("iLink notifyStart failed error=%s", type(exc).__name__)

        if not self.dry_run:
            resumed = self.sender.resume_pending()
            if resumed:
                LOGGER.info(
                    "iLink resumed durable outbox groups=%d incomplete=%d",
                    len(resumed),
                    sum(not result.complete for result in resumed),
                )
        self.poller.start()
        self._started = True
        LOGGER.info(
            "iLink transport started chats=%d dry_run=%s",
            len(self.allowed_chats),
            self.dry_run,
        )

    def receive(self, timeout: float = 0.0) -> list[InboundMessage]:
        if self.poller.fatal_error:
            raise RuntimeError(self.poller.fatal_error)
        messages = self.dispatcher.receive()
        if messages or timeout <= 0:
            return messages

        # Clear then re-check so a message arriving around the wait boundary is not lost.
        self._wake_event.clear()
        messages = self.dispatcher.receive()
        if messages:
            return messages
        self._wake_event.wait(timeout=max(0.0, float(timeout)))
        self._wake_event.clear()
        if self.poller.fatal_error:
            raise RuntimeError(self.poller.fatal_error)
        return self.dispatcher.receive()

    def acknowledge_dry_run(self, message: InboundMessage) -> None:
        if not self.dry_run:
            raise RuntimeError("dry-run acknowledgement requires dry_run=True")
        if message.event_id is not None:
            self.dispatcher.mark_dry_run(message.event_id)

    def start_typing(self, message: InboundMessage) -> None:
        if message.transport_name != self.name:
            return
        peer_user_id = str(message.peer_user_id or "").strip()
        context_token = str(message.context_token or "").strip()
        mapped = self.identity.user_for_chat(message.chat_name)
        if not peer_user_id or not context_token or mapped != peer_user_id:
            return
        self.typing.start(peer_user_id, context_token)

    def available_send_slots(self, chat_name: str) -> int:
        peer_user_id = self.identity.user_for_chat(chat_name)
        if not peer_user_id:
            return 0
        return self.sender.available_send_slots(peer_user_id)

    def send(self, envelope: ReplyEnvelope) -> SendResult:
        if self.dry_run:
            raise RuntimeError("iLink dry-run mode never sends messages")
        if envelope.chat_name not in self.allowed_chats:
            raise ValueError(f"chat is not whitelisted: {envelope.chat_name}")

        mapped_peer = self.identity.user_for_chat(envelope.chat_name)
        peer_user_id = str(envelope.peer_user_id or mapped_peer or "").strip()
        if not peer_user_id:
            raise RuntimeError(f"iLink peer mapping is missing: {envelope.chat_name}")
        if mapped_peer and mapped_peer != peer_user_id:
            raise RuntimeError("inbound iLink peer does not match the configured chat mapping")
        self.typing.stop(peer_user_id)

        if envelope.proactive:
            context_token = self.store.latest_context_token(
                self.account_id, peer_user_id
            )
            if not context_token:
                raise RuntimeError(
                    "cannot send a proactive iLink message before receiving a context token"
                )
        else:
            context_token = str(envelope.context_token or "").strip()
            if not context_token:
                raise RuntimeError(
                    "passive iLink reply is missing its triggering context token"
                )

        return self.sender.send(envelope, peer_user_id, context_token)

    def stop(self) -> None:
        if self._closed:
            return
        self._closed = True
        stopped = self.poller.stop(timeout=2.0)
        if not stopped:
            LOGGER.error("iLink poller did not stop within two seconds")
        self.typing.close()
        if self._started:
            try:
                self.client.notify_stop()
            except Exception as exc:
                LOGGER.warning("iLink notifyStop failed error=%s", type(exc).__name__)
        self.media_uploader.close()
        self.client.close()
        self._started = False

    def outbox_report(self, limit: int = 50) -> list[dict[str, Any]]:
        report = self.store.outbox_report(self.account_id, limit=limit)
        for row in report:
            peer_user_id = str(row.pop("peer_user_id", ""))
            row["chat_name"] = self.identity.chat_for_user(peer_user_id) or "unmapped"
        return report

    def diagnostics(self) -> dict[str, Any]:
        mapped = sum(
            self.identity.user_for_chat(chat) is not None for chat in self.allowed_chats
        )
        return {
            "transport": self.name,
            "started": self._started,
            "dry_run": self.dry_run,
            "protocol_version": self.credentials.protocol_version,
            "mapped_chats": mapped,
            "allowed_chats": len(self.allowed_chats),
            "poller": self.poller.diagnostics(),
            "store": self.store.diagnostics(self.account_id),
        }
