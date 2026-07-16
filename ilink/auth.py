"""QR login and atomic credential storage for direct iLink access."""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urljoin

import httpx

from .client import ILinkProtocolError, _decode_json
from .protocol import (
    DEFAULT_BASE_URL,
    DEFAULT_BOT_TYPE,
    PROTOCOL_REVISION,
    PROTOCOL_VERSION,
    build_common_headers,
    build_post_headers,
)


LOGGER = logging.getLogger("moon_wechat_bot")


def _safe_print(message: str) -> None:
    try:
        print(message, flush=True)
    except UnicodeEncodeError:
        buffer = getattr(sys.stdout, "buffer", None)
        if buffer is not None:
            buffer.write((message + "\n").encode("utf-8"))
            buffer.flush()
        else:
            print(message.encode("ascii", "backslashreplace").decode("ascii"), flush=True)


@dataclass(frozen=True)
class ILinkCredentials:
    bot_token: str
    ilink_bot_id: str
    base_url: str
    ilink_user_id: str = ""
    saved_at: str = ""
    protocol_version: str = PROTOCOL_VERSION
    protocol_revision: str = PROTOCOL_REVISION

    @classmethod
    def from_mapping(cls, value: Any) -> "ILinkCredentials":
        if not isinstance(value, dict):
            raise ValueError("iLink credentials must be a JSON object")
        token = str(value.get("bot_token") or "").strip()
        bot_id = str(value.get("ilink_bot_id") or "").strip()
        if not token or not bot_id:
            raise ValueError("iLink credentials are missing bot_token or ilink_bot_id")
        return cls(
            bot_token=token,
            ilink_bot_id=bot_id,
            base_url=str(value.get("base_url") or DEFAULT_BASE_URL).rstrip("/"),
            ilink_user_id=str(value.get("ilink_user_id") or "").strip(),
            saved_at=str(value.get("saved_at") or ""),
            protocol_version=str(value.get("protocol_version") or PROTOCOL_VERSION),
            protocol_revision=str(value.get("protocol_revision") or PROTOCOL_REVISION),
        )


class ILinkCredentialsStore:
    def __init__(self, path: Path, project_dir: Optional[Path] = None):
        self.path = path.resolve()
        self.project_dir = project_dir.resolve() if project_dir else None

    def load(self) -> Optional[ILinkCredentials]:
        if not self.path.exists():
            return None
        return ILinkCredentials.from_mapping(
            json.loads(self.path.read_text(encoding="utf-8"))
        )

    def assert_not_tracked(self) -> None:
        if self.project_dir is None or not (self.project_dir / ".git").exists():
            return
        try:
            relative = self.path.relative_to(self.project_dir)
        except ValueError as exc:
            raise ValueError("iLink credentials_file 必须位于项目目录内") from exc

        tracked = subprocess.run(
            ["git", "-C", str(self.project_dir), "ls-files", "--error-unmatch", str(relative)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if tracked.returncode == 0:
            raise RuntimeError(f"拒绝使用已被 Git 跟踪的凭据路径: {relative}")

        ignored = subprocess.run(
            ["git", "-C", str(self.project_dir), "check-ignore", "--quiet", str(relative)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        if ignored.returncode != 0:
            raise RuntimeError(f"凭据路径未被 .gitignore 覆盖: {relative}")

    def save(self, credentials: ILinkCredentials) -> None:
        self.assert_not_tracked()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = asdict(credentials)
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{self.path.name}.",
            suffix=".tmp",
            dir=str(self.path.parent),
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(temp_name, 0o600)
            except OSError:
                LOGGER.warning("Could not apply best-effort credential file mode")
            os.replace(temp_name, self.path)
        finally:
            try:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
            except OSError:
                pass


class ILinkQRLogin:
    def __init__(
        self,
        credentials_store: ILinkCredentialsStore,
        *,
        client: Optional[httpx.Client] = None,
        input_func: Callable[[str], str] = input,
    ):
        self.credentials_store = credentials_store
        self.client = client or httpx.Client()
        self._owns_client = client is None
        self.input_func = input_func

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    @staticmethod
    def _url(base_url: str, endpoint: str) -> str:
        return urljoin(base_url.rstrip("/") + "/", endpoint.lstrip("/"))

    def _fetch_qr(self, local_tokens: list[str]) -> dict[str, Any]:
        response = self.client.post(
            self._url(
                DEFAULT_BASE_URL,
                f"ilink/bot/get_bot_qrcode?bot_type={DEFAULT_BOT_TYPE}",
            ),
            headers=build_post_headers(),
            json={"local_token_list": local_tokens[:10]},
            timeout=35.0,
        )
        payload = _decode_json(response, "get_bot_qrcode")
        if not payload.get("qrcode") or not payload.get("qrcode_img_content"):
            raise ILinkProtocolError("get_bot_qrcode returned incomplete data")
        return payload

    def _poll_status(
        self,
        base_url: str,
        qrcode_key: str,
        verify_code: str = "",
    ) -> dict[str, Any]:
        params = {"qrcode": qrcode_key}
        if verify_code:
            params["verify_code"] = verify_code
        response = self.client.get(
            self._url(base_url, "ilink/bot/get_qrcode_status"),
            headers=build_common_headers(),
            params=params,
            timeout=40.0,
        )
        return _decode_json(response, "get_qrcode_status")

    def _display_qr(self, content: str) -> Path:
        output_path = self.credentials_store.path.parent / "login_qr.png"
        output_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            import qrcode

            qr = qrcode.QRCode(border=1)
            qr.add_data(content)
            qr.make(fit=True)
            qr.make_image(fill_color="black", back_color="white").save(output_path)
            try:
                qr.print_ascii(out=sys.stdout, invert=True)
            except Exception:
                pass
        except Exception as exc:
            LOGGER.warning("Could not render QR image error=%s", type(exc).__name__)
        _safe_print(f"二维码内容/备用链接: {content}")
        _safe_print(f"二维码图片: {output_path}")
        return output_path

    def login(self, timeout_seconds: float = 480.0) -> ILinkCredentials:
        self.credentials_store.assert_not_tracked()
        existing = self.credentials_store.load()
        local_tokens = [existing.bot_token] if existing else []
        qr_payload = self._fetch_qr(local_tokens)
        qrcode_key = str(qr_payload["qrcode"])
        qr_content = str(qr_payload["qrcode_img_content"])
        self._display_qr(qr_content)
        _safe_print("请使用手机微信扫码；如手机显示配对数字，请在这里输入。")

        deadline = time.monotonic() + max(30.0, float(timeout_seconds))
        poll_base_url = DEFAULT_BASE_URL
        verify_code = ""
        refreshes = 0
        scanned_printed = False

        while time.monotonic() < deadline:
            try:
                payload = self._poll_status(poll_base_url, qrcode_key, verify_code)
            except (httpx.TimeoutException, httpx.NetworkError, ILinkProtocolError) as exc:
                LOGGER.warning("QR status poll will retry error=%s", type(exc).__name__)
                time.sleep(1.0)
                continue

            status = str(payload.get("status") or "wait")
            if status == "wait":
                continue
            if status == "scaned":
                verify_code = ""
                if not scanned_printed:
                    _safe_print("已扫码，正在等待微信确认...")
                    scanned_printed = True
                continue
            if status == "need_verifycode":
                verify_code = self.input_func("请输入手机微信显示的配对数字: ").strip()
                continue
            if status == "scaned_but_redirect":
                host = str(payload.get("redirect_host") or "").strip()
                if host:
                    poll_base_url = host if host.startswith("https://") else f"https://{host}"
                continue
            if status == "binded_redirect":
                if existing is None:
                    raise RuntimeError("服务端显示已绑定，但本地没有可用凭据，请清理绑定后重试")
                _safe_print("该机器人已经绑定本机，继续使用现有凭据。")
                return existing
            if status in {"expired", "verify_code_blocked"}:
                refreshes += 1
                if refreshes >= 3:
                    raise TimeoutError("二维码多次失效，登录已停止")
                verify_code = ""
                qr_payload = self._fetch_qr(local_tokens)
                qrcode_key = str(qr_payload["qrcode"])
                qr_content = str(qr_payload["qrcode_img_content"])
                poll_base_url = DEFAULT_BASE_URL
                scanned_printed = False
                self._display_qr(qr_content)
                continue
            if status == "confirmed":
                token = str(payload.get("bot_token") or "").strip()
                bot_id = str(payload.get("ilink_bot_id") or "").strip()
                if not token or not bot_id:
                    raise ILinkProtocolError("confirmed login omitted bot_token or ilink_bot_id")
                credentials = ILinkCredentials(
                    bot_token=token,
                    ilink_bot_id=bot_id,
                    base_url=str(payload.get("baseurl") or DEFAULT_BASE_URL).rstrip("/"),
                    ilink_user_id=str(payload.get("ilink_user_id") or "").strip(),
                    saved_at=datetime.now(timezone.utc).isoformat(),
                )
                self.credentials_store.save(credentials)
                _safe_print(f"iLink 登录成功，机器人 ID: {bot_id}")
                return credentials
            LOGGER.warning("Unknown QR status=%s", status)

        raise TimeoutError("等待扫码登录超时，请重新运行登录命令")


def run_qr_login(
    *,
    project_dir: Path,
    credentials_file: str,
    timeout_seconds: float = 480.0,
) -> ILinkCredentials:
    path = Path(credentials_file)
    if not path.is_absolute():
        path = project_dir / path
    store = ILinkCredentialsStore(path, project_dir)
    login = ILinkQRLogin(store)
    try:
        return login.login(timeout_seconds=timeout_seconds)
    finally:
        login.close()
