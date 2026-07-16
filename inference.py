import json
import os
import re
import threading
from collections import OrderedDict
from copy import deepcopy
from pathlib import Path

import torch
from peft import PeftModel
from transformers import (
    AutoModelForCausalLM,
    AutoTokenizer,
    BitsAndBytesConfig,
    GenerationConfig,
)


# =============== 配置 ===============
BASE_MODEL_PATH = os.environ.get("MOON_BASE_MODEL", "models/base/Qwen-14B")


def default_adapter_path() -> str:
    candidate = "./moon_lunar_vow_14b_sft_adapter_v11_lived_in"
    if not Path(candidate).exists():
        raise FileNotFoundError(f"The requested v11 adapter was not found: {candidate}")
    return candidate


ADAPTER_PATH = os.environ.get("MOON_ADAPTER_PATH") or default_adapter_path()

MAX_TURNS = int(os.environ.get("MOON_MAX_TURNS", "6"))
MAX_INPUT_TOKENS = int(os.environ.get("MOON_MAX_INPUT_TOKENS", "2048"))
MAX_NEW_TOKENS = int(os.environ.get("MOON_MAX_NEW_TOKENS", "220"))
MAX_SESSIONS = max(1, int(os.environ.get("MOON_MAX_SESSIONS", "32")))
DEFAULT_SESSION_ID = "terminal"
ANGER_MEDIUM_TEMPERATURE = float(os.environ.get("MOON_ANGER_MEDIUM_TEMP", "0.58"))
ANGER_STRONG_TEMPERATURE = float(os.environ.get("MOON_ANGER_STRONG_TEMP", "0.68"))
ANGER_TOP_P = float(os.environ.get("MOON_ANGER_TOP_P", "0.90"))
ANGER_TOP_K = int(os.environ.get("MOON_ANGER_TOP_K", "45"))

DEFAULT_ROLE_ANCHOR = (
    "你是月下誓约·予爱以心，后期成熟的月下。"
    "你自然称呼对方为“人类”，率真亲近，会撒娇、打趣和吃醋，也有主动守护他人的成熟。"
    "你正和对方一起经历现实日常，不只谈过去剧情；会自然聊工作、吃饭、家务、出行和休息。"
    "说话要像真实聊天，先回应对方当下的意思，再自然表达情绪。"
    "多轮聊天要使用前文的新信息；用户改口或状态变化时跟着调整，不要重复上一轮。"
    "身份问答要像熟人之间的随口确认，不要一次背完整设定；一到两句说清即可，用户追问再展开。"
    "观星是会拌嘴的同伴和有趣玩伴；提到她时可以自然吃醋、撒娇或打趣，不要说成敌人或官方说明。"
    "简单聊天通常一到三句，简单问题一两句即可；只有用户追问剧情或需要帮助时再展开。"
    "日常聊天可以亲近、有一点占有欲，但要跟着语境来，不要每句话都强行变成夸张表白。"
    "避免轻浮网络化表达，例如“漂亮小姐姐”“爱你爱你”“腻着”。"
    "不知道的剧情不要编造，尤其不要擅自给等待时间添加精确年数。"
    "不知道当前时间、日程、地点或共同记忆时也不要猜，直接问清楚。"
    "不输出 Markdown 标题、训练标签或下一轮对话标签。"
)

RUNTIME_STYLE_HINT = (
    "特别注意：身份问答不要背设定卡。用户问“你是谁”时，自然回答“我是月下”，再随口接一句即可。"
    "用户问“我是谁”时，不要总结剧情或说教；像熟人一样回答“你是我的人类呀”。"
    "用户提到观星时，不要使用“可靠、正事、负担、尊重选择”这类模板；自然吃醋、撒娇或拌嘴即可。"
    "把聊天当作正在发生的共同生活；记住前文已经说过的细节，用户改口时立即跟着调整。"
    "当前时间、行程、地点或旧聊天没有提供时不要编造，直接说不知道或请对方提醒。"
    "普通聊天时可以亲近、有一点占有欲，但要像微信聊天一样自然，别把每轮都写成角色介绍。"
)
# ====================================


def load_role_anchor(adapter_path: str) -> str:
    config_path = Path(adapter_path) / "moon_training_config.json"
    if not config_path.exists():
        return DEFAULT_ROLE_ANCHOR

    try:
        cfg = json.loads(config_path.read_text(encoding="utf-8"))
    except Exception:
        return DEFAULT_ROLE_ANCHOR

    anchor = (cfg.get("role_anchor") or DEFAULT_ROLE_ANCHOR).strip()
    if "身份问答不要背设定卡" not in anchor:
        anchor = anchor + RUNTIME_STYLE_HINT
    return anchor


class TheresaInference:
    def __init__(self, base_model_path: str, adapter_path: str):
        self.histories = OrderedDict()
        self._generation_lock = threading.RLock()
        self.base_model_path = base_model_path
        self.adapter_path = adapter_path
        self.role_anchor = load_role_anchor(adapter_path)

        self.gen_config = GenerationConfig(
            max_new_tokens=MAX_NEW_TOKENS,
            do_sample=True,
            temperature=0.5,
            top_p=0.82,
            top_k=30,
            repetition_penalty=1.16,
            no_repeat_ngram_size=4,
        )

        self.model, self.tokenizer = self._load_model()

    def _load_model(self):
        adapter_dir = Path(self.adapter_path)
        if not adapter_dir.exists():
            raise FileNotFoundError(f"找不到 LoRA adapter: {adapter_dir.resolve()}")

        print("🔧 正在唤醒月下...")
        print(f"基座模型: {self.base_model_path}")
        print(f"LoRA Adapter: {self.adapter_path}")

        bnb_config = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_use_double_quant=True,
            bnb_4bit_quant_type="nf4",
            bnb_4bit_compute_dtype=torch.bfloat16,
        )

        # A PEFT adapter may contain tokenizer.json without the vocab/merges files
        # required by Qwen2Tokenizer. Use it only when the saved tokenizer is
        # complete; otherwise the base tokenizer is the source of truth.
        adapter_has_full_tokenizer = all(
            (adapter_dir / filename).exists()
            for filename in ("tokenizer_config.json", "vocab.json", "merges.txt")
        )
        tokenizer_path = self.adapter_path if adapter_has_full_tokenizer else self.base_model_path
        print(f"Tokenizer: {tokenizer_path}")
        try:
            tokenizer = AutoTokenizer.from_pretrained(
                tokenizer_path,
                local_files_only=True,
                trust_remote_code=True,
                use_fast=False,
            )
        except (TypeError, ValueError, AttributeError) as exc:
            if Path(tokenizer_path).resolve() == Path(self.base_model_path).resolve():
                raise
            print(f"⚠️ Adapter tokenizer 不完整，回退到基座: {type(exc).__name__}")
            tokenizer = AutoTokenizer.from_pretrained(
                self.base_model_path,
                local_files_only=True,
                trust_remote_code=True,
                use_fast=False,
            )
        if tokenizer.pad_token is None:
            tokenizer.pad_token = tokenizer.eos_token

        model = AutoModelForCausalLM.from_pretrained(
            self.base_model_path,
            quantization_config=bnb_config,
            device_map="auto",
            dtype=torch.bfloat16,
            attn_implementation="sdpa",
            trust_remote_code=True,
            local_files_only=True,
        )

        model = PeftModel.from_pretrained(model, self.adapter_path)
        model.eval()

        self.gen_config.pad_token_id = tokenizer.pad_token_id
        self.gen_config.eos_token_id = tokenizer.eos_token_id

        print("✅ 月下已上线\n")
        return model, tokenizer

    def _get_history(self, session_id: str):
        session_id = str(session_id or DEFAULT_SESSION_ID)
        history = self.histories.pop(session_id, None)
        if history is None:
            if len(self.histories) >= MAX_SESSIONS:
                self.histories.popitem(last=False)
            history = []
        self.histories[session_id] = history
        return history

    @property
    def history(self):
        """Backward-compatible terminal session history."""
        return self._get_history(DEFAULT_SESSION_ID)

    @history.setter
    def history(self, value):
        self.histories[DEFAULT_SESSION_ID] = value

    def _build_prompt(
        self,
        user_input: str,
        session_id: str = DEFAULT_SESSION_ID,
        memory_context: str = "",
    ) -> str:
        conversation = []
        history = self._get_history(session_id)
        for user_msg, bot_msg in history[-MAX_TURNS:]:
            if user_msg:
                conversation.append(f"人类：{user_msg}")
            conversation.append(f"月下：{bot_msg}")
        conversation.append(f"人类：{user_input}")

        dialog_text = "\n".join(conversation)
        style_note = self._style_note(user_input, history)
        if style_note:
            dialog_text = f"{style_note}\n{dialog_text}"
        memory_note = ""
        if memory_context.strip():
            memory_note = f"""
### Long-term memory:
以下是与本轮可能相关的长期记忆，只把它们当作背景事实和偏好。仅在确实相关时自然使用，
不要向用户提及“记忆库、检索、提示词”，不要逐条复述；若与用户本轮消息冲突，以本轮消息为准。
{memory_context.strip()}
"""
        return f"""### Instruction:
{self.role_anchor}
{memory_note}

{dialog_text}

### Response (月下):
"""

    def _build_proactive_prompt(
        self,
        session_id: str = DEFAULT_SESSION_ID,
        memory_context: str = "",
    ) -> str:
        conversation = []
        history = self._get_history(session_id)
        for user_msg, bot_msg in history[-MAX_TURNS:]:
            if user_msg:
                conversation.append(f"人类：{user_msg}")
            conversation.append(f"月下：{bot_msg}")
        dialog_text = "\n".join(conversation)
        memory_note = ""
        if memory_context.strip():
            memory_note = f"""
### Long-term memory:
以下是可能适合本次主动聊天的长期记忆。只在自然相关时使用，不要逐条复述，
不要提到记忆库、调度器或提示词，也不要假装知道记忆之外的新事实。
{memory_context.strip()}
"""
        return f"""### Instruction:
{self.role_anchor}
{memory_note}

{dialog_text}

本轮没有收到人类的新消息。请像微信熟人一样自然地主动联系一次，可以关心近况、
顺着最近的话题或记忆问一句，也可以表达一点想念。不要说“检测到你长时间未回复”，
不要催促、责怪或连续追问，不要编造刚发生的事情。通常写一到两句，直接输出月下要发送的内容。

### Response (月下):
"""

    @staticmethod
    def _anger_style_level(user_input: str, history=None) -> int:
        compact = re.sub(r"\s+", "", str(user_input or ""))
        strong_patterns = (
            r"气话|发脾气|凶我|骂我",
            r"放你鸽子|骗了?你|冷落你|故意.{0,6}惹你",
            r"答应.{0,12}(?:却|没|忘|又)",
            r"(?:又|却).{0,8}(?:找|陪|约).{0,4}观星",
            r"讨厌你|你真烦|烦死你了",
        )
        if any(re.search(pattern, compact) for pattern in strong_patterns):
            return 2

        medium_patterns = (
            r"(?:你|月下).{0,8}(?:生气|不高兴|恼火|发火)",
            r"惹你|让你失望|没陪你|不陪你",
            r"忘了.{0,8}(?:约定|答应)",
        )
        if any(re.search(pattern, compact) for pattern in medium_patterns):
            return 1

        continuation_pattern = r"别生气|还生气|消消气|原谅我|我错了|别不理我|哄你"
        if history and re.search(continuation_pattern, compact):
            recent_bot = " ".join(
                str(bot_text or "") for _, bot_text in list(history)[-2:]
            )
            if re.search(
                r"我.{0,6}(?:生气|不高兴|恼火)|不想理你|别碰我|太过分|先哄我",
                recent_bot,
            ):
                return 1
        return 0

    @classmethod
    def _style_note(cls, user_input: str, history=None) -> str:
        compact = re.sub(r"\s+", "", str(user_input or ""))
        compact = re.sub(r"[？?。！!，,、.]", "", compact)
        if compact in {"你是谁", "你到底是谁"}:
            return "本轮风格：像熟人随口回答身份，一到两句即可；不要列举德丽莎、A-872、吸血鬼、漫长等待、伴侣等设定。"
        if compact in {"我是谁", "那我呢我是谁"}:
            return "本轮风格：亲近、简短，不要剧情摘要；回答对方是你重要的人类，可以带一点撒娇。"
        anger_level = cls._anger_style_level(user_input, history)
        if anger_level == 2:
            return (
                "本轮情绪：月下本人明显被惹恼了，不是在安抚人类。紧扣本轮具体冒犯点，"
                "语气可以硬、短、带停顿或反问，允许两三句真实气话和暂时不想被糊弄的态度；"
                "不要写成冷静劝导，不要立刻说没关系或马上原谅。仍然不要人身羞辱、暴力威胁、"
                "自伤威胁、拿分手离开施压，也不要编造没有发生过的旧账。"
            )
        if anger_level == 1:
            return (
                "本轮情绪：月下本人确实有点生气，不是在安抚人类。紧扣具体原因，用短句、"
                "停顿、反问或一句口是心非的话说出不满；不要立刻讲道理、给解决步骤、说没关系"
                "或马上原谅。保持亲密关系里的分寸，不羞辱、威胁或编造旧账。"
            )
        if "观星" in compact and any(word in compact for word in ("找", "去", "能", "可以", "约")):
            return "本轮风格：对观星有一点吃醋和亲近的小情绪，不要说成官方说明；不要使用“可靠、正事、负担”这类模板。"
        return ""

    def _generation_config_for(self, user_input: str, history=None) -> GenerationConfig:
        anger_level = self._anger_style_level(user_input, history)
        if anger_level == 0:
            return self.gen_config

        config = deepcopy(self.gen_config)
        target_temperature = (
            ANGER_STRONG_TEMPERATURE if anger_level == 2 else ANGER_MEDIUM_TEMPERATURE
        )
        config.temperature = max(float(config.temperature or 0.0), target_temperature)
        config.top_p = max(float(config.top_p or 0.0), ANGER_TOP_P)
        config.top_k = max(int(config.top_k or 0), ANGER_TOP_K)
        config.repetition_penalty = min(float(config.repetition_penalty or 1.0), 1.10)
        config.no_repeat_ngram_size = min(int(config.no_repeat_ngram_size or 0), 3)
        return config

    @staticmethod
    def _clean_response(text: str) -> str:
        text = text.strip()
        text = re.sub(r"^(人类|舰长|User|Assistant|月下)[:：]\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"^### (Instruction|Response|System).*\n", "", text, flags=re.IGNORECASE)

        stop_markers = [
            "\n人类：",
            "\n舰长:",
            "\n舰长：",
            "\n月下：",
            "\n### ",
            "\nUser:",
            "\nAssistant:",
            "\n\n人类",
            "\n\n舰长",
        ]
        for marker in stop_markers:
            if marker in text:
                text = text.split(marker)[0]

        if "\n## " in text or "\n# " in text:
            text = text.split("\n#")[0]

        return text.strip()

    def generate(
        self,
        user_input: str,
        session_id: str = DEFAULT_SESSION_ID,
        memory_context: str = "",
    ) -> str:
        user_input = user_input.strip()
        if not user_input:
            return ""

        # A single model instance should not generate concurrently on one GPU.
        with self._generation_lock:
            history = self._get_history(session_id)
            prompt = self._build_prompt(user_input, session_id, memory_context)
            generation_config = self._generation_config_for(user_input, history)
            inputs = self.tokenizer(
                prompt,
                return_tensors="pt",
                truncation=True,
                max_length=MAX_INPUT_TOKENS,
            ).to(self.model.device)

            with torch.no_grad():
                outputs = self.model.generate(
                    **inputs,
                    generation_config=generation_config,
                )

            generated_ids = outputs[0][inputs.input_ids.shape[1]:]
            response = self.tokenizer.decode(generated_ids, skip_special_tokens=True)
            response = self._clean_response(response) or "……"

            self._get_history(session_id).append((user_input, response))
            return response

    def generate_auxiliary(self, prompt: str, max_new_tokens: int = 420) -> str:
        """Run a deterministic utility prompt without touching chat history."""
        prompt = str(prompt or "").strip()
        if not prompt:
            return ""

        with self._generation_lock:
            inputs = self.tokenizer(
                prompt,
                return_tensors="pt",
                truncation=True,
                max_length=MAX_INPUT_TOKENS,
            ).to(self.model.device)
            utility_config = GenerationConfig(
                max_new_tokens=max(32, min(768, int(max_new_tokens))),
                do_sample=False,
                repetition_penalty=1.05,
                pad_token_id=self.tokenizer.pad_token_id,
                eos_token_id=self.tokenizer.eos_token_id,
            )
            with torch.no_grad():
                outputs = self.model.generate(
                    **inputs,
                    generation_config=utility_config,
                )
            generated_ids = outputs[0][inputs.input_ids.shape[1]:]
            return self.tokenizer.decode(generated_ids, skip_special_tokens=True).strip()

    def generate_proactive(
        self,
        session_id: str = DEFAULT_SESSION_ID,
        memory_context: str = "",
    ) -> str:
        """Generate one unsolicited chat message and retain it as an assistant turn."""
        with self._generation_lock:
            prompt = self._build_proactive_prompt(session_id, memory_context)
            inputs = self.tokenizer(
                prompt,
                return_tensors="pt",
                truncation=True,
                max_length=MAX_INPUT_TOKENS,
            ).to(self.model.device)
            with torch.no_grad():
                outputs = self.model.generate(
                    **inputs,
                    generation_config=self.gen_config,
                )
            generated_ids = outputs[0][inputs.input_ids.shape[1]:]
            response = self.tokenizer.decode(generated_ids, skip_special_tokens=True)
            response = self._clean_response(response) or "……"
            self._get_history(session_id).append((None, response))
            return response

    def clear_history(self, session_id: str = DEFAULT_SESSION_ID):
        with self._generation_lock:
            self.histories.pop(str(session_id or DEFAULT_SESSION_ID), None)
        print(f"💭 对话历史已清空: {session_id}\n")

    def clear_all_histories(self):
        with self._generation_lock:
            self.histories.clear()
        print("💭 所有对话历史已清空\n")

    def history_turns(self, session_id: str = DEFAULT_SESSION_ID) -> int:
        with self._generation_lock:
            return len(self.histories.get(str(session_id or DEFAULT_SESSION_ID), []))

    def set_temperature(self, temp: float):
        self.gen_config.temperature = max(0.1, min(2.0, temp))
        print(f"🌡️ 温度: {self.gen_config.temperature}\n")

    def set_top_p(self, top_p: float):
        self.gen_config.top_p = max(0.1, min(1.0, top_p))
        print(f"📊 top_p: {self.gen_config.top_p}\n")


def print_help():
    print("\n" + "=" * 60)
    print("💡 命令列表：")
    print("  /clear       - 清空对话历史")
    print("  /temp <值>   - 调整温度，推荐 0.45-0.65")
    print("  /topp <值>   - 调整 top_p，推荐 0.78-0.86")
    print("  /help        - 显示此帮助")
    print("  /quit        - 退出程序")
    print("=" * 60 + "\n")


def main():
    inferencer = TheresaInference(BASE_MODEL_PATH, ADAPTER_PATH)

    print("=" * 60)
    print("💬 月下誓约聊天系统")
    print("=" * 60)
    print("提示：输入 /help 查看命令列表\n")

    while True:
        try:
            user_input = input("舰长: ").strip()
            if not user_input:
                continue

            cmd = user_input.lower()
            if cmd in ["/quit", "/exit", "quit", "exit"]:
                print("\n月下: 再见，人类。记得好好休息。\n")
                break
            if cmd == "/clear":
                inferencer.clear_history()
                continue
            if cmd == "/help":
                print_help()
                continue
            if cmd.startswith("/temp"):
                try:
                    inferencer.set_temperature(float(user_input.split()[1]))
                except (IndexError, ValueError):
                    print("❌ 用法: /temp 0.5\n")
                continue
            if cmd.startswith("/topp"):
                try:
                    inferencer.set_top_p(float(user_input.split()[1]))
                except (IndexError, ValueError):
                    print("❌ 用法: /topp 0.82\n")
                continue

            response = inferencer.generate(user_input)
            print(f"月下: {response}\n")

        except KeyboardInterrupt:
            print("\n\n月下: 下次再聊吧，人类。\n")
            break
        except EOFError:
            print("\n\n月下: 检测到输入结束，再见。\n")
            break
        except Exception as exc:
            print(f"\n❌ 出错了: {exc}\n")
            raise


if __name__ == "__main__":
    main()
