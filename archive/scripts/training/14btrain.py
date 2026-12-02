import gc
import inspect
import json
import os
import random
from pathlib import Path

try:
    import torch
    from torch.utils.data import Dataset
except ModuleNotFoundError as exc:
    raise SystemExit(
        "缺少 PyTorch。请在当前环境安装 torch 后再运行训练脚本。"
    ) from exc

try:
    from peft import LoraConfig, TaskType, get_peft_model, prepare_model_for_kbit_training
except ModuleNotFoundError as exc:
    raise SystemExit(
        "缺少 peft。请在当前 (video_ocr) 环境运行：\n"
        "python -m pip install -U peft transformers accelerate safetensors"
    ) from exc

try:
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
        DataCollatorForSeq2Seq,
        Trainer,
        TrainingArguments,
    )
except ModuleNotFoundError as exc:
    raise SystemExit(
        "缺少 transformers。请在当前 (video_ocr) 环境运行：\n"
        "python -m pip install -U transformers accelerate safetensors"
    ) from exc


# ================= 配置区域 =================
# 可用环境变量覆盖，方便以后直接复用：
#   $env:MOON_SFT_DATA="moon_training_build/moon_sft_train_v12.jsonl"
#   $env:MOON_OUTPUT_DIR="./moon_lunar_vow_14b_sft_adapter_v12"
MODEL_PATH = os.environ.get("MOON_BASE_MODEL", "models/base/Qwen-14B")
DATA_FILE = os.environ.get(
    "MOON_SFT_DATA",
    "moon_training_build/moon_sft_train_v12.jsonl",
)
OUTPUT_DIR = os.environ.get("MOON_OUTPUT_DIR", "./moon_lunar_vow_14b_sft_adapter_v12")

MAX_SEQ_LENGTH = int(os.environ.get("MOON_MAX_SEQ_LENGTH", "1024"))
VALIDATION_RATIO = float(os.environ.get("MOON_VALIDATION_RATIO", "0.08"))
SEED = int(os.environ.get("MOON_SEED", "42"))

# 这条锚点要和 inference.py 保持一致。它短，不会压过数据本身。
ROLE_ANCHOR = (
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

LORA_R = int(os.environ.get("MOON_LORA_R", "32"))
LORA_ALPHA = int(os.environ.get("MOON_LORA_ALPHA", "64"))
LORA_DROPOUT = float(os.environ.get("MOON_LORA_DROPOUT", "0.05"))
LEARNING_RATE = float(os.environ.get("MOON_LR", "3e-5"))
NUM_EPOCHS = float(os.environ.get("MOON_EPOCHS", "4"))
PER_DEVICE_BATCH = int(os.environ.get("MOON_BATCH", "4"))
GRAD_ACCUM = int(os.environ.get("MOON_GRAD_ACCUM", "4"))
# ===========================================


def set_seed(seed: int) -> None:
    random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def supports_training_arg(name: str) -> bool:
    return name in inspect.signature(TrainingArguments.__init__).parameters


def build_training_args(**kwargs) -> TrainingArguments:
    # transformers 版本里 evaluation_strategy / eval_strategy 名称不同，这里自动兼容。
    if supports_training_arg("eval_strategy"):
        kwargs["eval_strategy"] = "epoch"
    elif supports_training_arg("evaluation_strategy"):
        kwargs["evaluation_strategy"] = "epoch"
    else:
        print("⚠️ 当前 transformers 的 TrainingArguments 不支持 eval_strategy/evaluation_strategy，跳过验证策略参数。")

    if supports_training_arg("gradient_checkpointing_kwargs"):
        kwargs["gradient_checkpointing_kwargs"] = {"use_reentrant": False}

    signature = inspect.signature(TrainingArguments.__init__)
    has_var_kwargs = any(
        p.kind == inspect.Parameter.VAR_KEYWORD
        for p in signature.parameters.values()
    )
    if not has_var_kwargs:
        supported = set(signature.parameters)
        ignored = sorted(k for k in kwargs if k not in supported)
        for key in ignored:
            kwargs.pop(key)
        if ignored:
            print(f"⚠️ 当前 transformers 版本不支持这些 TrainingArguments 参数，已自动跳过: {', '.join(ignored)}")

    return TrainingArguments(**kwargs)


def build_prompt(instruction: str) -> str:
    instruction = (instruction or "").strip()
    return f"### Instruction:\n{ROLE_ANCHOR}\n\n{instruction}\n\n### Response (月下):\n"


def load_jsonl_rows(path: Path) -> list[dict]:
    rows = []
    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"JSONL 解析失败: {path}:{line_no}: {exc}") from exc
            instruction = (obj.get("instruction") or "").strip()
            output = (obj.get("output") or "").strip()
            if instruction and output:
                row = {"instruction": instruction, "output": output}
                if obj.get("scene_group"):
                    row["scene_group"] = obj["scene_group"]
                rows.append(row)
    return rows


def train_eval_split(rows: list[dict], test_ratio: float, seed: int) -> tuple[list[dict], list[dict]]:
    rows = list(rows)
    rng = random.Random(seed)
    if any("scene_group" in row for row in rows):
        if not all(row.get("scene_group") for row in rows):
            raise ValueError("场景分组不完整，不能安全切分多轮前缀。")
        groups = {}
        for row in rows:
            groups.setdefault(row["scene_group"], []).append(row)
        keys = list(groups)
        if len(keys) < 2 or not 0 < test_ratio < 1:
            raise ValueError("按场景拆分需要至少两组，验证比例须在 0 与 1 之间。")
        rng.shuffle(keys)
        target = max(1, round(len(rows) * test_ratio))
        val_keys = set()
        count = 0
        for key in keys[:-1]:
            val_keys.add(key)
            count += len(groups[key])
            if count >= target:
                break
        train = [r for r in rows if r["scene_group"] not in val_keys]
        val = [r for r in rows if r["scene_group"] in val_keys]
        return train, val
    rng.shuffle(rows)
    eval_size = max(1, int(round(len(rows) * test_ratio)))
    eval_rows = rows[:eval_size]
    train_rows = rows[eval_size:]
    return train_rows, eval_rows


class MoonSFTDataset(Dataset):
    def __init__(self, rows, tokenizer, max_seq_length: int):
        self.items = []
        eos = tokenizer.eos_token or ""

        for row in rows:
            prompt = build_prompt(row["instruction"])
            full = prompt + row["output"].strip() + eos

            tok_prompt = tokenizer(
                prompt,
                truncation=True,
                max_length=max_seq_length,
                padding=False,
            )
            tok_full = tokenizer(
                full,
                truncation=True,
                max_length=max_seq_length,
                padding=False,
            )

            input_ids = tok_full["input_ids"]
            labels = input_ids.copy()
            prompt_len = min(len(tok_prompt["input_ids"]), len(labels))
            labels[:prompt_len] = [-100] * prompt_len

            if any(label != -100 for label in labels):
                self.items.append({
                    "input_ids": input_ids,
                    "attention_mask": tok_full["attention_mask"],
                    "labels": labels,
                })

    def __len__(self):
        return len(self.items)

    def __getitem__(self, idx):
        return self.items[idx]


def main() -> None:
    set_seed(SEED)
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    data_path = Path(DATA_FILE)
    if not data_path.exists():
        raise FileNotFoundError(f"训练数据不存在: {data_path.resolve()}")

    print(f"CUDA Available: {torch.cuda.is_available()}")
    if torch.cuda.is_available():
        print(f"Device: {torch.cuda.get_device_name(0)}")

    bf16_supported = getattr(torch.cuda, "is_bf16_supported", lambda: False)
    use_bf16 = torch.cuda.is_available() and bf16_supported()
    compute_dtype = torch.bfloat16 if use_bf16 else torch.float16
    print(f"Compute dtype: {compute_dtype}")
    print(f"Data file: {data_path}")
    print(f"Output dir: {OUTPUT_DIR}")

    tokenizer = AutoTokenizer.from_pretrained(
        MODEL_PATH,
        local_files_only=True,
        trust_remote_code=True,
    )
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"

    bnb_config = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_use_double_quant=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=compute_dtype,
    )

    print("\n--- 正在加载 14B 基座 ---")
    base_model = AutoModelForCausalLM.from_pretrained(
        MODEL_PATH,
        quantization_config=bnb_config,
        device_map="auto",
        attn_implementation="sdpa",
        local_files_only=True,
        trust_remote_code=True,
    )
    base_model = prepare_model_for_kbit_training(base_model)
    base_model.config.use_cache = False
    base_model.enable_input_require_grads()

    lora_config = LoraConfig(
        r=LORA_R,
        lora_alpha=LORA_ALPHA,
        target_modules=[
            "q_proj",
            "k_proj",
            "v_proj",
            "o_proj",
            "gate_proj",
            "up_proj",
            "down_proj",
        ],
        lora_dropout=LORA_DROPOUT,
        bias="none",
        task_type=TaskType.CAUSAL_LM,
    )

    model = get_peft_model(base_model, lora_config)
    model.print_trainable_parameters()

    print(f"\n--- 加载数据: {data_path} ---")
    rows = load_jsonl_rows(data_path)
    train_rows, eval_rows = train_eval_split(rows, VALIDATION_RATIO, SEED)
    print(f"Raw rows: {len(rows)}; Train rows: {len(train_rows)}; Eval rows: {len(eval_rows)}")
    train_dataset = MoonSFTDataset(train_rows, tokenizer, MAX_SEQ_LENGTH)
    eval_dataset = MoonSFTDataset(eval_rows, tokenizer, MAX_SEQ_LENGTH)
    print(f"Tokenized train rows: {len(train_dataset)}; Tokenized eval rows: {len(eval_dataset)}")

    training_kwargs = dict(
        output_dir=OUTPUT_DIR,
        num_train_epochs=NUM_EPOCHS,
        per_device_train_batch_size=PER_DEVICE_BATCH,
        per_device_eval_batch_size=PER_DEVICE_BATCH,
        gradient_accumulation_steps=GRAD_ACCUM,
        gradient_checkpointing=True,
        learning_rate=LEARNING_RATE,
        lr_scheduler_type="cosine",
        warmup_ratio=0.05,
        logging_steps=10,
        save_strategy="epoch",
        save_total_limit=3,
        load_best_model_at_end=True,
        metric_for_best_model="eval_loss",
        greater_is_better=False,
        optim="paged_adamw_32bit",
        bf16=use_bf16,
        fp16=not use_bf16,
        tf32=True,
        group_by_length=False,
        dataloader_num_workers=0,
        dataloader_pin_memory=False,
        remove_unused_columns=False,
        weight_decay=0.0,
        max_grad_norm=0.3,
        report_to="none",
        seed=SEED,
        data_seed=SEED,
    )
    training_args = build_training_args(**training_kwargs)

    trainer = Trainer(
        model=model,
        args=training_args,
        train_dataset=train_dataset,
        eval_dataset=eval_dataset,
        data_collator=DataCollatorForSeq2Seq(
            tokenizer=tokenizer,
            padding=True,
            pad_to_multiple_of=8,
        ),
    )

    config_dump = {
        "model_path": MODEL_PATH,
        "data_file": str(data_path),
        "output_dir": OUTPUT_DIR,
        "max_seq_length": MAX_SEQ_LENGTH,
        "validation_ratio": VALIDATION_RATIO,
        "validation_split": "scene_group" if rows and "scene_group" in rows[0] else "row",
        "role_anchor": ROLE_ANCHOR,
        "lora": {
            "r": LORA_R,
            "alpha": LORA_ALPHA,
            "dropout": LORA_DROPOUT,
        },
        "training": {
            "learning_rate": LEARNING_RATE,
            "num_epochs": NUM_EPOCHS,
            "per_device_batch": PER_DEVICE_BATCH,
            "gradient_accumulation": GRAD_ACCUM,
            "effective_batch": PER_DEVICE_BATCH * GRAD_ACCUM,
            "seed": SEED,
        },
    }
    Path(OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
    (Path(OUTPUT_DIR) / "moon_training_config.json").write_text(
        json.dumps(config_dump, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print("\n--- 开始月下誓约 SFT 训练 ---")
    print("只训练月下的当前回复。验证拆分方式：", config_dump["validation_split"])
    trainer.train()

    print(f"\n✅ 训练完成，保存最佳 Adapter 到: {OUTPUT_DIR}")
    trainer.save_model(OUTPUT_DIR)
    tokenizer.save_pretrained(OUTPUT_DIR)


if __name__ == "__main__":
    main()
