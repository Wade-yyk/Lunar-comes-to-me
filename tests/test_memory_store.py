import json
import queue
import tempfile
import threading
import unittest
from pathlib import Path

from bot_core.memory_store import (
    MemoryDecision,
    MemoryJudgement,
    MemorySettings,
    MemoryStore,
    build_judge_prompt,
    contains_sensitive_data,
    parse_memory_judgement,
    should_consider_turn,
)
from wechat_bot import ModelTask, ModelWorker


class FakeMemoryModel:
    def __init__(self):
        self.last_memory_context = ""

    def history_turns(self, session_id):
        return 0

    def generate(self, user_text, session_id, memory_context=""):
        self.last_memory_context = memory_context
        return "回答"

    def clear_history(self, session_id):
        return None


class MemoryStoreTests(unittest.TestCase):
    def create_store(self, directory: str) -> MemoryStore:
        settings = MemorySettings(
            database_file="memory.db",
            min_importance=0.55,
            store_raw_turns=False,
        )
        return MemoryStore(Path(directory) / "memory.db", settings)

    @staticmethod
    def preference_decision(summary: str, action: str = "add", target_id=None):
        return MemoryDecision(
            action=action,
            memory_key="preference.drink.coffee",
            memory_type="preference",
            title="饮品偏好",
            summary=summary,
            tags=("咖啡", "饮品"),
            importance=0.82,
            confidence=0.9,
            target_memory_id=target_id,
        )

    def test_prefilter_skips_chitchat_and_sensitive_text(self):
        self.assertFalse(should_consider_turn("你好"))
        self.assertFalse(should_consider_turn("我的密码是 abc123"))
        self.assertTrue(contains_sensitive_data("API key: sk-abcdefghijklmnop"))
        self.assertTrue(should_consider_turn("我喜欢喝不加糖的咖啡"))

    def test_json_judgement_parser_accepts_fenced_output(self):
        payload = {
            "sensitive": False,
            "reason": "稳定偏好",
            "memories": [
                {
                    "action": "add",
                    "memory_key": "preference.drink.coffee",
                    "memory_type": "preference",
                    "title": "咖啡偏好",
                    "summary": "用户喜欢不加糖的咖啡。",
                    "tags": ["咖啡", "无糖"],
                    "importance": 0.8,
                    "confidence": 0.9,
                    "ttl_days": None,
                }
            ],
        }
        result = parse_memory_judgement(
            "```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```"
        )
        self.assertIsNotNone(result)
        self.assertEqual(len(result.decisions), 1)
        self.assertEqual(result.decisions[0].memory_type, "preference")

    def test_memory_persists_and_chinese_query_recalls_it(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = self.create_store(temp_dir)
            judgement = MemoryJudgement(
                sensitive=False,
                reason="稳定偏好",
                decisions=(self.preference_decision("用户喜欢喝不加糖的咖啡。"),),
            )
            accepted = store.apply_judgement("demo-contact", "我喜欢无糖咖啡", "我记住了", judgement)
            self.assertEqual(accepted, 1)

            reopened = self.create_store(temp_dir)
            recalled = reopened.recall("demo-contact", "你还记得我喜欢喝什么吗")
            self.assertEqual(len(recalled), 1)
            self.assertIn("咖啡", recalled[0].summary)
            self.assertIn("[偏好]", reopened.format_context(recalled))

    def test_update_replaces_existing_memory_instead_of_duplicating(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = self.create_store(temp_dir)
            first = MemoryJudgement(
                False,
                "稳定偏好",
                (self.preference_decision("用户喜欢无糖咖啡。"),),
            )
            store.apply_judgement("demo-contact", "我喜欢无糖咖啡", "好", first)
            item_id = store.list_active("demo-contact")[0].id

            update = MemoryJudgement(
                False,
                "用户修正偏好",
                (
                    self.preference_decision(
                        "用户现在更喜欢加奶的咖啡。",
                        action="update",
                        target_id=item_id,
                    ),
                ),
            )
            store.apply_judgement("demo-contact", "我现在更喜欢加奶咖啡", "明白", update)

            items = store.list_active("demo-contact")
            self.assertEqual(len(items), 1)
            self.assertIn("加奶", items[0].summary)

    def test_rejected_turn_keeps_no_raw_excerpt_by_default(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = self.create_store(temp_dir)
            store.apply_judgement(
                "demo-contact",
                "今天有点困",
                "早点休息",
                MemoryJudgement(False, "临时状态", ()),
            )
            stats = store.stats("demo-contact")
            self.assertEqual(stats["active"], 0)
            self.assertEqual(stats["decisions"], 1)
            self.assertEqual(stats["raw_turns"], 0)

    def test_judge_prompt_contains_existing_memory_and_current_turn(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = self.create_store(temp_dir)
            judgement = MemoryJudgement(
                False,
                "稳定偏好",
                (self.preference_decision("用户喜欢无糖咖啡。"),),
            )
            store.apply_judgement("demo-contact", "我喜欢无糖咖啡", "好", judgement)
            existing = store.list_active("demo-contact")
            prompt = build_judge_prompt("demo-contact", "我改喝拿铁了", "知道了", existing)
            self.assertIn("用户喜欢无糖咖啡", prompt)
            self.assertIn("我改喝拿铁了", prompt)
            self.assertIn("只输出一个合法 JSON", prompt)

    def test_model_worker_injects_recalled_memory_into_generation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            store = self.create_store(temp_dir)
            store.apply_judgement(
                "demo-contact",
                "我喜欢无糖咖啡",
                "好",
                MemoryJudgement(
                    False,
                    "稳定偏好",
                    (self.preference_decision("用户喜欢喝不加糖的咖啡。"),),
                ),
            )
            model = FakeMemoryModel()
            tasks = queue.Queue()
            replies = queue.Queue()
            stop_event = threading.Event()
            worker = ModelWorker(
                model,
                tasks,
                replies,
                stop_event,
                "错误",
                memory_store=store,
                memory_settings=MemorySettings(use_model_judge=False),
            )
            worker.start()
            tasks.put(ModelTask("demo-contact", "你还记得我的咖啡偏好吗"))
            reply = replies.get(timeout=2)
            stop_event.set()
            worker.join(timeout=2)

            self.assertEqual(reply.content, "回答")
            self.assertIn("不加糖的咖啡", model.last_memory_context)


if __name__ == "__main__":
    unittest.main()
