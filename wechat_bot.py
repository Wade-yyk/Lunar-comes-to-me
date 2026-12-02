"""Bridge the local Theresa model to selected chats through a selected transport.

The main thread owns transport sends. A single worker thread owns model generation
so incoming messages remain queued instead of starting concurrent GPU jobs.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import signal
import sys
import threading
import time
from dataclasses import dataclass
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Iterable, Optional

from bot_core.conversation_agent import (
    EXPRESSION_ALIASES,
    ConversationAgent,
    ConversationSettings,
    ProactiveClaim,
)
from bot_core.memory_store import (
    MemorySettings,
    MemoryStore,
    build_judge_prompt,
    heuristic_judgement,
    parse_memory_judgement,
    should_consider_turn,
)
from transport.base import (
    InboundMessage,
    MessageTransport,
    OutboundPart,
    ReplyEnvelope,
    SendResult,
)
from transport.config import TransportSettings
from transport.uia_adapter import RecentMessageIds, normalize_uia_messages


LOGGER = logging.getLogger("moon_wechat_bot")
def configure_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8")
            except (OSError, ValueError):
                pass


@dataclass(frozen=True)
class BotConfig:
    allowed_chats: tuple[str, ...]
    poll_interval_seconds: float = 0.8
    max_message_chars: int = 1000
    max_reply_chars: int = 1500
    queue_size: int = 30
    dedup_cache_size: int = 500
    log_file: str = "logs/wechat_bot.log"
    queue_full_reply: str = "消息有点多，我正在逐条回复，请稍后再发一次。"
    unsupported_reply: str = "我目前只能读取文字消息，请把内容用文字发给我。"
    error_reply: str = "刚才回复时出了点问题，请稍后再试一次。"
    memory: MemorySettings = MemorySettings()
    conversation: ConversationSettings = ConversationSettings()
    transport: TransportSettings = TransportSettings()

    @classmethod
    def load(cls, path: Path) -> "BotConfig":
        if not path.exists():
            raise FileNotFoundError(f"找不到配置文件: {path}。首次运行请按 README 从 wechat_bot_config.example.json 创建本地配置。")

        data = json.loads(path.read_text(encoding="utf-8-sig"))
        env_chats = os.environ.get("WECHAT_ALLOWED_CHATS", "").strip()
        allowed = (
            [item.strip() for item in env_chats.split(",") if item.strip()]
            if env_chats
            else data.get("allowed_chats", [])
        )
        allowed = tuple(dict.fromkeys(str(item).strip() for item in allowed if str(item).strip()))
        if not allowed:
            raise ValueError(
                "allowed_chats 不能为空。请在 wechat_bot_config.json 中填写微信备注名，"
                "或设置 WECHAT_ALLOWED_CHATS。"
            )

        config = cls(
            allowed_chats=allowed,
            poll_interval_seconds=float(data.get("poll_interval_seconds", 0.8)),
            max_message_chars=int(data.get("max_message_chars", 1000)),
            max_reply_chars=int(data.get("max_reply_chars", 1500)),
            queue_size=int(data.get("queue_size", 30)),
            dedup_cache_size=int(data.get("dedup_cache_size", 500)),
            log_file=str(data.get("log_file", "logs/wechat_bot.log")),
            queue_full_reply=str(data.get("queue_full_reply", cls.queue_full_reply)),
            unsupported_reply=str(data.get("unsupported_reply", cls.unsupported_reply)),
            error_reply=str(data.get("error_reply", cls.error_reply)),
            memory=MemorySettings.from_mapping(data.get("memory")),
            conversation=ConversationSettings.from_mapping(data.get("conversation")),
            transport=TransportSettings.from_mapping(data.get("transport")),
        )
        if config.poll_interval_seconds < 0.2:
            raise ValueError("poll_interval_seconds 不能小于 0.2")
        if min(config.max_message_chars, config.max_reply_chars, config.queue_size) < 1:
            raise ValueError("消息长度和队列大小配置必须大于 0")
        return config


@dataclass(frozen=True)
class ModelTask:
    chat_name: str
    content: str
    command: Optional[str] = None
    proactive_claim: Optional[ProactiveClaim] = None
    event_id: Optional[str] = None
    message_id: Optional[str] = None
    peer_user_id: Optional[str] = None
    context_token: Optional[str] = None
    transport_name: str = "uia"


@dataclass(frozen=True)
class BotReply:
    chat_name: str
    content: str
    bubbles: tuple[str, ...] = ()
    delays: tuple[float, ...] = ()
    emotion: str = "neutral"
    intensity: float = 0.0
    expression_path: Optional[str] = None
    group_id: str = "single"
    proactive_claim: Optional[ProactiveClaim] = None
    event_id: Optional[str] = None
    message_id: Optional[str] = None
    peer_user_id: Optional[str] = None
    context_token: Optional[str] = None
    transport_name: str = "uia"


@dataclass(frozen=True)
class MemoryJob:
    chat_name: str
    user_text: str
    assistant_text: str


def extract_incoming_messages(
    raw_messages: Any,
    allowed_chats: Iterable[str],
    recent_ids: RecentMessageIds,
) -> list[InboundMessage]:
    """Compatibility wrapper around the UIA transport normalizer."""
    return normalize_uia_messages(raw_messages, allowed_chats, recent_ids)


def parse_command(content: str) -> Optional[str]:
    command = content.strip().lower()
    aliases = {
        "/clear": "clear",
        "/清空": "clear",
        "/status": "status",
        "/状态": "status",
        "/help": "help",
        "/帮助": "help",
        "/memory": "memory",
        "/记忆": "memory",
        "/memories": "memories",
        "/记忆列表": "memories",
        "/forgetall": "forgetall",
        "/忘记全部": "forgetall",
        "/proactive on": "proactive_on",
        "/主动开启": "proactive_on",
        "/主动聊天开启": "proactive_on",
        "/proactive off": "proactive_off",
        "/主动关闭": "proactive_off",
        "/主动聊天关闭": "proactive_off",
        "/proactive status": "proactive_status",
        "/主动状态": "proactive_status",
        "/proactive now": "proactive_now",
        "/主动一次": "proactive_now",
        "/expressions on": "expressions_on",
        "/表情开启": "expressions_on",
        "/expressions off": "expressions_off",
        "/表情关闭": "expressions_off",
        "/expressions status": "expressions_status",
        "/表情状态": "expressions_status",
    }
    exact = aliases.get(command)
    if exact:
        return exact
    for prefix in ("/表情测试", "/expression test"):
        if command.startswith(prefix):
            name = command[len(prefix):].strip()
            emotion = EXPRESSION_ALIASES.get(name, name)
            if emotion in set(EXPRESSION_ALIASES.values()):
                return f"expression_test:{emotion}"
    return None


def split_reply(text: str, max_chars: int) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if len(text) <= max_chars:
        return [text]

    chunks = []
    remaining = text
    separators = ("\n", "。", "！", "？", "；", "，", " ")
    while remaining:
        if len(remaining) <= max_chars:
            chunks.append(remaining.strip())
            break
        window = remaining[: max_chars + 1]
        split_at = max(window.rfind(separator) for separator in separators)
        if split_at < max_chars // 3:
            split_at = max_chars
        else:
            split_at += 1
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()
    return [chunk for chunk in chunks if chunk]


def reply_for_message(message: InboundMessage, content: str, **kwargs: Any) -> BotReply:
    return BotReply(
        chat_name=message.chat_name,
        content=content,
        event_id=message.event_id,
        message_id=message.message_id,
        peer_user_id=message.peer_user_id,
        context_token=message.context_token,
        transport_name=message.transport_name,
        **kwargs,
    )


class ModelWorker(threading.Thread):
    def __init__(
        self,
        model: Any,
        tasks: "queue.Queue[ModelTask]",
        replies: "queue.Queue[BotReply]",
        stop_event: threading.Event,
        error_reply: str,
        memory_store: Optional[MemoryStore] = None,
        memory_settings: Optional[MemorySettings] = None,
        conversation_agent: Optional[ConversationAgent] = None,
    ):
        super().__init__(name="moon-model-worker", daemon=True)
        self.model = model
        self.tasks = tasks
        self.replies = replies
        self.stop_event = stop_event
        self.error_reply = error_reply
        self.memory_store = memory_store
        self.memory_settings = memory_settings or MemorySettings(enabled=False)
        self.conversation_agent = conversation_agent
        self.memory_jobs: "queue.Queue[MemoryJob]" = queue.Queue(
            maxsize=self.memory_settings.judge_queue_size
        )
        self.last_chat_activity = time.monotonic()

    def _memory_context(self, chat_name: str, user_text: str) -> str:
        if self.memory_store is None:
            return ""
        try:
            memories = self.memory_store.recall(
                chat_name,
                user_text,
                limit=self.memory_settings.recall_limit,
            )
            LOGGER.info("Memory recall chat=%s count=%d", chat_name, len(memories))
            return self.memory_store.format_context(
                memories,
                char_budget=self.memory_settings.recall_char_budget,
            )
        except Exception as exc:
            LOGGER.error(
                "Memory recall failed chat=%s error=%s",
                chat_name,
                type(exc).__name__,
            )
            return ""

    def _queue_memory_job(self, task: ModelTask, response: str) -> None:
        if self.memory_store is None:
            return
        try:
            self.memory_store.record_raw_turn(task.chat_name, task.content, response)
        except Exception as exc:
            LOGGER.error(
                "Raw memory turn failed chat=%s error=%s",
                task.chat_name,
                type(exc).__name__,
            )
        if not should_consider_turn(task.content):
            LOGGER.info("Memory judge skipped chat=%s reason=prefilter", task.chat_name)
            return
        try:
            self.memory_jobs.put_nowait(MemoryJob(task.chat_name, task.content, response))
        except queue.Full:
            LOGGER.warning("Memory judge queue full chat=%s", task.chat_name)

    def _process_memory_job_if_idle(self) -> None:
        if self.memory_store is None or self.memory_jobs.empty():
            return
        if time.monotonic() - self.last_chat_activity < self.memory_settings.judge_idle_seconds:
            return
        try:
            job = self.memory_jobs.get_nowait()
        except queue.Empty:
            return

        try:
            judgement = None
            if self.memory_settings.use_model_judge:
                generate_auxiliary = getattr(self.model, "generate_auxiliary", None)
                if callable(generate_auxiliary):
                    existing = self.memory_store.related_for_judge(
                        job.chat_name,
                        job.user_text,
                    )
                    prompt = build_judge_prompt(
                        job.chat_name,
                        job.user_text,
                        job.assistant_text,
                        existing,
                    )
                    raw_response = generate_auxiliary(prompt, max_new_tokens=420)
                    judgement = parse_memory_judgement(raw_response)
                    if judgement is None:
                        LOGGER.warning("Memory judge returned invalid JSON chat=%s", job.chat_name)
            if judgement is None:
                judgement = heuristic_judgement(job.user_text)

            accepted = self.memory_store.apply_judgement(
                job.chat_name,
                job.user_text,
                job.assistant_text,
                judgement,
            )
            LOGGER.info(
                "Memory judgement chat=%s accepted=%d candidates=%d sensitive=%s",
                job.chat_name,
                accepted,
                len(judgement.decisions),
                judgement.sensitive,
            )
        except Exception as exc:
            LOGGER.error(
                "Memory judgement failed chat=%s error=%s",
                job.chat_name,
                type(exc).__name__,
            )
        finally:
            self.memory_jobs.task_done()

    @staticmethod
    def _plain_reply(task: ModelTask, response: str) -> BotReply:
        return BotReply(
            chat_name=task.chat_name,
            content=response or "……",
            proactive_claim=task.proactive_claim,
            event_id=task.event_id,
            message_id=task.message_id,
            peer_user_id=task.peer_user_id,
            context_token=task.context_token,
            transport_name=task.transport_name,
        )

    def _planned_reply(
        self,
        task: ModelTask,
        response: str,
        proactive: bool = False,
        force_expression: Optional[str] = None,
    ) -> BotReply:
        if self.conversation_agent is None:
            return self._plain_reply(task, response)
        plan = self.conversation_agent.plan_reply(
            task.chat_name,
            task.content,
            response or "……",
            proactive=proactive,
            force_expression=force_expression,
        )
        LOGGER.info(
            "Reply plan chat=%s group=%s bubbles=%d emotion=%s intensity=%.2f expression=%s proactive=%s",
            task.chat_name,
            plan.group_id,
            len(plan.messages),
            plan.emotion,
            plan.intensity,
            Path(plan.expression_path).name if plan.expression_path else "none",
            proactive,
        )
        return BotReply(
            chat_name=task.chat_name,
            content=response or "……",
            bubbles=plan.messages,
            delays=plan.delays,
            emotion=plan.emotion,
            intensity=plan.intensity,
            expression_path=plan.expression_path,
            group_id=plan.group_id,
            proactive_claim=task.proactive_claim,
            event_id=task.event_id,
            message_id=task.message_id,
            peer_user_id=task.peer_user_id,
            context_token=task.context_token,
            transport_name=task.transport_name,
        )

    def _proactive_memory_context(self, chat_name: str) -> str:
        query = (
            self.conversation_agent.proactive_memory_query
            if self.conversation_agent is not None
            else "最近的重要计划和偏好"
        )
        return self._memory_context(chat_name, query)

    def _generate_proactive(self, task: ModelTask) -> str:
        generator = getattr(self.model, "generate_proactive", None)
        if not callable(generator):
            raise RuntimeError("当前推理器不支持主动消息生成")
        return generator(
            session_id=task.chat_name,
            memory_context=self._proactive_memory_context(task.chat_name),
        )

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                task = self.tasks.get(timeout=0.2)
            except queue.Empty:
                self._process_memory_job_if_idle()
                continue

            try:
                self.last_chat_activity = time.monotonic()
                if task.proactive_claim is not None:
                    if (
                        self.conversation_agent is None
                        or not self.conversation_agent.can_send_proactive(task.proactive_claim)
                    ):
                        LOGGER.info(
                            "Canceled stale proactive generation chat=%s",
                            task.chat_name,
                        )
                        continue
                    LOGGER.info("Generating proactive message chat=%s", task.chat_name)
                    response = self._generate_proactive(task)
                    self.replies.put(self._planned_reply(task, response, proactive=True))
                    continue

                force_expression = None
                planned = False
                if task.command == "clear":
                    self.model.clear_history(task.chat_name)
                    response = "这段短期对话上下文已经清空了，长期记忆还保留着。我们重新开始吧。"
                elif task.command == "status":
                    turns = self.model.history_turns(task.chat_name)
                    response = f"运行正常。当前对话保留了 {turns} 轮上下文。"
                elif task.command == "memory":
                    if self.memory_store is None:
                        response = "长期记忆目前没有启用。"
                    else:
                        stats = self.memory_store.stats(task.chat_name)
                        response = (
                            f"长期记忆已启用，目前保存 {stats['active']} 条；"
                            f"已经判断过 {stats['decisions']} 轮对话。"
                        )
                elif task.command == "memories":
                    if self.memory_store is None:
                        response = "长期记忆目前没有启用。"
                    else:
                        items = self.memory_store.list_active(task.chat_name, limit=5)
                        if not items:
                            response = "目前还没有保存长期记忆。"
                        else:
                            lines = [
                                f"{index}. {item.title}：{item.summary}"
                                for index, item in enumerate(items, start=1)
                            ]
                            response = "最近的长期记忆：\n" + "\n".join(lines)
                elif task.command == "forgetall":
                    self.model.clear_history(task.chat_name)
                    if self.memory_store is None:
                        response = "长期记忆目前没有启用，短期上下文已经清空。"
                    else:
                        forgotten = self.memory_store.forget_all(task.chat_name)
                        response = f"已经忘记这段聊天的 {forgotten} 条长期记忆，短期上下文也清空了。"
                elif task.command == "proactive_on":
                    if self.conversation_agent is None:
                        response = "主动聊天模块目前不可用。"
                    else:
                        self.conversation_agent.set_proactive_enabled(task.chat_name, True)
                        response = "主动聊天已经开启。我会避开安静时段，而且上一条没收到回复时不会继续追发。"
                elif task.command == "proactive_off":
                    if self.conversation_agent is None:
                        response = "主动聊天模块目前不可用。"
                    else:
                        self.conversation_agent.set_proactive_enabled(task.chat_name, False)
                        response = "主动聊天已经关闭，我只会在你发来消息后回复。"
                elif task.command == "proactive_status":
                    if self.conversation_agent is None:
                        response = "主动聊天模块目前不可用。"
                    else:
                        status = self.conversation_agent.proactive_status(task.chat_name)
                        state = "开启" if status["enabled"] else "关闭"
                        waiting = "，正在等待你回复上一条主动消息" if status["awaiting_reply"] else ""
                        response = (
                            f"主动聊天：{state}。今天已主动发送 {status['today_count']}/"
                            f"{status['daily_limit']} 次{waiting}。"
                        )
                elif task.command == "proactive_now":
                    response = self._generate_proactive(task)
                    self.replies.put(self._planned_reply(task, response, proactive=True))
                    planned = True
                elif task.command == "expressions_on":
                    if self.conversation_agent is None:
                        response = "情绪图片模块目前不可用。"
                    else:
                        self.conversation_agent.set_expressions_enabled(task.chat_name, True)
                        response = "情绪图片已经开启。只有情绪明显并通过限频时，我才会偶尔发送。"
                elif task.command == "expressions_off":
                    if self.conversation_agent is None:
                        response = "情绪图片模块目前不可用。"
                    else:
                        self.conversation_agent.set_expressions_enabled(task.chat_name, False)
                        response = "情绪图片已经关闭。"
                elif task.command == "expressions_status":
                    if self.conversation_agent is None:
                        response = "情绪图片模块目前不可用。"
                    else:
                        status = self.conversation_agent.expression_status(task.chat_name)
                        state = "开启" if status["enabled"] else "关闭"
                        names = "、".join(status["available"]) or "无"
                        response = (
                            f"情绪图片：{state}。今天已发送 {status['today_count']}/"
                            f"{status['daily_limit']} 张；可用资源：{names}。"
                        )
                elif task.command and task.command.startswith("expression_test:"):
                    force_expression = task.command.split(":", 1)[1]
                    response = f"这是 {force_expression} 情绪图片的发送测试。"
                    self.replies.put(
                        self._planned_reply(task, response, force_expression=force_expression)
                    )
                    planned = True
                else:
                    turns = self.model.history_turns(task.chat_name)
                    LOGGER.info(
                        "Generating reply chat=%s history_turns=%d",
                        task.chat_name,
                        turns,
                    )
                    memory_context = self._memory_context(task.chat_name, task.content)
                    response = self.model.generate(
                        task.content,
                        session_id=task.chat_name,
                        memory_context=memory_context,
                    )
                    self.replies.put(self._planned_reply(task, response))
                    planned = True
                if not planned:
                    self.replies.put(self._plain_reply(task, response))
                if task.command is None:
                    self._queue_memory_job(task, response)
            except Exception as exc:
                LOGGER.error(
                    "Model task failed chat=%s error=%s",
                    task.chat_name,
                    type(exc).__name__,
                )
                if task.proactive_claim is not None and self.conversation_agent is not None:
                    self.conversation_agent.mark_proactive_failed(task.proactive_claim)
                else:
                    self.replies.put(self._plain_reply(task, self.error_reply))
            finally:
                self.last_chat_activity = time.monotonic()
                self.tasks.task_done()


def is_stop_command(value: str) -> bool:
    return value.strip().lower() in {"stop", "quit", "exit", "/stop", "/quit"}


class TerminalCommandListener(threading.Thread):
    def __init__(self, stop_event: threading.Event):
        super().__init__(name="terminal-command-listener", daemon=True)
        self.stop_event = stop_event

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                command = sys.stdin.readline()
            except (OSError, ValueError):
                return
            if command == "":
                return
            if is_stop_command(command):
                self.stop_event.set()
                LOGGER.info("Stop requested from terminal")
                print("Stopping WeChat bot...", flush=True)
                return
            if command.strip():
                print("Terminal command: type stop, quit, or exit.", flush=True)


def configure_logging(log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    logging.basicConfig(level=logging.INFO, handlers=[file_handler, stream_handler])


def _available_send_slots(transport: Any, chat_name: str) -> int:
    getter = getattr(transport, "available_send_slots", None)
    if callable(getter):
        try:
            return max(0, int(getter(chat_name)))
        except Exception:
            return 1_000_000
    getter = getattr(transport, "AvailableSendSlots", None)
    if not callable(getter):
        return 1_000_000
    try:
        return max(0, int(getter(who=chat_name)))
    except Exception:
        return 1_000_000


def _flatten_reply_bubbles(reply: BotReply, max_chars: int) -> list[tuple[str, float]]:
    bubbles = list(reply.bubbles or (reply.content,))
    flattened: list[tuple[str, float]] = []
    for bubble_index, bubble in enumerate(bubbles):
        chunks = split_reply(bubble, max_chars)
        for chunk_index, chunk in enumerate(chunks):
            is_last_chunk = chunk_index == len(chunks) - 1
            is_last_bubble = bubble_index == len(bubbles) - 1
            if not is_last_chunk:
                delay = 0.15
            elif not is_last_bubble and bubble_index < len(reply.delays):
                delay = max(0.0, float(reply.delays[bubble_index]))
            else:
                delay = 0.0
            flattened.append((chunk, delay))
    return flattened


def _send_envelope(transport: Any, envelope: ReplyEnvelope) -> SendResult:
    sender = getattr(transport, "send", None)
    if callable(sender):
        result = sender(envelope)
        if not isinstance(result, SendResult):
            raise TypeError("Transport.send 必须返回 SendResult")
        return result

    text_sent = 0
    image_sent = False
    for part in envelope.parts:
        if part.delay_before:
            time.sleep(part.delay_before)
        if part.kind == "text":
            transport.SendMsg(part.content, who=envelope.chat_name)
            text_sent += 1
            continue
        if part.kind == "image":
            send_files = getattr(transport, "SendFiles", None)
            if not callable(send_files):
                LOGGER.warning("Current WeChat backend cannot send expression images")
                continue
            try:
                send_files(part.content, who=envelope.chat_name)
                image_sent = True
            except Exception as exc:
                if not part.optional:
                    raise
                LOGGER.error(
                    "Failed to send optional expression chat=%s file=%s error=%s",
                    envelope.chat_name,
                    Path(part.content).name,
                    type(exc).__name__,
                )
            continue
        raise ValueError(f"Unsupported outbound part kind: {part.kind}")

    return SendResult(
        complete=True,
        any_sent=bool(text_sent or image_sent),
        text_parts_sent=text_sent,
        image_sent=image_sent,
    )


def send_reply(
    transport: Any,
    reply: BotReply,
    max_chars: int,
    conversation_agent: Optional[ConversationAgent] = None,
) -> SendResult:
    messages = _flatten_reply_bubbles(reply, max_chars)
    expression_path = reply.expression_path
    slots = _available_send_slots(transport, reply.chat_name)

    if expression_path and slots < len(messages) + 1:
        LOGGER.info(
            "Expression suppressed by send-rate budget chat=%s group=%s",
            reply.chat_name,
            reply.group_id,
        )
        expression_path = None
    if slots < len(messages):
        messages = [(chunk, 0.15) for chunk in split_reply(reply.content, max_chars)]
        if messages:
            messages[-1] = (messages[-1][0], 0.0)
        LOGGER.info(
            "Reply bubbles collapsed by send-rate budget chat=%s group=%s count=%d",
            reply.chat_name,
            reply.group_id,
            len(messages),
        )
    if slots < len(messages):
        raise RuntimeError("微信自动回复安全限制：当前一分钟发送名额不足。")

    parts: list[OutboundPart] = []
    delay_before = 0.0
    for message, delay_after in messages:
        parts.append(OutboundPart("text", message, delay_before=delay_before))
        delay_before = delay_after
    if expression_path:
        parts.append(
            OutboundPart(
                "image",
                expression_path,
                delay_before=max(0.35, delay_before),
                optional=True,
            )
        )

    result = _send_envelope(
        transport,
        ReplyEnvelope(
            chat_name=reply.chat_name,
            parts=tuple(parts),
            group_id=reply.group_id,
            trigger_event_id=reply.event_id,
            trigger_message_id=reply.message_id,
            peer_user_id=reply.peer_user_id,
            context_token=reply.context_token,
            proactive=reply.proactive_claim is not None,
        ),
    )

    counted_as_sent = result.any_sent or result.state == "send_unknown"
    if conversation_agent is not None and counted_as_sent:
        if reply.proactive_claim is not None:
            if not conversation_agent.mark_proactive_sent(reply.proactive_claim):
                LOGGER.warning(
                    "Proactive message sent but state claim was stale chat=%s",
                    reply.chat_name,
                )
        else:
            conversation_agent.record_bot_sent(reply.chat_name)
        if result.image_sent or (result.state == "send_unknown" and expression_path):
            conversation_agent.mark_expression_sent(reply.chat_name)
    elif (
        conversation_agent is not None
        and reply.proactive_claim is not None
        and not result.complete
    ):
        conversation_agent.mark_proactive_failed(reply.proactive_claim)

    log_method = LOGGER.info if result.complete else LOGGER.error
    log_method(
        "Reply delivery chat=%s group=%s state=%s complete=%s chars=%d bubbles=%d expression=%s proactive=%s",
        reply.chat_name,
        reply.group_id,
        result.state,
        result.complete,
        len(reply.content),
        len(messages),
        Path(expression_path).name if result.image_sent and expression_path else "none",
        reply.proactive_claim is not None,
    )
    return result


def drain_replies(
    wx: Any,
    replies: "queue.Queue[BotReply]",
    max_chars: int,
    conversation_agent: Optional[ConversationAgent] = None,
) -> None:
    while True:
        try:
            reply = replies.get_nowait()
        except queue.Empty:
            return
        try:
            if (
                reply.proactive_claim is not None
                and conversation_agent is not None
                and not conversation_agent.can_send_proactive(reply.proactive_claim)
            ):
                LOGGER.info("Dropped stale proactive reply chat=%s", reply.chat_name)
                continue
            send_reply(wx, reply, max_chars, conversation_agent)
        except Exception as exc:
            LOGGER.error(
                "Failed to send reply chat=%s error=%s",
                reply.chat_name,
                type(exc).__name__,
            )
            if reply.proactive_claim is not None and conversation_agent is not None:
                conversation_agent.mark_proactive_failed(reply.proactive_claim)
        finally:
            replies.task_done()


def create_model() -> Any:
    try:
        from inference import ADAPTER_PATH, BASE_MODEL_PATH, TheresaInference
    except ImportError as exc:
        raise RuntimeError(
            "模型依赖未安装，请在原本能运行 inference.py 的 Python 环境中启动。"
        ) from exc
    return TheresaInference(BASE_MODEL_PATH, ADAPTER_PATH)


def create_wechat() -> Any:
    try:
        from bot_core.weixin4_client import Weixin4Client, has_weixin4_window

        if has_weixin4_window():
            return Weixin4Client()
    except ImportError as exc:
        raise RuntimeError(
            "微信 4.x 适配器依赖未安装，请重新安装 requirements-wechat.txt。"
        ) from exc

    try:
        from wxauto import WeChat
    except ImportError as exc:
        raise RuntimeError(
            "缺少 wxauto。请运行: python -m pip install -r requirements-wechat.txt"
        ) from exc
    return WeChat()


def create_transport(config: BotConfig) -> MessageTransport:
    if config.transport.mode == "uia":
        from transport.uia_adapter import UIATransport

        return UIATransport(
            create_wechat(),
            config.allowed_chats,
            config.dedup_cache_size,
        )
    if config.transport.mode == "ilink":
        try:
            from ilink.transport import ILinkTransport
        except ImportError as exc:
            raise RuntimeError("iLink 传输模块尚未完整安装") from exc
        return ILinkTransport(
            project_dir=Path(__file__).resolve().parent,
            allowed_chats=config.allowed_chats,
            settings=config.transport.ilink,
        )
    raise RuntimeError(f"Unsupported transport mode: {config.transport.mode}")


def run_ilink_dry_run(config: BotConfig, duration_seconds: float) -> int:
    from ilink.transport import ILinkTransport

    project_dir = Path(__file__).resolve().parent
    log_path = Path(config.log_file)
    if not log_path.is_absolute():
        log_path = project_dir / log_path
    configure_logging(log_path)
    transport = ILinkTransport(
        project_dir=project_dir,
        allowed_chats=config.allowed_chats,
        settings=config.transport.ilink,
        dry_run=True,
    )
    stop_event = threading.Event()
    terminal_listener = TerminalCommandListener(stop_event)
    received = 0
    transport.start()
    terminal_listener.start()
    print(
        "iLink 只收不回测试已开始。请从微信发送一条新消息；"
        "输入 stop、quit 或 exit 可提前结束。",
        flush=True,
    )
    print("测试期间收到的消息会被标记为已测试，不会在正式启动后补回。", flush=True)
    deadline = time.monotonic() + max(5.0, float(duration_seconds))
    try:
        while not stop_event.is_set() and time.monotonic() < deadline:
            remaining = deadline - time.monotonic()
            for message in transport.receive(timeout=min(1.0, max(0.0, remaining))):
                received += 1
                print(
                    f"收到 iLink 消息：聊天={message.chat_name} "
                    f"字数={len(message.content)} 内容={message.content}",
                    flush=True,
                )
                transport.acknowledge_dry_run(message)
    finally:
        stop_event.set()
        transport.stop()
    print(f"iLink 只收不回测试结束，共收到 {received} 条消息。", flush=True)
    return received


def run(config: BotConfig) -> None:
    project_dir = Path(__file__).resolve().parent
    log_path = Path(config.log_file)
    if not log_path.is_absolute():
        log_path = project_dir / log_path
    configure_logging(log_path)

    memory_store = None
    if config.memory.enabled:
        memory_path = Path(config.memory.database_file)
        if not memory_path.is_absolute():
            memory_path = project_dir / memory_path
        memory_store = MemoryStore(memory_path, config.memory)
        LOGGER.info(
            "Long-term memory enabled database=%s model_judge=%s raw_turns=%s",
            memory_path,
            config.memory.use_model_judge,
            config.memory.store_raw_turns,
        )

    conversation_agent = ConversationAgent(project_dir, config.conversation)
    for chat_name in config.allowed_chats:
        conversation_agent.ensure_chat(chat_name)
    LOGGER.info(
        "Conversation agent enabled bubbles=%s proactive_default=%s expressions_default=%s state=%s",
        config.conversation.bubbles.enabled,
        config.conversation.proactive.enabled,
        config.conversation.expressions.enabled,
        conversation_agent.state_path,
    )

    LOGGER.info("Loading local model")
    model = create_model()
    LOGGER.info("Connecting message transport mode=%s", config.transport.mode)
    transport = create_transport(config)
    transport.start()

    tasks: "queue.Queue[ModelTask]" = queue.Queue(maxsize=config.queue_size)
    replies: "queue.Queue[BotReply]" = queue.Queue()
    stop_event = threading.Event()
    worker = ModelWorker(
        model,
        tasks,
        replies,
        stop_event,
        config.error_reply,
        memory_store=memory_store,
        memory_settings=config.memory,
        conversation_agent=conversation_agent,
    )
    terminal_listener = TerminalCommandListener(stop_event)
    worker.start()
    terminal_listener.start()

    def request_stop(*_: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, request_stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, request_stop)

    LOGGER.info("WeChat bot is ready")
    print("Terminal control: type stop, quit, or exit, then press Enter.", flush=True)
    last_proactive_check = 0.0
    try:
        while not stop_event.is_set():
            try:
                incoming = transport.receive(config.poll_interval_seconds)
            except Exception as exc:
                LOGGER.error("Failed to poll transport error=%s", type(exc).__name__)
                try:
                    diagnostics = transport.diagnostics()
                except Exception:
                    diagnostics = {}
                poller = diagnostics.get("poller", {}) if isinstance(diagnostics, dict) else {}
                fatal_error = poller.get("fatal_error", "") if isinstance(poller, dict) else ""
                if fatal_error:
                    LOGGER.error("Transport stopped permanently reason=%s", fatal_error)
                    print(
                        "iLink 连接已经失效，机器人已停止。请重新运行扫码登录。",
                        file=sys.stderr,
                        flush=True,
                    )
                    stop_event.set()
                    continue
                drain_replies(
                    transport,
                    replies,
                    config.max_reply_chars,
                    conversation_agent,
                )
                stop_event.wait(2.0)
                continue
            for message in incoming:
                conversation_agent.record_user_message(message.chat_name)
                LOGGER.info(
                    "Received message chat=%s sender=%s chars=%d",
                    message.chat_name,
                    message.sender,
                    len(message.content),
                )
                if not message.is_text:
                    send_reply(
                        transport,
                        reply_for_message(message, config.unsupported_reply),
                        config.max_reply_chars,
                        conversation_agent,
                    )
                    continue
                if len(message.content) > config.max_message_chars:
                    send_reply(
                        transport,
                        reply_for_message(
                            message,
                            f"这条消息太长了，请控制在 {config.max_message_chars} 个字以内。",
                        ),
                        config.max_reply_chars,
                        conversation_agent,
                    )
                    continue

                command = parse_command(message.content)
                if command == "help":
                    send_reply(
                        transport,
                        reply_for_message(
                            message,
                            "可用命令：/clear 清空短期上下文，/status 查看运行状态，"
                            "/memory 查看长期记忆数量，/memories 查看最近记忆，"
                            "/forgetall 清除本聊天的全部记忆；"
                            "/主动开启、/主动关闭、/主动状态；"
                            "/表情开启、/表情关闭、/表情状态、/表情测试 开心；"
                            "/help 显示帮助。",
                        ),
                        config.max_reply_chars,
                        conversation_agent,
                    )
                    continue

                try:
                    tasks.put_nowait(
                        ModelTask(
                            chat_name=message.chat_name,
                            content=message.content,
                            command=command,
                            event_id=message.event_id,
                            message_id=message.message_id,
                            peer_user_id=message.peer_user_id,
                            context_token=message.context_token,
                            transport_name=message.transport_name,
                        )
                    )
                    typing_starter = getattr(transport, "start_typing", None)
                    if callable(typing_starter):
                        try:
                            typing_starter(message)
                        except Exception as exc:
                            LOGGER.warning(
                                "Typing indicator start failed error=%s",
                                type(exc).__name__,
                            )
                except queue.Full:
                    send_reply(
                        transport,
                        reply_for_message(message, config.queue_full_reply),
                        config.max_reply_chars,
                        conversation_agent,
                    )

            drain_replies(
                transport,
                replies,
                config.max_reply_chars,
                conversation_agent,
            )

            now_monotonic = time.monotonic()
            if (
                now_monotonic - last_proactive_check
                >= config.conversation.proactive.check_interval_seconds
            ):
                last_proactive_check = now_monotonic
                if tasks.empty() and replies.empty():
                    for chat_name in config.allowed_chats:
                        claim = conversation_agent.claim_due_proactive(chat_name)
                        if claim is None:
                            continue
                        try:
                            tasks.put_nowait(
                                ModelTask(
                                    chat_name=chat_name,
                                    content="",
                                    proactive_claim=claim,
                                    transport_name=transport.name,
                                )
                            )
                            LOGGER.info("Queued proactive message chat=%s", chat_name)
                        except queue.Full:
                            conversation_agent.mark_proactive_failed(claim)
                            LOGGER.warning("Could not queue proactive message chat=%s", chat_name)
    finally:
        stop_event.set()
        worker.join(timeout=2.0)
        drain_replies(
            transport,
            replies,
            config.max_reply_chars,
            conversation_agent,
        )
        transport.stop()
        LOGGER.info("WeChat bot stopped")


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="月下本地模型微信机器人")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().parent / "wechat_bot_config.json",
        help="JSON 配置文件路径",
    )
    parser.add_argument(
        "--check-config",
        action="store_true",
        help="只检查配置，不加载模型或连接微信",
    )
    parser.add_argument(
        "--check-wechat",
        action="store_true",
        help="只检查微信后端和窗口控件，不加载模型",
    )
    parser.add_argument(
        "--live-test-output",
        action="store_true",
        help="向白名单联系人发送两条测试文字和一张开心图片，不加载模型",
    )
    parser.add_argument(
        "--test-chat",
        default="",
        help="实测联系人，必须已经位于 allowed_chats；默认使用第一个白名单联系人",
    )
    parser.add_argument(
        "--ilink-login",
        action="store_true",
        help="使用微信扫码登录 iLink；不加载本地模型",
    )
    parser.add_argument(
        "--ilink-listen-dry-run",
        action="store_true",
        help="只测试 iLink 收消息，不生成或发送回复",
    )
    parser.add_argument(
        "--dry-run-seconds",
        type=float,
        default=60.0,
        help="iLink 只收不回测试持续时间，默认 60 秒",
    )
    parser.add_argument(
        "--outbox-report",
        action="store_true",
        help="查看发送失败或结果未知的 iLink 发件箱记录",
    )
    return parser.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    configure_console_encoding()
    args = parse_args(argv)
    try:
        if args.check_wechat:
            wx = create_wechat()
            diagnostics = getattr(wx, "diagnostics", None)
            if diagnostics is None:
                print(f"微信后端可用: {type(wx).__name__}")
            else:
                print(json.dumps(diagnostics(), ensure_ascii=False, indent=2))
            return 0
        config = BotConfig.load(args.config.resolve())
        project_dir = Path(__file__).resolve().parent
        if args.ilink_login:
            from ilink.auth import run_qr_login

            run_qr_login(
                project_dir=project_dir,
                credentials_file=config.transport.ilink.credentials_file,
            )
            return 0
        if args.ilink_listen_dry_run:
            run_ilink_dry_run(config, args.dry_run_seconds)
            return 0
        if args.outbox_report:
            from ilink.transport import ILinkTransport

            transport = ILinkTransport(
                project_dir=project_dir,
                allowed_chats=config.allowed_chats,
                settings=config.transport.ilink,
                dry_run=True,
            )
            try:
                print(
                    json.dumps(
                        transport.outbox_report(),
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            finally:
                transport.stop()
            return 0
        if args.check_config:
            print(f"配置有效，监听对象: {', '.join(config.allowed_chats)}")
            return 0
        if args.live_test_output:
            chat_name = args.test_chat.strip() or config.allowed_chats[0]
            if chat_name not in config.allowed_chats:
                raise ValueError("实测联系人必须已经位于 allowed_chats 白名单中")
            project_dir = Path(__file__).resolve().parent
            test_agent = ConversationAgent(project_dir, config.conversation)
            expression_path = test_agent.expression_path("happy")
            if expression_path is None:
                raise FileNotFoundError("找不到 emoji/happy.png")
            wx = create_wechat()
            wx.AddListenChat(who=chat_name)
            send_reply(
                wx,
                BotReply(
                    chat_name=chat_name,
                    content="多气泡发送测试：第一条。这是第二条；接下来测试开心图片。",
                    bubbles=("多气泡发送测试：第一条。", "这是第二条；接下来测试开心图片。"),
                    delays=(0.8,),
                    expression_path=str(expression_path),
                    group_id="live-output-test",
                ),
                config.max_reply_chars,
            )
            print(f"实测完成：已向 {chat_name} 发送两条文字和 happy.png")
            return 0
        run(config)
        return 0
    except (FileNotFoundError, ValueError, json.JSONDecodeError, RuntimeError) as exc:
        print(f"启动失败: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        LOGGER.exception("Fatal startup error=%s", type(exc).__name__)
        print(f"启动失败: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
