"""Durable iLink sender with conservative retry and uncertainty handling."""

from __future__ import annotations

import logging
import time
from typing import Optional

from transport.base import ReplyEnvelope, SendResult

from .client import (
    ILinkClient,
    ILinkDefiniteSendError,
    ILinkSafeConnectError,
    ILinkSessionExpired,
    ILinkUncertainSendError,
)
from .media import ILinkMediaUploader
from .store import ILinkStore, StoredOutbound


LOGGER = logging.getLogger("moon_wechat_bot")


class ILinkSender:
    def __init__(
        self,
        *,
        account_id: str,
        store: ILinkStore,
        client: ILinkClient,
        media_uploader: Optional[ILinkMediaUploader],
        min_interval_seconds: float,
        max_sends_per_minute: int,
        max_safe_retries: int = 2,
    ):
        self.account_id = account_id
        self.store = store
        self.client = client
        self.media_uploader = media_uploader
        self.min_interval_seconds = max(0.0, float(min_interval_seconds))
        self.max_sends_per_minute = max(1, int(max_sends_per_minute))
        self.max_safe_retries = max(0, int(max_safe_retries))

    def available_send_slots(self, peer_user_id: str) -> int:
        used = self.store.recent_send_count(
            self.account_id, peer_user_id, seconds=60.0
        )
        return max(0, self.max_sends_per_minute - used)

    def send(self, envelope: ReplyEnvelope, peer_user_id: str, context_token: str) -> SendResult:
        trigger_event_id: Optional[int]
        try:
            trigger_event_id = (
                int(envelope.trigger_event_id)
                if envelope.trigger_event_id is not None
                else None
            )
        except (TypeError, ValueError):
            trigger_event_id = None

        group_id = self.store.prepare_outbox(
            account_id=self.account_id,
            peer_user_id=peer_user_id,
            trigger_event_id=trigger_event_id,
            group_id=envelope.group_id,
            run_id=envelope.group_id,
            context_token=context_token,
            parts=envelope.parts,
        )
        return self.deliver_group(group_id)

    def resume_pending(self) -> list[SendResult]:
        return [
            self.deliver_group(group_id)
            for group_id in self.store.pending_groups(self.account_id)
        ]

    def deliver_group(self, group_id: str) -> SendResult:
        rows = self.store.outbox_group(self.account_id, group_id)
        if not rows:
            return SendResult(complete=True, any_sent=False, state="empty")

        text_sent = sum(row.kind == "text" for row in rows if row.status == "sent")
        image_sent = any(row.kind == "image" and row.status == "sent" for row in rows)
        any_sent = bool(text_sent or image_sent)
        for initial_row in rows:
            if initial_row.status in {"sent", "skipped", "canceled"}:
                continue
            if initial_row.status in {"send_unknown", "failed"}:
                return SendResult(
                    complete=False,
                    any_sent=any_sent,
                    text_parts_sent=text_sent,
                    image_sent=image_sent,
                    state=initial_row.status,
                )

            outcome = self._deliver_one(initial_row)
            if outcome == "sent":
                any_sent = True
                if initial_row.kind == "text":
                    text_sent += 1
                elif initial_row.kind == "image":
                    image_sent = True
                continue
            if outcome == "skipped":
                continue

            self.store.cancel_group_after(
                self.account_id, group_id, initial_row.seq_in_group
            )
            self.store.finalize_group(self.account_id, group_id, outcome)
            return SendResult(
                complete=False,
                any_sent=any_sent,
                text_parts_sent=text_sent,
                image_sent=image_sent,
                state=outcome,
            )

        self.store.finalize_group(self.account_id, group_id, "sent")
        return SendResult(
            complete=True,
            any_sent=any_sent,
            text_parts_sent=text_sent,
            image_sent=image_sent,
            state="sent",
        )

    def _deliver_one(self, initial_row: StoredOutbound) -> str:
        while True:
            current = next(
                (
                    row
                    for row in self.store.outbox_group(
                        self.account_id, initial_row.group_id
                    )
                    if row.id == initial_row.id
                ),
                initial_row,
            )
            if current.status != "pending":
                return current.status

            delay = max(
                current.delay_before,
                self.store.seconds_until_send_allowed(
                    self.account_id,
                    current.peer_user_id,
                    max_per_window=self.max_sends_per_minute,
                    window_seconds=60.0,
                    min_interval_seconds=self.min_interval_seconds,
                ),
            )
            if delay > 0:
                time.sleep(delay)
            if not self.store.claim_outbound(current.id):
                continue
            attempt_number = current.attempt_count + 1

            try:
                self._send_claimed(current)
            except ILinkSafeConnectError as exc:
                if attempt_number <= self.max_safe_retries:
                    self.store.reset_outbound_for_safe_retry(current.id, str(exc))
                    time.sleep(min(2.0, 0.25 * attempt_number))
                    continue
                self.store.mark_outbound(current.id, "failed", error=str(exc))
                return "failed"
            except ILinkSessionExpired as exc:
                self.store.mark_outbound(
                    current.id, "failed", error=str(exc), errcode=exc.errcode
                )
                LOGGER.error("iLink send rejected because session expired")
                return "failed"
            except ILinkDefiniteSendError as exc:
                self.store.mark_outbound(current.id, "failed", error=str(exc))
                return "failed"
            except ILinkUncertainSendError as exc:
                self.store.mark_outbound(current.id, "send_unknown", error=str(exc))
                return "send_unknown"
            except Exception as exc:
                status = "skipped" if current.optional else "failed"
                self.store.mark_outbound(current.id, status, error=str(exc))
                LOGGER.error(
                    "iLink local send preparation failed kind=%s optional=%s error=%s",
                    current.kind,
                    current.optional,
                    type(exc).__name__,
                )
                return status

            self.store.mark_outbound(current.id, "sent")
            return "sent"

    def _send_claimed(self, row: StoredOutbound) -> None:
        if row.kind == "text":
            self.client.send_text(
                to_user_id=row.peer_user_id,
                text=row.content,
                context_token=row.context_token,
                client_id=row.client_id,
                run_id=row.run_id,
            )
            return
        if row.kind == "image":
            if self.media_uploader is None:
                raise RuntimeError("iLink media uploader is not configured")
            uploaded = self.media_uploader.upload_image(row.content, row.peer_user_id)
            self.client.send_item(
                to_user_id=row.peer_user_id,
                item=uploaded.to_message_item(),
                context_token=row.context_token,
                client_id=row.client_id,
                run_id=row.run_id,
            )
            return
        raise ValueError(f"unsupported iLink outbound kind: {row.kind}")
