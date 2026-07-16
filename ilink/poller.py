"""Cancellable background long-poller for the iLink getUpdates endpoint."""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Optional
from urllib.parse import urljoin

import httpx

from .protocol import STALE_TOKEN_ERRCODE, build_base_info, build_post_headers
from .receiver import ILinkReceiver
from .store import ILinkStore


LOGGER = logging.getLogger("moon_wechat_bot")


class ILinkPoller:
    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        account_id: str,
        store: ILinkStore,
        receiver: ILinkReceiver,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        initial_timeout_ms: int = 35_000,
        min_backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 30.0,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.account_id = account_id
        self.store = store
        self.receiver = receiver
        self.transport = transport
        self.initial_timeout_ms = max(1_000, int(initial_timeout_ms))
        self.min_backoff_seconds = max(0.01, float(min_backoff_seconds))
        self.max_backoff_seconds = max(
            self.min_backoff_seconds, float(max_backoff_seconds)
        )

        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._main_task: Optional[asyncio.Task[None]] = None
        self._started = threading.Event()
        self._stopped = threading.Event()
        self._state_lock = threading.Lock()
        self._fatal_error = ""
        self._session_expired = False
        self._poll_count = 0
        self._network_error_count = 0

    @property
    def running(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    @property
    def fatal_error(self) -> str:
        with self._state_lock:
            return self._fatal_error

    @property
    def session_expired(self) -> bool:
        with self._state_lock:
            return self._session_expired

    def start(self) -> None:
        if self.running:
            return
        self._started.clear()
        self._stopped.clear()
        with self._state_lock:
            self._fatal_error = ""
            self._session_expired = False
        self._thread = threading.Thread(
            target=self._thread_main,
            name="ilink-long-poller",
            daemon=True,
        )
        self._thread.start()
        if not self._started.wait(timeout=5.0):
            raise RuntimeError("iLink poller did not start")

    def stop(self, timeout: float = 2.0) -> bool:
        thread = self._thread
        if not thread:
            return True
        loop = self._loop
        task = self._main_task
        if loop and task and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass
        thread.join(timeout=max(0.0, float(timeout)))
        return not thread.is_alive()

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._main())
        except asyncio.CancelledError:
            pass
        except Exception as exc:  # pragma: no cover - defensive thread boundary
            self._set_fatal(f"{type(exc).__name__}: {exc}")
            LOGGER.exception("iLink poller stopped unexpectedly")
        finally:
            self._loop = None
            self._main_task = None
            self._stopped.set()

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._main_task = asyncio.current_task()
        self._started.set()
        timeout_ms = self.initial_timeout_ms
        backoff = self.min_backoff_seconds
        async with httpx.AsyncClient(transport=self.transport) as client:
            while True:
                try:
                    payload = await self._poll_once(client, timeout_ms)
                    backoff = self.min_backoff_seconds
                    if self._is_session_expired(payload):
                        errmsg = str(payload.get("errmsg") or "session expired")
                        with self._state_lock:
                            self._session_expired = True
                        self._set_fatal(f"iLink session expired: {errmsg}")
                        LOGGER.error("iLink session expired; run QR login again")
                        return

                    ret = int(payload.get("ret") or 0)
                    errcode = int(payload.get("errcode") or 0)
                    if ret != 0 or errcode != 0:
                        raise RuntimeError(
                            f"getUpdates ret={ret} errcode={errcode}"
                        )

                    self.receiver.accept(payload)
                    suggested = payload.get("longpolling_timeout_ms")
                    if suggested is not None:
                        timeout_ms = min(90_000, max(1_000, int(suggested)))
                except asyncio.CancelledError:
                    raise
                except httpx.ReadTimeout:
                    # A quiet long-poll is normal and should immediately restart.
                    backoff = self.min_backoff_seconds
                except (
                    httpx.NetworkError,
                    httpx.TimeoutException,
                    httpx.HTTPStatusError,
                    RuntimeError,
                    ValueError,
                ) as exc:
                    with self._state_lock:
                        self._network_error_count += 1
                    LOGGER.warning(
                        "iLink poll failed error=%s retry_in=%.1fs",
                        type(exc).__name__,
                        backoff,
                    )
                    await asyncio.sleep(backoff)
                    backoff = min(self.max_backoff_seconds, backoff * 2)

    async def _poll_once(
        self,
        client: httpx.AsyncClient,
        timeout_ms: int,
    ) -> dict[str, Any]:
        with self._state_lock:
            self._poll_count += 1
        timeout_seconds = (timeout_ms / 1000.0) + 5.0
        response = await client.post(
            urljoin(self.base_url + "/", "ilink/bot/getupdates"),
            headers=build_post_headers(self.token),
            json={
                "get_updates_buf": self.store.get_cursor(self.account_id),
                "base_info": build_base_info(),
            },
            timeout=httpx.Timeout(
                timeout_seconds,
                connect=10.0,
                write=10.0,
                pool=10.0,
            ),
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("getUpdates returned non-object JSON")
        return payload

    @staticmethod
    def _is_session_expired(payload: dict[str, Any]) -> bool:
        return int(payload.get("ret") or 0) == STALE_TOKEN_ERRCODE or int(
            payload.get("errcode") or 0
        ) == STALE_TOKEN_ERRCODE

    def _set_fatal(self, message: str) -> None:
        with self._state_lock:
            self._fatal_error = message[:500]

    def diagnostics(self) -> dict[str, Any]:
        with self._state_lock:
            return {
                "running": self.running,
                "session_expired": self._session_expired,
                "fatal_error": self._fatal_error,
                "poll_count": self._poll_count,
                "network_error_count": self._network_error_count,
            }
