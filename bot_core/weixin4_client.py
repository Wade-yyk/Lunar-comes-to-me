"""Minimal Weixin 4.x UI Automation adapter used by wechat_bot.py.

It intentionally exposes the small wxauto-compatible surface that the bot uses:
AddListenChat, GetListenMessage, and SendMsg.
"""

from __future__ import annotations

import ctypes
import logging
import os
import re
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import pyperclip
import psutil
import uiautomation as uia
from wxauto.utils import SetClipboardFiles


LOGGER = logging.getLogger("moon_wechat_bot.weixin4")
MAIN_WINDOW_UIA_CLASS = "mmui::MainWindow"
SESSION_CLASS = "mmui::ChatSessionCell"
MESSAGE_LIST_ID = "chat_message_list"
TEXT_MESSAGE_CLASS = "mmui::ChatTextItemView"
INPUT_ID = "chat_input_field"
INPUT_CLASS = "mmui::ChatInputField"
CURRENT_CHAT_NAME_ID_SUFFIX = "current_chat_name_label"
MAX_SENDS_PER_MINUTE = max(1, int(os.environ.get("WEIXIN4_MAX_SENDS_PER_MINUTE", "6")))


def normalize_message_text(content: str) -> str:
    content = str(content or "").replace("\r\n", "\n").replace("\r", "\n")
    content = content.replace("\u200b", "").replace("\ufeff", "")
    return re.sub(r"\s+", " ", content).strip()


def should_scan_chat(is_open: bool, preview: str, previous_preview: str) -> bool:
    """Scan an open chat continuously; open a background chat only on change."""
    return is_open or bool(preview and preview != previous_preview)


def appended_entries(
    previous: list[tuple[str, str]],
    current: list[tuple[str, str]],
) -> list[tuple[str, str]]:
    """Return entries appended after the overlapping visible message sequence."""
    if not previous:
        return list(current)
    if previous == current:
        return []
    for overlap in range(min(len(previous), len(current)), 0, -1):
        if previous[-overlap:] == current[:overlap]:
            return list(current[overlap:])
    return []


@dataclass
class Weixin4Message:
    content: str
    message_id: str
    sender: str
    type: str = "friend"

    @property
    def id(self) -> str:
        return self.message_id


@dataclass
class ChatState:
    name: str
    preview: str = ""
    seen_order: deque[str] = field(default_factory=lambda: deque(maxlen=1000))
    seen_ids: set[str] = field(default_factory=set)
    outgoing: deque[tuple[str, float]] = field(default_factory=deque)
    sent_timestamps: deque[float] = field(default_factory=deque)
    message_sequence: list[tuple[str, str]] = field(default_factory=list)
    deferred_incoming: deque[str] = field(default_factory=deque)

    def remember(self, message_id: str) -> bool:
        if message_id in self.seen_ids:
            return False
        if len(self.seen_order) == self.seen_order.maxlen:
            self.seen_ids.discard(self.seen_order[0])
        self.seen_order.append(message_id)
        self.seen_ids.add(message_id)
        return True

    def record_outgoing(self, content: str) -> None:
        self.outgoing.append((normalize_message_text(content), time.monotonic() + 120.0))

    def consume_outgoing(self, content: str) -> bool:
        content = normalize_message_text(content)
        now = time.monotonic()
        while self.outgoing and self.outgoing[0][1] < now:
            self.outgoing.popleft()
        for index, (expected, _) in enumerate(self.outgoing):
            if expected == content:
                del self.outgoing[index]
                return True
        return False

    def check_send_rate(self) -> None:
        now = time.monotonic()
        while self.sent_timestamps and self.sent_timestamps[0] <= now - 60.0:
            self.sent_timestamps.popleft()
        if len(self.sent_timestamps) >= MAX_SENDS_PER_MINUTE:
            raise RuntimeError(
                f"微信自动回复安全限制：同一聊天每分钟最多 {MAX_SENDS_PER_MINUTE} 条。"
            )

    def available_send_slots(self) -> int:
        now = time.monotonic()
        while self.sent_timestamps and self.sent_timestamps[0] <= now - 60.0:
            self.sent_timestamps.popleft()
        return max(0, MAX_SENDS_PER_MINUTE - len(self.sent_timestamps))

    def record_send(self) -> None:
        self.sent_timestamps.append(time.monotonic())


def has_weixin4_window() -> bool:
    try:
        process_running = any(
            (process.info.get("name") or "").lower() == "weixin.exe"
            for process in psutil.process_iter(["name"])
        )
    except Exception:
        process_running = False
    if not process_running:
        return False

    control = uia.WindowControl(searchDepth=1, ClassName=MAIN_WINDOW_UIA_CLASS)
    try:
        handle = int(getattr(control, "NativeWindowHandle", 0) or 0)
        if control.Exists(1.0, 0.2) and handle and ctypes.windll.user32.IsWindow(handle):
            return True
    except Exception:
        pass
    return process_running


class Weixin4Client:
    def __init__(self) -> None:
        self.window = self._find_window()
        self.listen: dict[str, ChatState] = {}
        LOGGER.info(
            "Using Weixin 4.x UIA backend window=%s class=%s",
            self.window.Name,
            self.window.ClassName,
        )

    @staticmethod
    def _valid_main_window(control: Any, timeout: float = 0.0) -> bool:
        try:
            if not control.Exists(timeout, 0.1):
                return False
            handle = int(getattr(control, "NativeWindowHandle", 0) or 0)
            return bool(handle and ctypes.windll.user32.IsWindow(handle))
        except Exception:
            return False

    @staticmethod
    def _find_window() -> Any:
        control = uia.WindowControl(searchDepth=1, ClassName=MAIN_WINDOW_UIA_CLASS)
        if Weixin4Client._valid_main_window(control, 2.0):
            return control
        try:
            uia.SendKeys("{Ctrl}{Alt}w", waitTime=0.1)
        except Exception as exc:
            # Weixin can destroy and recreate its main HWND while being restored.
            LOGGER.warning(
                "Could not restore Weixin window; retrying discovery error=%s",
                type(exc).__name__,
            )
        time.sleep(1.0)
        control = uia.WindowControl(searchDepth=1, ClassName=MAIN_WINDOW_UIA_CLASS)
        if Weixin4Client._valid_main_window(control, 2.0):
            return control
        raise RuntimeError("未找到有效的微信 4.x 主窗口，请先启动并登录微信。")

    def diagnostics(self) -> dict[str, Any]:
        return {
            "backend": "weixin4-uia",
            "window_name": self.window.Name,
            "window_class": self.window.ClassName,
            "search_box": self._search_box() is not None,
            "chat_input": self._chat_input() is not None,
            "message_list": self._message_list() is not None,
        }

    def _activate(self) -> None:
        for attempt in range(2):
            if not self._valid_main_window(self.window):
                self.window = self._find_window()
            try:
                self.window.SetActive(waitTime=0.1)
                time.sleep(0.15)
                return
            except Exception as exc:
                if attempt == 0:
                    LOGGER.warning(
                        "Weixin window handle changed; reacquiring error=%s",
                        type(exc).__name__,
                    )
                    self.window = self._find_window()
                    continue
                raise RuntimeError(
                    "Weixin main window became unavailable while activating it."
                ) from exc

    @staticmethod
    def _exists(control: Any, timeout: float = 0.0) -> bool:
        try:
            return bool(control.Exists(timeout, 0.1))
        except Exception:
            return False

    @staticmethod
    def _click(control: Any) -> None:
        rect = control.BoundingRectangle
        if rect.width() <= 0 or rect.height() <= 0:
            raise RuntimeError("目标微信控件当前不可见。")
        uia.Click(
            (rect.left + rect.right) // 2,
            (rect.top + rect.bottom) // 2,
            waitTime=0.1,
        )

    def _session_control(self, chat_name: str) -> Optional[Any]:
        control = self.window.Control(
            searchDepth=40,
            ClassName=SESSION_CLASS,
            AutomationId=f"session_item_{chat_name}",
        )
        return control if self._exists(control) else None

    def _search_box(self) -> Optional[Any]:
        for name in ("Search", "搜索"):
            control = self.window.EditControl(searchDepth=40, Name=name)
            if self._exists(control):
                return control
        return None

    def _chat_input(self) -> Optional[Any]:
        control = self.window.EditControl(
            searchDepth=40,
            AutomationId=INPUT_ID,
            ClassName=INPUT_CLASS,
        )
        if self._exists(control):
            return control
        control = self.window.EditControl(searchDepth=40, ClassName=INPUT_CLASS)
        return control if self._exists(control) else None

    def _message_list(self) -> Optional[Any]:
        control = self.window.ListControl(searchDepth=40, AutomationId=MESSAGE_LIST_ID)
        return control if self._exists(control) else None

    def _wait_for_chat(self, chat_name: str, timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._is_chat_open(chat_name):
                return True
            time.sleep(0.15)
        return False

    def _is_chat_open(self, chat_name: str) -> bool:
        chat_input = self._chat_input()
        if chat_input is not None:
            return str(chat_input.Name or "").strip() == chat_name
        return False

    def _current_chat_name(self) -> str:
        for chat_name in self.listen:
            if self._is_chat_open(chat_name):
                return chat_name

        chat_input = self._chat_input()
        if chat_input is not None:
            name = str(chat_input.Name or "").strip()
            if name:
                return name

        try:
            labels = self.window.GetChildren()
        except Exception:
            labels = []
        queue = list(labels)
        while queue:
            control = queue.pop(0)
            automation_id = str(getattr(control, "AutomationId", "") or "")
            if automation_id.endswith(CURRENT_CHAT_NAME_ID_SUFFIX):
                return str(control.Name or "").strip()
            try:
                queue.extend(control.GetChildren())
            except Exception:
                continue
        return ""

    def _clear_search(self) -> None:
        search = self._search_box()
        if search is None:
            return
        try:
            search.Click()
            search.SendKeys("{Ctrl}a", waitTime=0)
            search.SendKeys("{Backspace}", waitTime=0)
        except Exception:
            LOGGER.debug("Could not clear Weixin search box", exc_info=False)

    def _open_chat(self, chat_name: str) -> None:
        if self._is_chat_open(chat_name):
            return

        self._activate()

        session = self._session_control(chat_name)
        if session is not None:
            self._click(session)
            if self._wait_for_chat(chat_name):
                return

        search = self._search_box()
        if search is None:
            raise RuntimeError("未找到微信搜索框。")
        search.Click()
        search.SendKeys("{Ctrl}a", waitTime=0)
        pyperclip.copy(chat_name)
        search.SendKeys("{Ctrl}v", waitTime=0.1)
        deadline = time.monotonic() + 5.0
        result = None
        while time.monotonic() < deadline:
            result = self._session_control(chat_name)
            if result is not None:
                break
            time.sleep(0.15)
        if result is None:
            self._clear_search()
            raise RuntimeError(f"未找到微信联系人: {chat_name}")

        self._click(result)
        if not self._wait_for_chat(chat_name):
            raise RuntimeError(f"未找到或无法打开微信联系人: {chat_name}")
        self._clear_search()

    def _session_preview(self, chat_name: str) -> str:
        session = self._session_control(chat_name)
        return str(session.Name or "") if session is not None else ""

    @staticmethod
    def _message_id(control: Any, index: int) -> str:
        try:
            runtime_id = control.GetRuntimeId()
            if runtime_id:
                return "runtime:" + ".".join(str(value) for value in runtime_id)
        except Exception:
            pass
        rect = control.BoundingRectangle
        return (
            f"fallback:{index}:{control.ClassName}:{control.Name}:"
            f"{rect.top}:{rect.bottom}"
        )

    def _message_controls(self) -> list[Any]:
        message_list = self._message_list()
        if message_list is None:
            return []
        try:
            return list(message_list.GetChildren())
        except Exception as exc:
            raise RuntimeError("读取微信消息列表失败。") from exc

    def _message_sequence(self) -> list[tuple[str, str]]:
        return [
            (
                str(control.ClassName or ""),
                normalize_message_text(str(control.Name or "")),
            )
            for control in self._message_controls()
        ]

    def _snapshot(self, state: ChatState) -> None:
        for index, control in enumerate(self._message_controls()):
            state.remember(self._message_id(control, index))
        state.message_sequence = self._message_sequence()

    def _remember_post_send_messages(
        self,
        state: ChatState,
        content: str,
        previous_sequence: list[tuple[str, str]],
        timeout: float = 2.0,
    ) -> bool:
        expected = normalize_message_text(content)
        deadline = time.monotonic() + timeout
        baseline = list(previous_sequence)
        observed = 0
        while time.monotonic() < deadline:
            current = self._message_sequence()
            new_entries = appended_entries(baseline, current)
            if current != baseline:
                baseline = current
                state.message_sequence = current

            matched = False
            for class_name, actual in new_entries:
                observed += 1
                if class_name != TEXT_MESSAGE_CLASS or not actual:
                    continue
                if actual == expected and not matched:
                    matched = True
                    state.consume_outgoing(content)
                    continue
                if not state.consume_outgoing(actual):
                    state.deferred_incoming.append(actual)

            if matched:
                LOGGER.info(
                    "Marked post-send messages as seen chat=%s count=%d matched=True",
                    state.name,
                    observed,
                )
                return True
            time.sleep(0.1)
        return False

    def _remember_post_send_file(
        self,
        state: ChatState,
        previous_sequence: list[tuple[str, str]],
        timeout: float = 2.0,
    ) -> bool:
        deadline = time.monotonic() + timeout
        baseline = list(previous_sequence)
        while time.monotonic() < deadline:
            current = self._message_sequence()
            new_entries = appended_entries(baseline, current)
            if current != baseline:
                baseline = current
                state.message_sequence = current
            if new_entries:
                for class_name, actual in new_entries:
                    if class_name == TEXT_MESSAGE_CLASS and actual:
                        if not state.consume_outgoing(actual):
                            state.deferred_incoming.append(actual)
                LOGGER.info(
                    "Marked post-send file bubble as seen chat=%s count=%d",
                    state.name,
                    len(new_entries),
                )
                return True
            time.sleep(0.1)
        return False

    def AddListenChat(
        self,
        who: str,
        savepic: bool = False,
        savefile: bool = False,
        savevoice: bool = False,
    ) -> None:
        del savepic, savefile, savevoice
        self._open_chat(who)
        state = ChatState(name=who)
        self._snapshot(state)
        state.preview = self._session_preview(who)
        self.listen[who] = state
        LOGGER.info("Initialized Weixin 4.x listener chat=%s", who)

    def _collect_new(self, state: ChatState) -> list[Weixin4Message]:
        messages: list[Weixin4Message] = []
        while state.deferred_incoming:
            content = state.deferred_incoming.popleft()
            messages.append(
                Weixin4Message(
                    content=content,
                    message_id=f"deferred:{time.monotonic_ns()}",
                    sender=state.name,
                )
            )

        current = self._message_sequence()
        new_entries = appended_entries(state.message_sequence, current)
        state.message_sequence = current
        for class_name, content in new_entries:
            if class_name != TEXT_MESSAGE_CLASS:
                continue
            if not content:
                continue
            if state.consume_outgoing(content):
                LOGGER.info(
                    "Ignored outgoing message chat=%s chars=%d",
                    state.name,
                    len(content),
                )
                continue
            messages.append(
                Weixin4Message(
                    content=content,
                    message_id=f"sequence:{time.monotonic_ns()}",
                    sender=state.name,
                )
            )
        return messages

    def GetListenMessage(self, who: Optional[str] = None) -> Any:
        names = [who] if who else list(self.listen)
        result = {}
        single_listener = len(self.listen) == 1
        for chat_name in names:
            state = self.listen.get(chat_name)
            if state is None:
                continue
            preview = self._session_preview(chat_name)
            is_open = self._is_chat_open(chat_name)
            current_chat = self._current_chat_name() if single_listener else ""
            visible_single_chat = (
                single_listener
                and self._message_list() is not None
                and (not current_chat or current_chat == chat_name)
            )
            if not visible_single_chat and not should_scan_chat(
                is_open,
                preview,
                state.preview,
            ):
                continue
            try:
                if not visible_single_chat and not is_open:
                    self._open_chat(chat_name)
                messages = self._collect_new(state)
                state.preview = self._session_preview(chat_name)
                if messages:
                    result[chat_name] = messages
            except Exception as exc:
                LOGGER.error(
                    "Failed to poll Weixin 4.x chat=%s error=%s",
                    chat_name,
                    type(exc).__name__,
                )
        if who:
            return result.get(who, [])
        return result

    def AvailableSendSlots(self, who: Optional[str] = None) -> int:
        if not who:
            return MAX_SENDS_PER_MINUTE
        state = self.listen.get(who)
        return state.available_send_slots() if state is not None else MAX_SENDS_PER_MINUTE

    def SendMsg(self, msg: str, who: Optional[str] = None, **_: Any) -> None:
        if not who:
            raise ValueError("微信 4.x 发送消息必须指定联系人。")
        message = str(msg or "").strip()
        if not message:
            return

        stage = "open_chat"
        try:
            self._open_chat(who)
            state = self.listen.get(who)
            if state is not None:
                state.check_send_rate()

            stage = "snapshot"
            previous_sequence = self._message_sequence()
            chat_input = self._chat_input()
            if chat_input is None:
                raise RuntimeError("未找到微信聊天输入框。")

            stage = "click_input"
            chat_input.Click()
            if state is not None:
                state.record_outgoing(message)

            stage = "clipboard"
            pyperclip.copy(message)
            stage = "paste"
            chat_input.SendKeys("{Ctrl}v", waitTime=0.1)
            stage = "send_enter"
            chat_input.SendKeys("{Enter}", waitTime=0.1)

            if state is not None:
                state.record_send()
                stage = "mark_sent"
                if not self._remember_post_send_messages(
                    state,
                    message,
                    previous_sequence,
                ):
                    LOGGER.warning(
                        "Could not immediately identify post-send bubble chat=%s chars=%d; "
                        "text fallback remains active",
                        who,
                        len(message),
                    )
        except Exception as exc:
            LOGGER.exception(
                "Weixin send failed chat=%s stage=%s error=%s",
                who,
                stage,
                type(exc).__name__,
            )
            raise RuntimeError(
                f"微信发送失败（阶段: {stage}，错误: {type(exc).__name__}）"
            ) from exc

    def SendFiles(self, filepath: Any, who: Optional[str] = None, **_: Any) -> bool:
        if not who:
            raise ValueError("微信 4.x 发送图片或文件必须指定联系人。")
        raw_paths = filepath if isinstance(filepath, (list, tuple, set)) else [filepath]
        paths = []
        for value in raw_paths:
            path = Path(str(value or "")).expanduser().resolve()
            if not path.is_file():
                raise FileNotFoundError(f"找不到要发送的文件: {path}")
            paths.append(path)
        if not paths:
            return False

        for path in paths:
            stage = "open_chat"
            try:
                self._open_chat(who)
                state = self.listen.get(who)
                if state is not None:
                    state.check_send_rate()

                stage = "snapshot"
                previous_sequence = self._message_sequence()
                chat_input = self._chat_input()
                if chat_input is None:
                    raise RuntimeError("未找到微信聊天输入框。")

                stage = "click_input"
                chat_input.Click()
                stage = "clipboard_file"
                SetClipboardFiles([str(path)])
                time.sleep(0.2)
                stage = "paste_file"
                chat_input.SendKeys("{Ctrl}v", waitTime=0.2)
                time.sleep(0.35)
                stage = "send_enter"
                chat_input.SendKeys("{Enter}", waitTime=0.1)

                if state is not None:
                    state.record_send()
                    stage = "mark_file_sent"
                    if not self._remember_post_send_file(state, previous_sequence):
                        LOGGER.warning(
                            "Could not immediately identify post-send file bubble chat=%s file=%s",
                            who,
                            path.name,
                        )
            except Exception as exc:
                LOGGER.exception(
                    "Weixin file send failed chat=%s stage=%s file=%s error=%s",
                    who,
                    stage,
                    path.name,
                    type(exc).__name__,
                )
                raise RuntimeError(
                    f"微信图片发送失败（阶段: {stage}，错误: {type(exc).__name__}）"
                ) from exc
        return True
