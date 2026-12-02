"""Conversation direction, proactive timing, and expression selection.

This module deliberately keeps the normal chat path lightweight. It uses local
rules plus bounded randomness to direct one model response into one to three
WeChat bubbles, while SQLite persists only timing and feature-control state.
"""

from __future__ import annotations

import math
import random
import re
import secrets
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, time as datetime_time, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence


EMOTIONS = ("neutral", "happy", "shy", "jealous", "worried", "angry", "sleepy", "comfort")
EXPRESSION_EMOTIONS = tuple(item for item in EMOTIONS if item != "neutral")
EXPRESSION_ALIASES = {
    "开心": "happy",
    "高兴": "happy",
    "happy": "happy",
    "害羞": "shy",
    "shy": "shy",
    "吃醋": "jealous",
    "嫉妒": "jealous",
    "jealous": "jealous",
    "担心": "worried",
    "忧虑": "worried",
    "worried": "worried",
    "生气": "angry",
    "angry": "angry",
    "困": "sleepy",
    "困倦": "sleepy",
    "sleepy": "sleepy",
    "安慰": "comfort",
    "comfort": "comfort",
}


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on", "开启"}
    return bool(value)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: Optional[datetime]) -> datetime:
    value = value or _utc_now()
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _iso(value: Optional[datetime] = None) -> str:
    return _aware(value).astimezone(timezone.utc).replace(microsecond=0).isoformat()


def _from_iso(value: Any) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return _aware(parsed).astimezone(timezone.utc)


def _parse_clock(value: str) -> datetime_time:
    try:
        hour, minute = (int(part) for part in str(value).split(":", 1))
        return datetime_time(hour=hour, minute=minute)
    except (TypeError, ValueError):
        raise ValueError(f"无效的时间格式: {value}，应为 HH:MM") from None


@dataclass(frozen=True)
class BubbleSettings:
    enabled: bool = True
    max_bubbles: int = 3
    one_bubble_probability: float = 0.82
    two_bubble_probability: float = 0.15
    three_bubble_probability: float = 0.03
    high_emotion_threshold: float = 0.72
    min_chars_for_split: int = 24
    min_delay_seconds: float = 0.7
    max_delay_seconds: float = 1.8

    @classmethod
    def from_mapping(cls, value: Any) -> "BubbleSettings":
        data = value if isinstance(value, Mapping) else {}
        settings = cls(
            enabled=_as_bool(data.get("enabled"), True),
            max_bubbles=int(data.get("max_bubbles", 3)),
            one_bubble_probability=float(data.get("one_bubble_probability", 0.82)),
            two_bubble_probability=float(data.get("two_bubble_probability", 0.15)),
            three_bubble_probability=float(data.get("three_bubble_probability", 0.03)),
            high_emotion_threshold=float(data.get("high_emotion_threshold", 0.72)),
            min_chars_for_split=int(data.get("min_chars_for_split", 24)),
            min_delay_seconds=float(data.get("min_delay_seconds", 0.7)),
            max_delay_seconds=float(data.get("max_delay_seconds", 1.8)),
        )
        if not 1 <= settings.max_bubbles <= 3:
            raise ValueError("conversation.bubbles.max_bubbles 必须在 1 到 3 之间")
        probabilities = (
            settings.one_bubble_probability,
            settings.two_bubble_probability,
            settings.three_bubble_probability,
        )
        if any(item < 0 for item in probabilities) or sum(probabilities) <= 0:
            raise ValueError("conversation.bubbles 的概率配置无效")
        if not 0 <= settings.high_emotion_threshold <= 1:
            raise ValueError("conversation.bubbles.high_emotion_threshold 必须在 0 到 1 之间")
        if settings.min_chars_for_split < 1:
            raise ValueError("conversation.bubbles.min_chars_for_split 必须大于 0")
        if settings.min_delay_seconds < 0 or settings.max_delay_seconds < settings.min_delay_seconds:
            raise ValueError("conversation.bubbles 的消息间隔配置无效")
        return settings


@dataclass(frozen=True)
class ProactiveSettings:
    enabled: bool = False
    state_database_file: str = "data/memory/conversation_state.db"
    min_idle_minutes: float = 120.0
    max_idle_minutes: float = 360.0
    quiet_start: str = "23:30"
    quiet_end: str = "08:00"
    daily_limit: int = 2
    check_interval_seconds: float = 30.0
    retry_minutes: float = 60.0

    @classmethod
    def from_mapping(cls, value: Any) -> "ProactiveSettings":
        data = value if isinstance(value, Mapping) else {}
        settings = cls(
            enabled=_as_bool(data.get("enabled"), False),
            state_database_file=str(
                data.get("state_database_file", "data/memory/conversation_state.db")
            ),
            min_idle_minutes=float(data.get("min_idle_minutes", 120.0)),
            max_idle_minutes=float(data.get("max_idle_minutes", 360.0)),
            quiet_start=str(data.get("quiet_start", "23:30")),
            quiet_end=str(data.get("quiet_end", "08:00")),
            daily_limit=int(data.get("daily_limit", 2)),
            check_interval_seconds=float(data.get("check_interval_seconds", 30.0)),
            retry_minutes=float(data.get("retry_minutes", 60.0)),
        )
        if settings.min_idle_minutes < 1 or settings.max_idle_minutes < settings.min_idle_minutes:
            raise ValueError("conversation.proactive 的空闲时间范围无效")
        if settings.daily_limit < 1 or settings.check_interval_seconds < 1 or settings.retry_minutes < 1:
            raise ValueError("conversation.proactive 的限额和间隔必须大于 0")
        _parse_clock(settings.quiet_start)
        _parse_clock(settings.quiet_end)
        return settings


@dataclass(frozen=True)
class ExpressionSettings:
    enabled: bool = False
    directory: str = "emoji"
    probability: float = 0.08
    min_intensity: float = 0.72
    cooldown_minutes: float = 120.0
    daily_limit: int = 1

    @classmethod
    def from_mapping(cls, value: Any) -> "ExpressionSettings":
        data = value if isinstance(value, Mapping) else {}
        settings = cls(
            enabled=_as_bool(data.get("enabled"), False),
            directory=str(data.get("directory", "emoji")),
            probability=float(data.get("probability", 0.08)),
            min_intensity=float(data.get("min_intensity", 0.72)),
            cooldown_minutes=float(data.get("cooldown_minutes", 120.0)),
            daily_limit=int(data.get("daily_limit", 1)),
        )
        if not 0 <= settings.probability <= 1 or not 0 <= settings.min_intensity <= 1:
            raise ValueError("conversation.expressions 的概率和强度必须在 0 到 1 之间")
        if settings.cooldown_minutes < 0 or settings.daily_limit < 1:
            raise ValueError("conversation.expressions 的冷却和每日限额无效")
        return settings


@dataclass(frozen=True)
class ConversationSettings:
    bubbles: BubbleSettings = BubbleSettings()
    proactive: ProactiveSettings = ProactiveSettings()
    expressions: ExpressionSettings = ExpressionSettings()

    @classmethod
    def from_mapping(cls, value: Any) -> "ConversationSettings":
        data = value if isinstance(value, Mapping) else {}
        return cls(
            bubbles=BubbleSettings.from_mapping(data.get("bubbles")),
            proactive=ProactiveSettings.from_mapping(data.get("proactive")),
            expressions=ExpressionSettings.from_mapping(data.get("expressions")),
        )


@dataclass(frozen=True)
class EmotionResult:
    name: str
    intensity: float


@dataclass(frozen=True)
class ReplyPlan:
    group_id: str
    messages: tuple[str, ...]
    delays: tuple[float, ...]
    emotion: str
    intensity: float
    expression_path: Optional[str] = None


@dataclass(frozen=True)
class ProactiveClaim:
    chat_name: str
    token: str
    trigger_user_at: str


EMOTION_KEYWORDS = {
    "happy": ("开心", "高兴", "太好了", "成功", "好耶", "哈哈", "喜欢", "爱你", "想你"),
    "shy": ("害羞", "脸红", "亲亲", "抱抱", "可爱", "老婆", "心跳", "不好意思"),
    "jealous": ("吃醋", "醋意", "观星", "丽塔", "芽衣", "别的女孩", "女朋友", "不许找"),
    "worried": ("担心", "害怕", "焦虑", "难过", "不舒服", "生病", "失败", "压力", "出事"),
    "angry": ("生气", "气死", "过分", "讨厌你", "混蛋", "可恶", "恼火"),
    "sleepy": ("困了", "好困", "睡觉", "晚安", "熬夜", "打哈欠", "想睡"),
    "comfort": ("安慰", "没事的", "别难过", "陪着你", "抱住", "会好起来", "慢慢来"),
}


def detect_emotion(user_text: str, response: str, now: Optional[datetime] = None) -> EmotionResult:
    user = str(user_text or "")
    reply = str(response or "")
    combined = user + "\n" + reply
    scores = {name: 0.0 for name in EMOTION_KEYWORDS}
    for name, keywords in EMOTION_KEYWORDS.items():
        scores[name] = sum(1.0 for keyword in keywords if keyword in combined)

    if any(keyword in user for keyword in EMOTION_KEYWORDS["worried"]) and any(
        keyword in reply for keyword in EMOTION_KEYWORDS["comfort"]
    ):
        scores["comfort"] += 1.8
    if any(name in user for name in ("观星", "丽塔", "芽衣")) and any(
        keyword in reply for keyword in ("哼", "吃醋", "在意", "不许", "陪我")
    ):
        scores["jealous"] += 1.5

    local_now = _aware(now).astimezone()
    if local_now.hour >= 23 or local_now.hour < 6:
        if any(keyword in combined for keyword in ("困", "睡", "晚安", "休息")):
            scores["sleepy"] += 0.8

    emotion, score = max(scores.items(), key=lambda item: item[1])
    if score <= 0:
        punctuation = len(re.findall(r"[!！?？]{2,}|[~～]{2,}", combined))
        return EmotionResult("neutral", min(0.45, 0.2 + punctuation * 0.08))

    punctuation_boost = min(0.16, len(re.findall(r"[!！?？~～]", combined)) * 0.025)
    intensity = min(0.98, 0.38 + score * 0.17 + punctuation_boost)
    return EmotionResult(emotion, round(intensity, 3))


def _natural_parts(text: str) -> list[str]:
    text = re.sub(r"\r\n?", "\n", str(text or "")).strip()
    if not text:
        return []
    parts = [
        item.strip()
        for item in re.split(r"(?<=[。！？!?；;…])\s*|\n+", text)
        if item.strip()
    ]
    return parts or [text]


def _split_longest_clause(parts: list[str]) -> bool:
    if not parts:
        return False
    index = max(range(len(parts)), key=lambda item: len(parts[item]))
    part = parts[index]
    matches = list(re.finditer(r"[，,：:]", part))
    if not matches:
        return False
    midpoint = len(part) / 2
    match = min(matches, key=lambda item: abs(item.end() - midpoint))
    left, right = part[:match.end()].strip(), part[match.end():].strip()
    if len(left) < 4 or len(right) < 4:
        return False
    parts[index:index + 1] = [left, right]
    return True


def split_into_bubbles(text: str, desired: int) -> tuple[str, ...]:
    desired = max(1, min(3, int(desired)))
    parts = _natural_parts(text)
    while len(parts) < desired and _split_longest_clause(parts):
        pass
    desired = min(desired, len(parts))
    if desired <= 1:
        return (str(text or "").strip(),)

    groups: list[list[str]] = [[] for _ in range(desired)]
    remaining_length = sum(len(item) for item in parts)
    part_index = 0
    for group_index in range(desired):
        groups_left = desired - group_index
        target = max(1, math.ceil(remaining_length / groups_left))
        while part_index < len(parts):
            parts_left = len(parts) - part_index
            if groups[group_index] and parts_left <= groups_left - 1:
                break
            candidate = parts[part_index]
            current_length = sum(len(item) for item in groups[group_index])
            if groups[group_index] and current_length + len(candidate) > target:
                break
            groups[group_index].append(candidate)
            remaining_length -= len(candidate)
            part_index += 1
        if not groups[group_index] and part_index < len(parts):
            candidate = parts[part_index]
            groups[group_index].append(candidate)
            remaining_length -= len(candidate)
            part_index += 1
    if part_index < len(parts):
        groups[-1].extend(parts[part_index:])
    return tuple("".join(group).strip() for group in groups if group)


class ConversationAgent:
    def __init__(
        self,
        project_dir: Path | str,
        settings: Optional[ConversationSettings] = None,
        rng: Optional[random.Random] = None,
    ):
        self.project_dir = Path(project_dir)
        self.settings = settings or ConversationSettings()
        self.rng = rng or random.Random()
        self._lock = threading.RLock()
        state_path = Path(self.settings.proactive.state_database_file)
        if not state_path.is_absolute():
            state_path = self.project_dir / state_path
        self.state_path = state_path
        self.state_path.parent.mkdir(parents=True, exist_ok=True)

        expression_dir = Path(self.settings.expressions.directory)
        if not expression_dir.is_absolute():
            expression_dir = self.project_dir / expression_dir
        self.expression_dir = expression_dir
        self._initialize_database()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.state_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 15000")
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _initialize_database(self) -> None:
        with self._lock, self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_state (
                    chat_name TEXT PRIMARY KEY,
                    last_user_at TEXT NOT NULL,
                    last_bot_at TEXT,
                    last_proactive_at TEXT,
                    next_proactive_at TEXT,
                    proactive_enabled INTEGER NOT NULL,
                    proactive_day TEXT,
                    proactive_count INTEGER NOT NULL DEFAULT 0,
                    awaiting_proactive_reply INTEGER NOT NULL DEFAULT 0,
                    pending_token TEXT,
                    pending_user_at TEXT,
                    expressions_enabled INTEGER NOT NULL,
                    expression_day TEXT,
                    expression_count INTEGER NOT NULL DEFAULT 0,
                    last_expression_at TEXT,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def _next_proactive_time(self, now: datetime) -> datetime:
        settings = self.settings.proactive
        minutes = self.rng.uniform(settings.min_idle_minutes, settings.max_idle_minutes)
        return _aware(now) + timedelta(minutes=minutes)

    def ensure_chat(self, chat_name: str, now: Optional[datetime] = None) -> None:
        now = _aware(now)
        with self._lock, self._connection() as connection:
            exists = connection.execute(
                "SELECT 1 FROM conversation_state WHERE chat_name = ?",
                (chat_name,),
            ).fetchone()
            if exists is not None:
                return
            next_at = self._next_proactive_time(now) if self.settings.proactive.enabled else None
            connection.execute(
                """INSERT INTO conversation_state(
                       chat_name, last_user_at, next_proactive_at, proactive_enabled,
                       expressions_enabled, updated_at
                   ) VALUES (?, ?, ?, ?, ?, ?)""",
                (
                    chat_name,
                    _iso(now),
                    _iso(next_at) if next_at else None,
                    int(self.settings.proactive.enabled),
                    int(self.settings.expressions.enabled),
                    _iso(now),
                ),
            )

    def record_user_message(self, chat_name: str, now: Optional[datetime] = None) -> None:
        now = _aware(now)
        self.ensure_chat(chat_name, now)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT proactive_enabled FROM conversation_state WHERE chat_name = ?",
                (chat_name,),
            ).fetchone()
            enabled = bool(row["proactive_enabled"])
            next_at = self._next_proactive_time(now) if enabled else None
            connection.execute(
                """UPDATE conversation_state
                   SET last_user_at = ?, next_proactive_at = ?, awaiting_proactive_reply = 0,
                       pending_token = NULL, pending_user_at = NULL, updated_at = ?
                   WHERE chat_name = ?""",
                (_iso(now), _iso(next_at) if next_at else None, _iso(now), chat_name),
            )

    def record_bot_sent(self, chat_name: str, now: Optional[datetime] = None) -> None:
        now = _aware(now)
        self.ensure_chat(chat_name, now)
        with self._lock, self._connection() as connection:
            connection.execute(
                "UPDATE conversation_state SET last_bot_at = ?, updated_at = ? WHERE chat_name = ?",
                (_iso(now), _iso(now), chat_name),
            )

    def set_proactive_enabled(
        self,
        chat_name: str,
        enabled: bool,
        now: Optional[datetime] = None,
    ) -> None:
        now = _aware(now)
        self.ensure_chat(chat_name, now)
        next_at = self._next_proactive_time(now) if enabled else None
        with self._lock, self._connection() as connection:
            connection.execute(
                """UPDATE conversation_state
                   SET proactive_enabled = ?, next_proactive_at = ?, pending_token = NULL,
                       pending_user_at = NULL, awaiting_proactive_reply = 0, updated_at = ?
                   WHERE chat_name = ?""",
                (int(enabled), _iso(next_at) if next_at else None, _iso(now), chat_name),
            )

    def set_expressions_enabled(
        self,
        chat_name: str,
        enabled: bool,
        now: Optional[datetime] = None,
    ) -> None:
        now = _aware(now)
        self.ensure_chat(chat_name, now)
        with self._lock, self._connection() as connection:
            connection.execute(
                """UPDATE conversation_state SET expressions_enabled = ?, updated_at = ?
                   WHERE chat_name = ?""",
                (int(enabled), _iso(now), chat_name),
            )

    def _local_day(self, now: datetime) -> str:
        return _aware(now).astimezone().date().isoformat()

    def _quiet_end_after(self, now: datetime) -> Optional[datetime]:
        local_now = _aware(now).astimezone()
        start = _parse_clock(self.settings.proactive.quiet_start)
        end = _parse_clock(self.settings.proactive.quiet_end)
        current = local_now.time().replace(tzinfo=None)
        if start < end:
            in_quiet = start <= current < end
            end_date = local_now.date()
        else:
            in_quiet = current >= start or current < end
            end_date = local_now.date() + timedelta(days=1) if current >= start else local_now.date()
        if not in_quiet:
            return None
        local_end = datetime.combine(end_date, end, tzinfo=local_now.tzinfo)
        return local_end.astimezone(timezone.utc)

    def claim_due_proactive(
        self,
        chat_name: str,
        now: Optional[datetime] = None,
    ) -> Optional[ProactiveClaim]:
        now = _aware(now)
        self.ensure_chat(chat_name, now)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM conversation_state WHERE chat_name = ?",
                (chat_name,),
            ).fetchone()
            if not row or not bool(row["proactive_enabled"]):
                return None
            if row["pending_token"] or bool(row["awaiting_proactive_reply"]):
                return None

            day = self._local_day(now)
            count = int(row["proactive_count"]) if row["proactive_day"] == day else 0
            if count >= self.settings.proactive.daily_limit:
                return None
            next_at = _from_iso(row["next_proactive_at"])
            if next_at is None or next_at > now:
                return None

            quiet_end = self._quiet_end_after(now)
            if quiet_end is not None:
                delayed = quiet_end + timedelta(minutes=self.rng.uniform(15, 60))
                connection.execute(
                    """UPDATE conversation_state SET next_proactive_at = ?, updated_at = ?
                       WHERE chat_name = ?""",
                    (_iso(delayed), _iso(now), chat_name),
                )
                return None

            token = secrets.token_hex(12)
            trigger_user_at = str(row["last_user_at"])
            connection.execute(
                """UPDATE conversation_state
                   SET pending_token = ?, pending_user_at = ?, updated_at = ?
                   WHERE chat_name = ?""",
                (token, trigger_user_at, _iso(now), chat_name),
            )
            return ProactiveClaim(chat_name, token, trigger_user_at)

    def can_send_proactive(self, claim: ProactiveClaim) -> bool:
        self.ensure_chat(claim.chat_name)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                """SELECT pending_token, pending_user_at, last_user_at, proactive_enabled
                   FROM conversation_state WHERE chat_name = ?""",
                (claim.chat_name,),
            ).fetchone()
        return bool(
            row
            and bool(row["proactive_enabled"])
            and row["pending_token"] == claim.token
            and row["pending_user_at"] == claim.trigger_user_at
            and row["last_user_at"] == claim.trigger_user_at
        )

    def mark_proactive_sent(self, claim: ProactiveClaim, now: Optional[datetime] = None) -> bool:
        now = _aware(now)
        day = self._local_day(now)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT pending_token, proactive_day, proactive_count FROM conversation_state WHERE chat_name = ?",
                (claim.chat_name,),
            ).fetchone()
            if row is None or row["pending_token"] != claim.token:
                return False
            count = int(row["proactive_count"]) if row["proactive_day"] == day else 0
            connection.execute(
                """UPDATE conversation_state
                   SET last_bot_at = ?, last_proactive_at = ?, next_proactive_at = NULL,
                       proactive_day = ?, proactive_count = ?, awaiting_proactive_reply = 1,
                       pending_token = NULL, pending_user_at = NULL, updated_at = ?
                   WHERE chat_name = ?""",
                (_iso(now), _iso(now), day, count + 1, _iso(now), claim.chat_name),
            )
        return True

    def mark_proactive_failed(self, claim: ProactiveClaim, now: Optional[datetime] = None) -> None:
        now = _aware(now)
        retry_at = now + timedelta(minutes=self.settings.proactive.retry_minutes)
        with self._lock, self._connection() as connection:
            connection.execute(
                """UPDATE conversation_state
                   SET pending_token = NULL, pending_user_at = NULL, next_proactive_at = ?, updated_at = ?
                   WHERE chat_name = ? AND pending_token = ?""",
                (_iso(retry_at), _iso(now), claim.chat_name, claim.token),
            )

    def proactive_status(self, chat_name: str, now: Optional[datetime] = None) -> dict[str, Any]:
        now = _aware(now)
        self.ensure_chat(chat_name, now)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM conversation_state WHERE chat_name = ?",
                (chat_name,),
            ).fetchone()
        day = self._local_day(now)
        count = int(row["proactive_count"]) if row["proactive_day"] == day else 0
        return {
            "enabled": bool(row["proactive_enabled"]),
            "today_count": count,
            "daily_limit": self.settings.proactive.daily_limit,
            "awaiting_reply": bool(row["awaiting_proactive_reply"]),
            "next_at": row["next_proactive_at"],
        }

    def expression_status(self, chat_name: str, now: Optional[datetime] = None) -> dict[str, Any]:
        now = _aware(now)
        self.ensure_chat(chat_name, now)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM conversation_state WHERE chat_name = ?",
                (chat_name,),
            ).fetchone()
        day = self._local_day(now)
        count = int(row["expression_count"]) if row["expression_day"] == day else 0
        available = [name for name in EXPRESSION_EMOTIONS if self.expression_path(name) is not None]
        return {
            "enabled": bool(row["expressions_enabled"]),
            "today_count": count,
            "daily_limit": self.settings.expressions.daily_limit,
            "available": available,
        }

    def expression_path(self, emotion: str) -> Optional[Path]:
        emotion = EXPRESSION_ALIASES.get(str(emotion or "").strip().lower(), str(emotion or "").strip().lower())
        if emotion not in EXPRESSION_EMOTIONS:
            return None
        path = (self.expression_dir / f"{emotion}.png").resolve()
        try:
            path.relative_to(self.expression_dir.resolve())
        except ValueError:
            return None
        return path if path.is_file() else None

    def choose_expression(
        self,
        chat_name: str,
        emotion: str,
        intensity: float,
        now: Optional[datetime] = None,
        force: bool = False,
    ) -> Optional[str]:
        now = _aware(now)
        path = self.expression_path(emotion)
        if path is None:
            return None
        self.ensure_chat(chat_name, now)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM conversation_state WHERE chat_name = ?",
                (chat_name,),
            ).fetchone()
        if force:
            return str(path)
        if not bool(row["expressions_enabled"]):
            return None
        settings = self.settings.expressions
        if intensity < settings.min_intensity:
            return None
        day = self._local_day(now)
        count = int(row["expression_count"]) if row["expression_day"] == day else 0
        if count >= settings.daily_limit:
            return None
        last_expression = _from_iso(row["last_expression_at"])
        if last_expression is not None:
            elapsed = (now - last_expression).total_seconds() / 60.0
            if elapsed < settings.cooldown_minutes:
                return None
        if self.rng.random() >= settings.probability:
            return None
        return str(path)

    def mark_expression_sent(self, chat_name: str, now: Optional[datetime] = None) -> None:
        now = _aware(now)
        self.ensure_chat(chat_name, now)
        day = self._local_day(now)
        with self._lock, self._connection() as connection:
            row = connection.execute(
                "SELECT expression_day, expression_count FROM conversation_state WHERE chat_name = ?",
                (chat_name,),
            ).fetchone()
            count = int(row["expression_count"]) if row["expression_day"] == day else 0
            connection.execute(
                """UPDATE conversation_state
                   SET expression_day = ?, expression_count = ?, last_expression_at = ?, updated_at = ?
                   WHERE chat_name = ?""",
                (day, count + 1, _iso(now), _iso(now), chat_name),
            )

    def _bubble_count(self, response: str, emotion: EmotionResult, proactive: bool) -> int:
        settings = self.settings.bubbles
        if not settings.enabled or settings.max_bubbles <= 1:
            return 1
        text = str(response or "").strip()
        if (
            len(text) < settings.min_chars_for_split
            or "```" in text
            or re.search(r"https?://", text)
            or re.search(r"(?m)^\s*(?:[-*]|\d+[.、])\s+", text)
        ):
            return 1

        if proactive:
            weights = (0.88, 0.11, 0.01)
        elif emotion.intensity >= settings.high_emotion_threshold and len(text) >= 36:
            weights = (0.52, 0.36, 0.12)
        elif len(text) >= 90:
            weights = (0.68, 0.27, 0.05)
        else:
            weights = (
                settings.one_bubble_probability,
                settings.two_bubble_probability,
                settings.three_bubble_probability,
            )
        choices = tuple(range(1, min(3, settings.max_bubbles) + 1))
        selected_weights = weights[: len(choices)]
        return int(self.rng.choices(choices, weights=selected_weights, k=1)[0])

    def plan_reply(
        self,
        chat_name: str,
        user_text: str,
        response: str,
        proactive: bool = False,
        force_expression: Optional[str] = None,
        now: Optional[datetime] = None,
    ) -> ReplyPlan:
        now = _aware(now)
        response = str(response or "").strip()
        emotion = detect_emotion(user_text, response, now)
        desired = self._bubble_count(response, emotion, proactive)
        messages = split_into_bubbles(response, desired)
        delays = tuple(
            round(
                self.rng.uniform(
                    self.settings.bubbles.min_delay_seconds,
                    self.settings.bubbles.max_delay_seconds,
                ),
                2,
            )
            for _ in range(max(0, len(messages) - 1))
        )
        expression_name = force_expression or emotion.name
        expression_path = self.choose_expression(
            chat_name,
            expression_name,
            emotion.intensity,
            now=now,
            force=force_expression is not None,
        )
        return ReplyPlan(
            group_id=uuid.uuid4().hex[:12],
            messages=messages,
            delays=delays,
            emotion=emotion.name,
            intensity=emotion.intensity,
            expression_path=expression_path,
        )

    @property
    def proactive_memory_query(self) -> str:
        return "最近的重要计划、进行中的项目、稳定偏好和值得关心的事情"
