"""Persistent, selective long-term memory for the local WeChat bot.

The store intentionally keeps ordinary chat out of SQLite by default. A turn is
judged after the reply has been sent, and only durable facts selected by the
judge become memory items. Retrieval is lightweight and Chinese-aware so the
first version has no embedding-model dependency.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence


MEMORY_TYPES = {
    "profile",
    "preference",
    "relationship",
    "event",
    "plan",
    "project",
    "constraint",
}

MEMORY_TYPE_LABELS = {
    "profile": "个人信息",
    "preference": "偏好",
    "relationship": "关系",
    "event": "经历",
    "plan": "计划",
    "project": "项目",
    "constraint": "约束",
}

RECALL_INTENT_WORDS = (
    "记得",
    "还记得",
    "之前",
    "以前",
    "上次",
    "曾经",
    "关于我",
    "我说过",
    "提过",
)

TRIVIAL_MESSAGES = {
    "你好",
    "嗨",
    "hi",
    "hello",
    "在吗",
    "嗯",
    "哦",
    "好",
    "好的",
    "行",
    "可以",
    "谢谢",
    "晚安",
    "早安",
    "哈哈",
    "哈哈哈",
    "收到",
    "知道了",
}

STOP_TERMS = {
    "这个",
    "那个",
    "什么",
    "怎么",
    "为什么",
    "可以",
    "还是",
    "现在",
    "然后",
    "一下",
    "一个",
    "我的",
    "你的",
    "我们",
    "你们",
    "他们",
    "记得",
    "之前",
    "以前",
    "上次",
    "说过",
}

SENSITIVE_PATTERNS = (
    re.compile(r"\b(?:api[_ -]?key|access[_ -]?token|secret[_ -]?key|password)\b", re.I),
    re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"(?:密码|口令|验证码|身份证|银行卡|信用卡|私钥|助记词)"),
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    re.compile(r"(?<!\d)\d{16,19}(?!\d)"),
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(value: Optional[datetime] = None) -> str:
    return (value or _now()).replace(microsecond=0).isoformat()


def _clamp(value: Any, lower: float, upper: float, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return max(lower, min(upper, number))


def _compact_text(value: Any, max_chars: int) -> str:
    text = re.sub(r"\s+", " ", str(value or "")).strip()
    return text[:max_chars]


def _source_hash(chat_name: str, user_text: str, assistant_text: str) -> str:
    payload = "\0".join((chat_name, user_text, assistant_text)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _memory_key(value: Any, memory_type: str, title: str) -> str:
    raw = str(value or "").strip().lower()
    cleaned = re.sub(r"[^a-z0-9_.-]+", ".", raw).strip(".-_")
    if cleaned:
        return cleaned[:120]
    digest = hashlib.sha1(title.encode("utf-8")).hexdigest()[:12]
    return f"{memory_type}.{digest}"


def _json_list(value: Any, max_items: int = 8) -> tuple[str, ...]:
    if isinstance(value, str):
        value = re.split(r"[,，、]", value)
    if not isinstance(value, (list, tuple)):
        return ()
    output = []
    for item in value:
        text = _compact_text(item, 32)
        if text and text not in output:
            output.append(text)
        if len(output) >= max_items:
            break
    return tuple(output)


@dataclass(frozen=True)
class MemorySettings:
    enabled: bool = True
    database_file: str = "data/memory/moon_memory.db"
    use_model_judge: bool = True
    judge_idle_seconds: float = 4.0
    judge_queue_size: int = 100
    recall_limit: int = 5
    recall_char_budget: int = 1000
    min_importance: float = 0.55
    store_raw_turns: bool = False
    raw_retention_days: int = 30

    @classmethod
    def from_mapping(cls, value: Any) -> "MemorySettings":
        data = value if isinstance(value, Mapping) else {}
        settings = cls(
            enabled=bool(data.get("enabled", True)),
            database_file=str(data.get("database_file", cls.database_file)),
            use_model_judge=bool(data.get("use_model_judge", True)),
            judge_idle_seconds=float(data.get("judge_idle_seconds", 4.0)),
            judge_queue_size=int(data.get("judge_queue_size", 100)),
            recall_limit=int(data.get("recall_limit", 5)),
            recall_char_budget=int(data.get("recall_char_budget", 1000)),
            min_importance=float(data.get("min_importance", 0.55)),
            store_raw_turns=bool(data.get("store_raw_turns", False)),
            raw_retention_days=int(data.get("raw_retention_days", 30)),
        )
        if settings.judge_idle_seconds < 0:
            raise ValueError("memory.judge_idle_seconds 不能小于 0")
        if min(settings.judge_queue_size, settings.recall_limit, settings.recall_char_budget) < 1:
            raise ValueError("memory 队列、召回条数和字符预算必须大于 0")
        if not 0 <= settings.min_importance <= 1:
            raise ValueError("memory.min_importance 必须在 0 到 1 之间")
        if settings.raw_retention_days < 1:
            raise ValueError("memory.raw_retention_days 必须大于 0")
        return settings


@dataclass(frozen=True)
class MemoryDecision:
    action: str
    memory_key: str
    memory_type: str
    title: str
    summary: str
    tags: tuple[str, ...]
    importance: float
    confidence: float
    ttl_days: Optional[int] = None
    target_memory_id: Optional[int] = None
    event_time: Optional[str] = None


@dataclass(frozen=True)
class MemoryJudgement:
    sensitive: bool
    reason: str
    decisions: tuple[MemoryDecision, ...]
    raw_response: str = ""


@dataclass(frozen=True)
class MemoryItem:
    id: int
    memory_key: str
    memory_type: str
    title: str
    summary: str
    tags: tuple[str, ...]
    importance: float
    confidence: float
    updated_at: str
    score: float = 0.0


def contains_sensitive_data(text: str) -> bool:
    return any(pattern.search(str(text or "")) for pattern in SENSITIVE_PATTERNS)


def should_consider_turn(user_text: str) -> bool:
    compact = re.sub(r"[\s，。！？!?、,.~～]+", "", str(user_text or "")).lower()
    if not compact or compact.startswith("/") or contains_sensitive_data(user_text):
        return False
    if compact in TRIVIAL_MESSAGES:
        return False
    if len(compact) <= 2:
        return False
    return True


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    text = str(text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def _decision_from_mapping(value: Any) -> Optional[MemoryDecision]:
    if not isinstance(value, Mapping):
        return None
    action = str(value.get("action", "add")).strip().lower()
    if action not in {"add", "update", "delete", "ignore"}:
        action = "ignore"
    if value.get("should_store") is False:
        action = "ignore"

    memory_type = str(value.get("memory_type", "event")).strip().lower()
    if memory_type not in MEMORY_TYPES:
        memory_type = "event"
    title = _compact_text(value.get("title"), 80)
    summary = _compact_text(value.get("summary"), 500)
    if action not in {"delete", "ignore"} and (not title or not summary):
        return None

    target = value.get("target_memory_id")
    try:
        target_memory_id = int(target) if target is not None else None
    except (TypeError, ValueError):
        target_memory_id = None

    ttl_value = value.get("ttl_days")
    try:
        ttl_days = int(ttl_value) if ttl_value is not None else None
    except (TypeError, ValueError):
        ttl_days = None
    if ttl_days is not None:
        ttl_days = max(1, min(3650, ttl_days))

    return MemoryDecision(
        action=action,
        memory_key=_memory_key(value.get("memory_key"), memory_type, title or summary),
        memory_type=memory_type,
        title=title,
        summary=summary,
        tags=_json_list(value.get("tags")),
        importance=_clamp(value.get("importance"), 0, 1, 0.5),
        confidence=_clamp(value.get("confidence"), 0, 1, 0.7),
        ttl_days=ttl_days,
        target_memory_id=target_memory_id,
        event_time=_compact_text(value.get("event_time"), 40) or None,
    )


def parse_memory_judgement(text: str) -> Optional[MemoryJudgement]:
    payload = _extract_json_object(text)
    if payload is None:
        return None
    sensitive = bool(payload.get("sensitive", False))
    reason = _compact_text(payload.get("reason"), 300)
    raw_memories = payload.get("memories")
    if raw_memories is None and any(key in payload for key in ("action", "should_store", "summary")):
        raw_memories = [payload]
    if not isinstance(raw_memories, list):
        raw_memories = []
    decisions = tuple(
        decision
        for decision in (_decision_from_mapping(item) for item in raw_memories[:4])
        if decision is not None and decision.action != "ignore"
    )
    if sensitive:
        decisions = ()
    return MemoryJudgement(
        sensitive=sensitive,
        reason=reason,
        decisions=decisions,
        raw_response=_compact_text(text, 4000),
    )


def heuristic_judgement(user_text: str) -> MemoryJudgement:
    """Conservative fallback used when the LLM does not return valid JSON."""
    text = _compact_text(user_text, 500)
    if contains_sensitive_data(text):
        return MemoryJudgement(True, "命中敏感信息过滤", ())

    patterns = (
        ("preference", "用户偏好", ("我喜欢", "我不喜欢", "我更喜欢", "我习惯", "我讨厌")),
        ("profile", "用户信息", ("我叫", "我的名字", "我是", "我住在", "我的生日")),
        ("plan", "用户计划", ("我打算", "我计划", "我要在", "明天要", "下周要")),
        ("project", "进行中的项目", ("我的项目", "这个项目", "训练模型", "微信机器人", "数据集")),
        ("constraint", "用户要求", ("以后不要", "请一直", "必须记住", "回答时不要")),
    )
    for memory_type, title, keywords in patterns:
        if any(keyword in text for keyword in keywords):
            key_seed = next(keyword for keyword in keywords if keyword in text)
            decision = MemoryDecision(
                action="add",
                memory_key=_memory_key("", memory_type, f"{title}:{key_seed}:{text[:30]}"),
                memory_type=memory_type,
                title=title,
                summary=text,
                tags=(key_seed,),
                importance=0.62,
                confidence=0.45,
            )
            return MemoryJudgement(False, "模型判断失败，使用保守规则", (decision,))
    return MemoryJudgement(False, "没有足够强的长期记忆信号", ())


def build_judge_prompt(
    chat_name: str,
    user_text: str,
    assistant_text: str,
    existing_memories: Sequence[MemoryItem],
) -> str:
    existing = [
        {
            "id": item.id,
            "memory_key": item.memory_key,
            "memory_type": item.memory_type,
            "title": item.title,
            "summary": item.summary,
        }
        for item in existing_memories[:6]
    ]
    return f"""你是一个严格的长期记忆管理员。判断下面这轮对话中，用户亲自表达的内容是否值得在未来对话中长期使用。

只记录：稳定的个人信息和偏好、持续计划、进行中的项目、重要经历、关系信息、长期约束。
不要记录：寒暄、临时情绪、一次性问题、助手猜测或编造的内容、角色扮演台词、密码/令牌/证件号/银行卡/精确联系方式等敏感信息。
若用户修正了旧信息，使用 update 并填写旧记忆 id；若用户明确要求忘记旧信息，使用 delete。一次对话可提取 0 到 4 条。
summary 必须是简洁、客观、可独立理解的中文事实，不要写“用户说了”或助手的情绪。memory_key 使用稳定的英文点分键，例如 preference.food.coffee、project.wechat_bot.model。
importance 和 confidence 是 0 到 1。短期计划设置 ttl_days；稳定信息填 null。

当前时间：{datetime.now().astimezone().replace(microsecond=0).isoformat()}
聊天对象：{chat_name}
已有相关记忆：{json.dumps(existing, ensure_ascii=False)}
用户消息：{user_text}
助手回复：{assistant_text}

只输出一个合法 JSON 对象，不要 Markdown，不要解释：
{{
  "sensitive": false,
  "reason": "一句话理由",
  "memories": [
    {{
      "action": "add|update|delete",
      "target_memory_id": null,
      "memory_key": "project.example.topic",
      "memory_type": "profile|preference|relationship|event|plan|project|constraint",
      "title": "简短标题",
      "summary": "客观事实",
      "tags": ["关键词"],
      "importance": 0.7,
      "confidence": 0.8,
      "ttl_days": null,
      "event_time": null
    }}
  ]
}}"""


def _normalize_for_search(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", str(text or "").lower())


def _search_terms(text: str) -> set[str]:
    text = str(text or "").lower()
    terms = {word for word in re.findall(r"[a-z0-9_]{2,}", text)}
    for sequence in re.findall(r"[\u4e00-\u9fff]+", text):
        if len(sequence) == 1:
            terms.add(sequence)
            continue
        terms.update(sequence[index:index + 2] for index in range(len(sequence) - 1))
        if len(sequence) >= 3:
            terms.update(sequence[index:index + 3] for index in range(len(sequence) - 2))
    return {term for term in terms if term not in STOP_TERMS}


def _jaccard(left: Iterable[str], right: Iterable[str]) -> float:
    left_set, right_set = set(left), set(right)
    union = left_set | right_set
    return len(left_set & right_set) / len(union) if union else 0.0


class MemoryStore:
    def __init__(self, database_path: Path | str, settings: Optional[MemorySettings] = None):
        self.database_path = Path(database_path)
        self.settings = settings or MemorySettings()
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self._write_lock = threading.RLock()
        self._initialize()
        self.cleanup_expired()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=15)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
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

    def _initialize(self) -> None:
        with self._write_lock, self._connection() as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS memory_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_name TEXT NOT NULL,
                    memory_key TEXT NOT NULL,
                    memory_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    tags_json TEXT NOT NULL DEFAULT '[]',
                    importance REAL NOT NULL,
                    confidence REAL NOT NULL,
                    source_hash TEXT,
                    source_excerpt TEXT,
                    event_time TEXT,
                    expires_at TEXT,
                    status TEXT NOT NULL DEFAULT 'active',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_accessed_at TEXT,
                    access_count INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(chat_name, memory_key)
                );

                CREATE TABLE IF NOT EXISTS memory_decisions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_name TEXT NOT NULL,
                    source_hash TEXT NOT NULL,
                    action_count INTEGER NOT NULL,
                    sensitive INTEGER NOT NULL DEFAULT 0,
                    reason TEXT,
                    decision_json TEXT NOT NULL,
                    source_excerpt TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS raw_turns (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_name TEXT NOT NULL,
                    user_text TEXT NOT NULL,
                    assistant_text TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_memory_chat_status
                    ON memory_items(chat_name, status, importance DESC, updated_at DESC);
                CREATE INDEX IF NOT EXISTS idx_memory_expiry
                    ON memory_items(status, expires_at);
                CREATE INDEX IF NOT EXISTS idx_decisions_chat_time
                    ON memory_decisions(chat_name, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_raw_turns_expiry
                    ON raw_turns(expires_at);
                """
            )

    def cleanup_expired(self) -> None:
        now = _iso()
        with self._write_lock, self._connection() as connection:
            connection.execute(
                """UPDATE memory_items SET status = 'expired', updated_at = ?
                   WHERE status = 'active' AND expires_at IS NOT NULL AND expires_at <= ?""",
                (now, now),
            )
            connection.execute("DELETE FROM raw_turns WHERE expires_at <= ?", (now,))

    def record_raw_turn(self, chat_name: str, user_text: str, assistant_text: str) -> None:
        if not self.settings.store_raw_turns or contains_sensitive_data(user_text):
            return
        created = _now()
        expires = created + timedelta(days=self.settings.raw_retention_days)
        with self._write_lock, self._connection() as connection:
            connection.execute(
                """INSERT INTO raw_turns(chat_name, user_text, assistant_text, created_at, expires_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (chat_name, user_text, assistant_text, _iso(created), _iso(expires)),
            )

    def _row_to_item(self, row: sqlite3.Row, score: float = 0.0) -> MemoryItem:
        try:
            tags = tuple(json.loads(row["tags_json"]))
        except (TypeError, ValueError, json.JSONDecodeError):
            tags = ()
        return MemoryItem(
            id=int(row["id"]),
            memory_key=str(row["memory_key"]),
            memory_type=str(row["memory_type"]),
            title=str(row["title"]),
            summary=str(row["summary"]),
            tags=tags,
            importance=float(row["importance"]),
            confidence=float(row["confidence"]),
            updated_at=str(row["updated_at"]),
            score=score,
        )

    def _active_rows(self, chat_name: str, maximum: int = 500) -> list[sqlite3.Row]:
        now = _iso()
        with self._connection() as connection:
            return list(
                connection.execute(
                    """SELECT * FROM memory_items
                       WHERE chat_name = ? AND status = 'active'
                         AND (expires_at IS NULL OR expires_at > ?)
                       ORDER BY importance DESC, updated_at DESC LIMIT ?""",
                    (chat_name, now, maximum),
                )
            )

    @staticmethod
    def _query_type_boost(query: str, memory_type: str) -> float:
        mappings = {
            "preference": ("喜欢", "讨厌", "偏好", "爱吃", "习惯"),
            "profile": ("我是谁", "名字", "生日", "住哪", "关于我"),
            "plan": ("计划", "打算", "安排", "明天", "下周", "以后"),
            "project": ("项目", "模型", "训练", "数据", "文件", "微信", "代码"),
            "event": ("发生", "经历", "那次", "上次"),
            "relationship": ("关系", "朋友", "家人", "同事"),
            "constraint": ("要求", "规则", "不要", "必须"),
        }
        return 0.45 if any(word in query for word in mappings.get(memory_type, ())) else 0.0

    def recall(self, chat_name: str, query: str, limit: Optional[int] = None) -> list[MemoryItem]:
        limit = max(1, int(limit or self.settings.recall_limit))
        rows = self._active_rows(chat_name)
        if not rows:
            return []

        query_terms = _search_terms(query)
        normalized_query = _normalize_for_search(query)
        broad_recall = any(word in query for word in RECALL_INTENT_WORDS)
        scored: list[tuple[float, sqlite3.Row]] = []
        for row in rows:
            candidate_text = " ".join(
                (row["title"], row["summary"], row["tags_json"], row["memory_key"])
            )
            candidate_terms = _search_terms(candidate_text)
            overlap = _jaccard(query_terms, candidate_terms)
            type_boost = self._query_type_boost(query, str(row["memory_type"]))
            exact_boost = 0.0
            if len(normalized_query) >= 3 and normalized_query in _normalize_for_search(candidate_text):
                exact_boost = 1.0
            elif any(len(term) >= 2 and term in candidate_terms for term in query_terms):
                exact_boost = 0.35

            try:
                updated = datetime.fromisoformat(str(row["updated_at"]))
                age_days = max(0.0, (_now() - updated).total_seconds() / 86400)
            except (TypeError, ValueError):
                age_days = 365
            recency = math.exp(-age_days / 180.0)
            importance = float(row["importance"])
            score = overlap * 4.0 + exact_boost + type_boost + importance * 0.35 + recency * 0.1

            has_semantic_signal = overlap > 0 or exact_boost > 0 or type_boost > 0
            if has_semantic_signal or broad_recall:
                if broad_recall and not has_semantic_signal:
                    score += importance * 0.6
                scored.append((score, row))

        scored.sort(key=lambda item: (item[0], float(item[1]["importance"])), reverse=True)
        selected = scored[:limit]
        items = [self._row_to_item(row, score) for score, row in selected]
        if items:
            ids = [item.id for item in items]
            placeholders = ",".join("?" for _ in ids)
            with self._write_lock, self._connection() as connection:
                connection.execute(
                    f"""UPDATE memory_items
                        SET last_accessed_at = ?, access_count = access_count + 1
                        WHERE id IN ({placeholders})""",
                    (_iso(), *ids),
                )
        return items

    def format_context(
        self,
        memories: Sequence[MemoryItem],
        char_budget: Optional[int] = None,
    ) -> str:
        budget = max(100, int(char_budget or self.settings.recall_char_budget))
        lines = []
        used = 0
        for item in memories:
            label = MEMORY_TYPE_LABELS.get(item.memory_type, item.memory_type)
            line = f"- [{label}] {item.title}：{item.summary}"
            if used + len(line) > budget:
                remaining = budget - used
                if remaining >= 40:
                    lines.append(line[:remaining])
                break
            lines.append(line)
            used += len(line) + 1
        return "\n".join(lines)

    def related_for_judge(self, chat_name: str, user_text: str, limit: int = 6) -> list[MemoryItem]:
        recalled = self.recall(chat_name, user_text, limit=limit)
        if len(recalled) >= limit:
            return recalled
        seen = {item.id for item in recalled}
        for row in self._active_rows(chat_name, maximum=20):
            if int(row["id"]) in seen:
                continue
            recalled.append(self._row_to_item(row))
            if len(recalled) >= limit:
                break
        return recalled

    def _find_similar_id(
        self,
        connection: sqlite3.Connection,
        chat_name: str,
        decision: MemoryDecision,
    ) -> Optional[int]:
        rows = connection.execute(
            """SELECT id, title, memory_key FROM memory_items
               WHERE chat_name = ? AND memory_type = ? AND status = 'active'""",
            (chat_name, decision.memory_type),
        )
        decision_terms = _search_terms(decision.title)
        best_id, best_score = None, 0.0
        for row in rows:
            title_score = _jaccard(decision_terms, _search_terms(row["title"]))
            key_score = SequenceMatcher(None, decision.memory_key, row["memory_key"]).ratio()
            score = max(title_score, key_score)
            if score > best_score:
                best_id, best_score = int(row["id"]), score
        return best_id if best_score >= 0.78 else None

    def _upsert_decision(
        self,
        connection: sqlite3.Connection,
        chat_name: str,
        decision: MemoryDecision,
        source_hash: str,
        source_excerpt: str,
        now: str,
    ) -> bool:
        if decision.action == "ignore" or decision.importance < self.settings.min_importance:
            return False

        target_id = decision.target_memory_id
        if target_id is not None:
            row = connection.execute(
                "SELECT id FROM memory_items WHERE id = ? AND chat_name = ? AND status = 'active'",
                (target_id, chat_name),
            ).fetchone()
            if row is None:
                target_id = None

        if decision.action == "delete":
            if target_id is None:
                return False
            connection.execute(
                "UPDATE memory_items SET status = 'deleted', updated_at = ? WHERE id = ?",
                (now, target_id),
            )
            return True

        if target_id is None:
            row = connection.execute(
                "SELECT id FROM memory_items WHERE chat_name = ? AND memory_key = ?",
                (chat_name, decision.memory_key),
            ).fetchone()
            target_id = int(row["id"]) if row is not None else None
        if target_id is None and decision.action == "update":
            target_id = self._find_similar_id(connection, chat_name, decision)

        expires_at = None
        if decision.ttl_days is not None:
            expires_at = _iso(_now() + timedelta(days=decision.ttl_days))
        tags_json = json.dumps(decision.tags, ensure_ascii=False)
        if target_id is not None:
            connection.execute(
                """UPDATE memory_items
                   SET memory_key = ?, memory_type = ?, title = ?, summary = ?, tags_json = ?,
                       importance = ?, confidence = ?, source_hash = ?, source_excerpt = ?,
                       event_time = ?, expires_at = ?, status = 'active', updated_at = ?
                   WHERE id = ?""",
                (
                    decision.memory_key,
                    decision.memory_type,
                    decision.title,
                    decision.summary,
                    tags_json,
                    decision.importance,
                    decision.confidence,
                    source_hash,
                    source_excerpt,
                    decision.event_time,
                    expires_at,
                    now,
                    target_id,
                ),
            )
            return True

        connection.execute(
            """INSERT INTO memory_items(
                   chat_name, memory_key, memory_type, title, summary, tags_json,
                   importance, confidence, source_hash, source_excerpt, event_time,
                   expires_at, status, created_at, updated_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, ?)
               ON CONFLICT(chat_name, memory_key) DO UPDATE SET
                   memory_type = excluded.memory_type,
                   title = excluded.title,
                   summary = excluded.summary,
                   tags_json = excluded.tags_json,
                   importance = excluded.importance,
                   confidence = excluded.confidence,
                   source_hash = excluded.source_hash,
                   source_excerpt = excluded.source_excerpt,
                   event_time = excluded.event_time,
                   expires_at = excluded.expires_at,
                   status = 'active',
                   updated_at = excluded.updated_at""",
            (
                chat_name,
                decision.memory_key,
                decision.memory_type,
                decision.title,
                decision.summary,
                tags_json,
                decision.importance,
                decision.confidence,
                source_hash,
                source_excerpt,
                decision.event_time,
                expires_at,
                now,
                now,
            ),
        )
        return True

    def apply_judgement(
        self,
        chat_name: str,
        user_text: str,
        assistant_text: str,
        judgement: MemoryJudgement,
    ) -> int:
        digest = _source_hash(chat_name, user_text, assistant_text)
        now = _iso()
        accepted = 0
        source_excerpt = _compact_text(user_text, 500)
        with self._write_lock, self._connection() as connection:
            if not judgement.sensitive:
                for decision in judgement.decisions:
                    accepted += int(
                        self._upsert_decision(
                            connection,
                            chat_name,
                            decision,
                            digest,
                            source_excerpt,
                            now,
                        )
                    )

            stored_excerpt = source_excerpt if accepted else None
            stored_reason = judgement.reason if accepted else (
                "敏感信息未写入" if judgement.sensitive else "未达到长期记忆阈值"
            )
            serialized_memories = []
            for item in judgement.decisions:
                if item.action != "ignore" and item.importance >= self.settings.min_importance:
                    serialized_memories.append(asdict(item))
                else:
                    serialized_memories.append(
                        {
                            "action": item.action,
                            "memory_type": item.memory_type,
                            "importance": item.importance,
                            "confidence": item.confidence,
                        }
                    )
            serialized = {
                "sensitive": judgement.sensitive,
                "reason": stored_reason,
                "memories": serialized_memories,
            }
            connection.execute(
                """INSERT INTO memory_decisions(
                       chat_name, source_hash, action_count, sensitive, reason,
                       decision_json, source_excerpt, created_at
                   ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    chat_name,
                    digest,
                    accepted,
                    int(judgement.sensitive),
                    stored_reason,
                    json.dumps(serialized, ensure_ascii=False),
                    stored_excerpt,
                    now,
                ),
            )
        return accepted

    def stats(self, chat_name: str) -> dict[str, int]:
        with self._connection() as connection:
            active = connection.execute(
                "SELECT COUNT(*) FROM memory_items WHERE chat_name = ? AND status = 'active'",
                (chat_name,),
            ).fetchone()[0]
            decisions = connection.execute(
                "SELECT COUNT(*) FROM memory_decisions WHERE chat_name = ?",
                (chat_name,),
            ).fetchone()[0]
            raw_turns = connection.execute(
                "SELECT COUNT(*) FROM raw_turns WHERE chat_name = ?",
                (chat_name,),
            ).fetchone()[0]
        return {"active": int(active), "decisions": int(decisions), "raw_turns": int(raw_turns)}

    def forget_all(self, chat_name: str) -> int:
        with self._write_lock, self._connection() as connection:
            row = connection.execute(
                "SELECT COUNT(*) FROM memory_items WHERE chat_name = ? AND status = 'active'",
                (chat_name,),
            ).fetchone()
            count = int(row[0])
            connection.execute("DELETE FROM memory_items WHERE chat_name = ?", (chat_name,))
            connection.execute("DELETE FROM memory_decisions WHERE chat_name = ?", (chat_name,))
            connection.execute("DELETE FROM raw_turns WHERE chat_name = ?", (chat_name,))
        return count

    def list_active(self, chat_name: str, limit: int = 50) -> list[MemoryItem]:
        return [self._row_to_item(row) for row in self._active_rows(chat_name, max(1, limit))]
