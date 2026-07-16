"""Synchronous HTTP/JSON client for short iLink API requests."""

from __future__ import annotations

import logging
from typing import Any, Mapping, Optional
from urllib.parse import urljoin

import httpx

from .protocol import (
    STALE_TOKEN_ERRCODE,
    build_base_info,
    build_post_headers,
    generate_client_id,
)


LOGGER = logging.getLogger("moon_wechat_bot")


class ILinkError(RuntimeError):
    pass


class ILinkProtocolError(ILinkError):
    pass


class ILinkHttpStatusError(ILinkError):
    def __init__(self, status_code: int, message: str):
        self.status_code = status_code
        super().__init__(f"iLink HTTP {status_code}: {message[:300]}")


class ILinkApiError(ILinkError):
    def __init__(self, ret: int, errcode: int, errmsg: str):
        self.ret = ret
        self.errcode = errcode
        self.errmsg = errmsg
        super().__init__(f"iLink API failed ret={ret} errcode={errcode} errmsg={errmsg}")


class ILinkSessionExpired(ILinkApiError):
    pass


class ILinkSafeConnectError(ILinkError):
    """The connection failed before a request could be delivered."""


class ILinkDefiniteSendError(ILinkError):
    """The server definitely rejected a send request."""


class ILinkUncertainSendError(ILinkError):
    """A send may have reached the server but no definitive result arrived."""


def _join_url(base_url: str, endpoint: str) -> str:
    return urljoin(base_url.rstrip("/") + "/", endpoint.lstrip("/"))


def _decode_json(response: httpx.Response, label: str) -> dict[str, Any]:
    if response.status_code < 200 or response.status_code >= 300:
        raise ILinkHttpStatusError(response.status_code, response.text)
    try:
        value = response.json()
    except ValueError as exc:
        raise ILinkProtocolError(f"{label} returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise ILinkProtocolError(f"{label} returned a non-object JSON response")
    return value


def raise_for_api_error(payload: Mapping[str, Any], label: str) -> None:
    ret = int(payload.get("ret") or 0)
    errcode = int(payload.get("errcode") or 0)
    if ret == 0 and errcode == 0:
        return
    errmsg = str(payload.get("errmsg") or label)
    if ret == STALE_TOKEN_ERRCODE or errcode == STALE_TOKEN_ERRCODE:
        raise ILinkSessionExpired(ret, errcode, errmsg)
    raise ILinkApiError(ret, errcode, errmsg)


class ILinkClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout_seconds: float = 15.0,
        client: Optional[httpx.Client] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token.strip()
        self.timeout_seconds = float(timeout_seconds)
        self._client = client or httpx.Client()
        self._owns_client = client is None

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _post(
        self,
        endpoint: str,
        body: Mapping[str, Any],
        *,
        label: str,
        timeout: Optional[float] = None,
    ) -> dict[str, Any]:
        response = self._client.post(
            _join_url(self.base_url, endpoint),
            headers=build_post_headers(self.token),
            json=dict(body),
            timeout=timeout or self.timeout_seconds,
        )
        return _decode_json(response, label)

    def notify_start(self) -> dict[str, Any]:
        payload = self._post(
            "ilink/bot/msg/notifystart",
            {"base_info": build_base_info()},
            label="notifyStart",
            timeout=10.0,
        )
        raise_for_api_error(payload, "notifyStart")
        return payload

    def notify_stop(self) -> dict[str, Any]:
        payload = self._post(
            "ilink/bot/msg/notifystop",
            {"base_info": build_base_info()},
            label="notifyStop",
            timeout=10.0,
        )
        raise_for_api_error(payload, "notifyStop")
        return payload

    def get_config(
        self,
        user_id: str,
        context_token: Optional[str] = None,
    ) -> dict[str, Any]:
        payload = self._post(
            "ilink/bot/getconfig",
            {
                "ilink_user_id": user_id,
                "context_token": context_token,
                "base_info": build_base_info(),
            },
            label="getConfig",
            timeout=10.0,
        )
        raise_for_api_error(payload, "getConfig")
        return payload

    def send_typing(self, user_id: str, ticket: str, status: int) -> None:
        payload = self._post(
            "ilink/bot/sendtyping",
            {
                "ilink_user_id": user_id,
                "typing_ticket": ticket,
                "status": int(status),
                "base_info": build_base_info(),
            },
            label="sendTyping",
            timeout=10.0,
        )
        raise_for_api_error(payload, "sendTyping")

    def get_upload_url(self, body: Mapping[str, Any]) -> dict[str, Any]:
        payload = self._post(
            "ilink/bot/getuploadurl",
            {**dict(body), "base_info": build_base_info()},
            label="getUploadUrl",
        )
        raise_for_api_error(payload, "getUploadUrl")
        return payload

    def send_item(
        self,
        *,
        to_user_id: str,
        item: Mapping[str, Any],
        context_token: Optional[str],
        client_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> str:
        outbound_id = client_id or generate_client_id()
        body = {
            "msg": {
                "from_user_id": "",
                "to_user_id": to_user_id,
                "client_id": outbound_id,
                "message_type": 2,
                "message_state": 2,
                "item_list": [dict(item)],
                "context_token": context_token,
                "run_id": run_id,
            },
            "base_info": build_base_info(),
        }
        try:
            response = self._client.post(
                _join_url(self.base_url, "ilink/bot/sendmessage"),
                headers=build_post_headers(self.token),
                json=body,
                timeout=self.timeout_seconds,
            )
            payload = _decode_json(response, "sendMessage")
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ILinkSafeConnectError(str(exc)) from exc
        except ILinkHttpStatusError as exc:
            if 400 <= exc.status_code < 500:
                raise ILinkDefiniteSendError(str(exc)) from exc
            raise ILinkUncertainSendError(str(exc)) from exc
        except (
            httpx.ReadTimeout,
            httpx.ReadError,
            httpx.WriteError,
            httpx.RemoteProtocolError,
            ILinkProtocolError,
        ) as exc:
            raise ILinkUncertainSendError(str(exc)) from exc
        except httpx.TimeoutException as exc:
            raise ILinkUncertainSendError(str(exc)) from exc

        ret = int(payload.get("ret") or 0)
        errcode = int(payload.get("errcode") or 0)
        errmsg = str(payload.get("errmsg") or "sendMessage")
        if ret == STALE_TOKEN_ERRCODE or errcode == STALE_TOKEN_ERRCODE:
            raise ILinkSessionExpired(ret, errcode, errmsg)
        if ret != 0 or errcode != 0:
            raise ILinkDefiniteSendError(
                f"sendMessage ret={ret} errcode={errcode} errmsg={errmsg}"
            )
        return outbound_id

    def send_text(
        self,
        *,
        to_user_id: str,
        text: str,
        context_token: Optional[str],
        client_id: Optional[str] = None,
        run_id: Optional[str] = None,
    ) -> str:
        return self.send_item(
            to_user_id=to_user_id,
            item={"type": 1, "text_item": {"text": text}},
            context_token=context_token,
            client_id=client_id,
            run_id=run_id,
        )
