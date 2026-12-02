import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wechat_bot import (
    BotReply,
    BotConfig,
    RecentMessageIds,
    extract_incoming_messages,
    is_stop_command,
    parse_command,
    send_reply,
    split_reply,
)
from bot_core.weixin4_client import (
    ChatState,
    Weixin4Client,
    appended_entries,
    normalize_message_text,
    should_scan_chat,
)
from transport.base import OutboundPart, ReplyEnvelope
from transport.uia_adapter import UIATransport


class FakeChat:
    def __init__(self, who):
        self.who = who


class FakeMessage:
    def __init__(self, message_type, content, message_id="1", sender="好友"):
        self.type = message_type
        self.content = content
        self.id = message_id
        self.sender = sender


class FakeRect:
    left = 10
    right = 30
    top = 20
    bottom = 60

    def width(self):
        return self.right - self.left

    def height(self):
        return self.bottom - self.top


class FakeControl:
    BoundingRectangle = FakeRect()


class FakeWindow:
    def __init__(self, error=None):
        self.error = error
        self.activations = 0

    def SetActive(self, waitTime=0):
        self.activations += 1
        if self.error is not None:
            raise self.error


class FakeWxSender:
    def __init__(self, slots=10):
        self.slots = slots
        self.messages = []
        self.files = []

    def AvailableSendSlots(self, who=None):
        return self.slots

    def SendMsg(self, message, who=None):
        self.messages.append((who, message))

    def SendFiles(self, path, who=None):
        self.files.append((who, path))

    def AddListenChat(self, who=None):
        return None

    def GetListenMessage(self):
        return {}


class FakeInput:
    def __init__(self):
        self.keys = []

    def Click(self):
        return None

    def SendKeys(self, keys, waitTime=0):
        self.keys.append((keys, waitTime))


class WeChatBotTests(unittest.TestCase):
    def test_only_whitelisted_friend_messages_are_accepted(self):
        allowed_chat = FakeChat("允许的人")
        blocked_chat = FakeChat("其他人")
        raw = {
            allowed_chat: [
                FakeMessage("friend", "你好", "a"),
                FakeMessage("self", "机器人自己的回复", "b"),
            ],
            blocked_chat: [FakeMessage("friend", "不应处理", "c")],
        }

        messages = extract_incoming_messages(
            raw,
            ["允许的人"],
            RecentMessageIds(10),
        )

        self.assertEqual([message.content for message in messages], ["你好"])

    def test_duplicate_message_id_is_ignored(self):
        chat = FakeChat("允许的人")
        recent = RecentMessageIds(10)
        raw = {chat: [FakeMessage("friend", "你好", "same-id")]}

        first = extract_incoming_messages(raw, ["允许的人"], recent)
        second = extract_incoming_messages(raw, ["允许的人"], recent)

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])

    def test_media_placeholder_is_marked_non_text(self):
        chat = FakeChat("允许的人")
        raw = {chat: [FakeMessage("friend", "[图片]", "image-id")]}

        messages = extract_incoming_messages(raw, ["允许的人"], RecentMessageIds(10))

        self.assertFalse(messages[0].is_text)

    def test_commands_and_reply_splitting(self):
        self.assertEqual(parse_command(" /清空 "), "clear")
        self.assertEqual(parse_command("/status"), "status")
        self.assertEqual(parse_command("/memory"), "memory")
        self.assertEqual(parse_command("/记忆列表"), "memories")
        self.assertEqual(parse_command("/忘记全部"), "forgetall")
        self.assertEqual(parse_command("/主动开启"), "proactive_on")
        self.assertEqual(parse_command("/表情测试 开心"), "expression_test:happy")
        self.assertIsNone(parse_command("普通消息"))
        chunks = split_reply("第一句。第二句。第三句。", 5)
        self.assertEqual("".join(chunks), "第一句。第二句。第三句。")
        self.assertTrue(all(len(chunk) <= 5 for chunk in chunks))

    def test_config_requires_whitelist(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "config.json"
            path.write_text('{"allowed_chats": []}', encoding="utf-8")
            with self.assertRaises(ValueError):
                BotConfig.load(path)

    def test_valid_config_loads(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "config.json"
            path.write_text(
                '{"allowed_chats": ["联系人A"], "queue_size": 5}',
                encoding="utf-8",
            )
            config = BotConfig.load(path)
            self.assertEqual(config.allowed_chats, ("联系人A",))
            self.assertEqual(config.queue_size, 5)
            self.assertTrue(config.memory.enabled)
            self.assertFalse(config.memory.store_raw_turns)
            self.assertTrue(config.conversation.bubbles.enabled)
            self.assertFalse(config.conversation.proactive.enabled)
            self.assertFalse(config.conversation.expressions.enabled)
            self.assertEqual(config.transport.mode, "uia")

    def test_config_rejects_automatic_transport_fallback(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "config.json"
            path.write_text(
                '{"allowed_chats": ["联系人A"], "transport": {"mode": "auto"}}',
                encoding="utf-8",
            )
            with self.assertRaises(ValueError):
                BotConfig.load(path)

    @patch("transport.uia_adapter.time.sleep")
    def test_uia_transport_sends_neutral_envelope(self, _sleep):
        backend = FakeWxSender(slots=6)
        transport = UIATransport(backend, ["demo-contact"], 10)
        result = transport.send(
            ReplyEnvelope(
                chat_name="demo-contact",
                group_id="g1",
                parts=(
                    OutboundPart("text", "第一条"),
                    OutboundPart("text", "第二条", delay_before=0.5),
                ),
            )
        )
        self.assertTrue(result.complete)
        self.assertEqual(result.text_parts_sent, 2)
        self.assertEqual(backend.messages, [("demo-contact", "第一条"), ("demo-contact", "第二条")])
        _sleep.assert_called_once_with(0.5)

    def test_weixin4_outgoing_message_is_consumed_once(self):
        state = ChatState("联系人A")
        state.record_outgoing("机器人回复")
        self.assertTrue(state.consume_outgoing("机器人回复"))
        self.assertFalse(state.consume_outgoing("机器人回复"))

    def test_weixin4_outgoing_match_normalizes_ui_whitespace(self):
        state = ChatState("联系人A")
        state.record_outgoing("第一行\n第二行")
        self.assertTrue(state.consume_outgoing("第一行\r\n  第二行\u200b"))
        self.assertEqual(normalize_message_text("  内容\r\n内容  "), "内容 内容")

    def test_weixin4_send_rate_has_a_hard_limit(self):
        state = ChatState("联系人A")
        for _ in range(6):
            state.record_send()
        with self.assertRaises(RuntimeError):
            state.check_send_rate()

    def test_visible_chat_is_scanned_even_when_preview_does_not_change(self):
        self.assertTrue(should_scan_chat(True, "same", "same"))
        self.assertFalse(should_scan_chat(False, "same", "same"))
        self.assertTrue(should_scan_chat(False, "new", "old"))

    def test_weixin4_message_sequence_survives_recycled_rows(self):
        previous = [("text", "a"), ("text", "b"), ("text", "c")]
        current = [("text", "b"), ("text", "c"), ("text", "d")]
        self.assertEqual(appended_entries(previous, current), [("text", "d")])

    def test_weixin4_message_sequence_accepts_repeated_text(self):
        previous = [("text", "hi")]
        current = [("text", "hi"), ("text", "hi")]
        self.assertEqual(appended_entries(previous, current), [("text", "hi")])

    def test_weixin4_unrelated_viewport_resets_without_replaying(self):
        previous = [("text", "old")]
        current = [("text", "new")]
        self.assertEqual(appended_entries(previous, current), [])

    def test_terminal_stop_commands(self):
        self.assertTrue(is_stop_command(" stop\n"))
        self.assertTrue(is_stop_command("/quit"))
        self.assertFalse(is_stop_command("status"))

    @patch("bot_core.weixin4_client.uia.Click")
    def test_weixin4_click_uses_separate_coordinates(self, click):
        Weixin4Client._click(FakeControl())
        click.assert_called_once_with(20, 40, waitTime=0.1)

    @patch("bot_core.weixin4_client.time.sleep")
    def test_weixin4_activation_reacquires_changed_window_handle(self, _sleep):
        stale = FakeWindow(OSError(1400, "SetWindowPos", "Invalid window handle"))
        fresh = FakeWindow()
        client = object.__new__(Weixin4Client)
        client.window = stale

        with patch.object(Weixin4Client, "_valid_main_window", return_value=True), patch.object(
            Weixin4Client, "_find_window", return_value=fresh
        ) as find_window:
            client._activate()

        find_window.assert_called_once_with()
        self.assertIs(client.window, fresh)
        self.assertEqual(stale.activations, 1)
        self.assertEqual(fresh.activations, 1)

    @patch("wechat_bot.time.sleep")
    def test_planned_reply_sends_bounded_bubbles_and_expression(self, _sleep):
        wx = FakeWxSender(slots=6)
        reply = BotReply(
            chat_name="demo-contact",
            content="第一句。第二句。第三句。",
            bubbles=("第一句。", "第二句。", "第三句。"),
            delays=(0.7, 1.1),
            expression_path=".\\emoji\\happy.png",
            group_id="group-test",
        )
        send_reply(wx, reply, max_chars=100)
        self.assertEqual([item[1] for item in wx.messages], list(reply.bubbles))
        self.assertEqual(wx.files, [("demo-contact", reply.expression_path)])
        self.assertEqual(_sleep.call_count, 3)

    @patch("wechat_bot.time.sleep")
    def test_reply_collapses_when_send_rate_budget_is_low(self, _sleep):
        wx = FakeWxSender(slots=1)
        reply = BotReply(
            chat_name="demo-contact",
            content="第一句。第二句。",
            bubbles=("第一句。", "第二句。"),
            delays=(1.0,),
            expression_path=".\\emoji\\happy.png",
            group_id="group-low-budget",
        )
        send_reply(wx, reply, max_chars=100)
        self.assertEqual(wx.messages, [("demo-contact", reply.content)])
        self.assertEqual(wx.files, [])

    @patch("bot_core.weixin4_client.time.sleep")
    @patch("bot_core.weixin4_client.SetClipboardFiles")
    def test_weixin4_send_files_uses_clipboard_and_marks_sequence(self, clipboard, _sleep):
        with tempfile.TemporaryDirectory() as temp_dir:
            image_path = Path(temp_dir) / "happy.png"
            image_path.write_bytes(b"not-a-real-image-needed-for-clipboard-test")
            client = object.__new__(Weixin4Client)
            state = ChatState("demo-contact")
            client.listen = {"demo-contact": state}
            client._open_chat = lambda who: None
            chat_input = FakeInput()
            client._chat_input = lambda: chat_input
            sequences = iter(
                [
                    [],
                    [("mmui::ChatImageItemView", "[图片]")],
                ]
            )
            client._message_sequence = lambda: next(sequences)

            result = client.SendFiles(str(image_path), who="demo-contact")

            self.assertTrue(result)
            clipboard.assert_called_once_with([str(image_path.resolve())])
            self.assertIn(("{Ctrl}v", 0.2), chat_input.keys)
            self.assertIn(("{Enter}", 0.1), chat_input.keys)
            self.assertEqual(state.available_send_slots(), 5)


if __name__ == "__main__":
    unittest.main()
