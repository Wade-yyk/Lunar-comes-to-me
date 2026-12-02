import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot_core.conversation_agent import (
    BubbleSettings,
    ConversationAgent,
    ConversationSettings,
    ExpressionSettings,
    ProactiveSettings,
    detect_emotion,
    split_into_bubbles,
)


CHINA_TZ = timezone(timedelta(hours=8))


class ConversationAgentTests(unittest.TestCase):
    def test_emotion_detection_uses_user_and_reply_context(self):
        result = detect_emotion(
            "我今天终于训练成功了！",
            "真的？太好了，我就知道你可以的！",
        )
        self.assertEqual(result.name, "happy")
        self.assertGreaterEqual(result.intensity, 0.7)

        comfort = detect_emotion(
            "今天失败了，有点难过",
            "没事的，慢慢来，我会陪着你。",
        )
        self.assertEqual(comfort.name, "comfort")

    def test_natural_split_never_exceeds_three_bubbles(self):
        text = "等等，你真的做出来了？快让我看看结果。我可是一直在等你的好消息呢。"
        self.assertEqual(len(split_into_bubbles(text, 3)), 3)
        self.assertEqual("".join(split_into_bubbles(text, 3)), text)
        self.assertEqual(len(split_into_bubbles("一句很短的话。", 3)), 1)

    def test_single_bubble_remains_the_majority(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = ConversationSettings(
                bubbles=BubbleSettings(min_chars_for_split=10),
                proactive=ProactiveSettings(
                    enabled=False,
                    state_database_file="state.db",
                ),
            )
            agent = ConversationAgent(temp_dir, settings, rng=random.Random(20260714))
            counts = {1: 0, 2: 0, 3: 0}
            for _ in range(1000):
                plan = agent.plan_reply(
                    "demo-contact",
                    "普通聊天",
                    "第一句说完了。第二句作为补充。第三句也很平静。",
                )
                counts[len(plan.messages)] += 1
            self.assertGreater(counts[1], counts[2] + counts[3])
            self.assertLessEqual(max(counts), 1000)

    def test_user_message_cancels_a_pending_proactive_claim(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = ConversationSettings(
                proactive=ProactiveSettings(
                    enabled=True,
                    state_database_file="state.db",
                    min_idle_minutes=1,
                    max_idle_minutes=1,
                    quiet_start="02:00",
                    quiet_end="03:00",
                    check_interval_seconds=1,
                    retry_minutes=1,
                )
            )
            agent = ConversationAgent(temp_dir, settings, rng=random.Random(1))
            start = datetime(2026, 7, 14, 12, 0, tzinfo=CHINA_TZ)
            agent.ensure_chat("demo-contact", start)
            claim = agent.claim_due_proactive("demo-contact", start + timedelta(minutes=2))
            self.assertIsNotNone(claim)
            self.assertTrue(agent.can_send_proactive(claim))

            agent.record_user_message("demo-contact", start + timedelta(minutes=2, seconds=1))
            self.assertFalse(agent.can_send_proactive(claim))

    def test_proactive_waits_for_reply_after_one_send(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = ConversationSettings(
                proactive=ProactiveSettings(
                    enabled=True,
                    state_database_file="state.db",
                    min_idle_minutes=1,
                    max_idle_minutes=1,
                    quiet_start="02:00",
                    quiet_end="03:00",
                    daily_limit=2,
                    check_interval_seconds=1,
                    retry_minutes=1,
                )
            )
            agent = ConversationAgent(temp_dir, settings, rng=random.Random(1))
            start = datetime(2026, 7, 14, 12, 0, tzinfo=CHINA_TZ)
            agent.ensure_chat("demo-contact", start)
            claim = agent.claim_due_proactive("demo-contact", start + timedelta(minutes=2))
            self.assertIsNotNone(claim)
            self.assertTrue(agent.mark_proactive_sent(claim, start + timedelta(minutes=2)))
            status = agent.proactive_status("demo-contact", start + timedelta(minutes=3))
            self.assertTrue(status["awaiting_reply"])
            self.assertEqual(status["today_count"], 1)
            self.assertIsNone(
                agent.claim_due_proactive("demo-contact", start + timedelta(hours=10))
            )

    def test_proactive_is_deferred_during_quiet_hours(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            settings = ConversationSettings(
                proactive=ProactiveSettings(
                    enabled=True,
                    state_database_file="state.db",
                    min_idle_minutes=1,
                    max_idle_minutes=1,
                    quiet_start="23:00",
                    quiet_end="08:00",
                    check_interval_seconds=1,
                    retry_minutes=1,
                )
            )
            agent = ConversationAgent(temp_dir, settings, rng=random.Random(1))
            start = datetime(2026, 7, 14, 22, 58, tzinfo=CHINA_TZ)
            agent.ensure_chat("demo-contact", start)
            due_in_quiet = start + timedelta(minutes=3)
            self.assertIsNone(agent.claim_due_proactive("demo-contact", due_in_quiet))
            status = agent.proactive_status("demo-contact", due_in_quiet)
            deferred = datetime.fromisoformat(status["next_at"]).astimezone(CHINA_TZ)
            self.assertEqual(deferred.date(), (start + timedelta(days=1)).date())
            self.assertGreaterEqual(deferred.hour, 8)

    def test_expression_requires_opt_in_but_force_test_is_available(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            emoji_dir = Path(temp_dir) / "emoji"
            emoji_dir.mkdir()
            (emoji_dir / "happy.png").touch()
            settings = ConversationSettings(
                proactive=ProactiveSettings(
                    enabled=False,
                    state_database_file="state.db",
                ),
                expressions=ExpressionSettings(
                    enabled=False,
                    directory="emoji",
                    probability=1.0,
                    min_intensity=0.0,
                    cooldown_minutes=0,
                    daily_limit=1,
                ),
            )
            agent = ConversationAgent(temp_dir, settings, rng=random.Random(1))
            now = datetime(2026, 7, 14, 12, 0, tzinfo=CHINA_TZ)
            self.assertIsNone(agent.choose_expression("demo-contact", "happy", 1.0, now=now))
            self.assertTrue(
                agent.choose_expression("demo-contact", "happy", 1.0, now=now, force=True)
            )

            agent.set_expressions_enabled("demo-contact", True, now)
            self.assertTrue(agent.choose_expression("demo-contact", "happy", 1.0, now=now))
            agent.mark_expression_sent("demo-contact", now)
            self.assertIsNone(
                agent.choose_expression(
                    "demo-contact",
                    "happy",
                    1.0,
                    now=now + timedelta(minutes=1),
                )
            )


if __name__ == "__main__":
    unittest.main()
