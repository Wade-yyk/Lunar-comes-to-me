import hashlib
import inspect
import json
from dataclasses import asdict
from importlib.metadata import version

from configs import MODELS, ROLE_ANCHOR, ROOT
from .data import encode_rows, load_rows, split_rows


def prepare(s):
    from transformers import AutoTokenizer

    rows = load_rows(s.dataset)
    tr, va = split_rows(rows, s.validation_ratio, s.seed)
    tokenizer = AutoTokenizer.from_pretrained(str(s.model), local_files_only=True, trust_remote_code=True)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token
    tokenizer.padding_side = "right"
    train = encode_rows(tr, tokenizer, s.max_seq_length)
    valid = encode_rows(va, tokenizer, s.max_seq_length)
    split = "scene_group" if "scene_group" in rows[0] else "row"
    fingerprint = hashlib.sha256(s.dataset.read_bytes()).hexdigest()
    report = {
        "rows": len(rows), "train": len(train), "eval": len(valid), "split": split,
        "max_tokens": max(len(x["input_ids"]) for batch in (train, valid) for x in batch),
        "sha256": fingerprint,
    }
    return tokenizer, train, valid, report


def describe(s, report):
    print(f"Base: {s.model}\nData: {s.dataset}\nOutput: {s.output_dir}", flush=True)
    print(f"LoRA r={s.rank} alpha={s.alpha} lr={s.learning_rate:g} epochs={s.epochs:g} "
          f"batch={s.batch_size} x {s.grad_accum}", flush=True)
    print(json.dumps(report, ensure_ascii=False), flush=True)


def target_checkpoint(s, resume, config):
    out = s.output_dir.resolve()
    for protected in [s.model.resolve(), (ROOT / MODELS["wechat_adapter"]).resolve(), (ROOT / "archive").resolve(),
                      (ROOT / "data").resolve(), (ROOT / "configs").resolve()]:
        if out == protected or protected in out.parents or out in protected.parents:
            raise ValueError(f"输出目录与受保护目录重合: {out}")
    if out.exists() and not out.is_dir():
        raise ValueError(f"输出目标不是目录: {out}")
    if not resume:
        if out.exists() and any(out.iterdir()):
            raise ValueError(f"输出目录非空，未覆盖。请换 --output-dir，或用 train --resume 续训本次任务: {out}")
        return None
    meta = out / "moon_training_config.json"
    if not meta.is_file() or json.loads(meta.read_text(encoding="utf-8")) != config:
        raise ValueError("不能续训：找不到同一份训练配置，或数据、环境版本、参数已改变")
    dirs = sorted((p for p in out.glob("checkpoint-*") if p.name[11:].isdigit()),
                  key=lambda p: int(p.name[11:]), reverse=True)
    if not dirs or not all((dirs[0] / f).is_file() for f in
                            ("trainer_state.json", "adapter_model.safetensors", "optimizer.pt", "scheduler.pt")):
        raise ValueError("未找到完整的最新训练 checkpoint；保留现场，不自动回退")
    return str(dirs[0])


def training_arguments(s, bf16):
    from transformers import TrainingArguments

    params = inspect.signature(TrainingArguments).parameters
    eval_key = "eval_strategy" if "eval_strategy" in params else "evaluation_strategy"
    # Current transformers accepts a fraction in warmup_steps; older versions require warmup_ratio.
    warmup_key = "warmup_steps" if "float" in str(params["warmup_steps"].annotation) else "warmup_ratio"
    return TrainingArguments(
        output_dir=str(s.output_dir), num_train_epochs=s.epochs,
        per_device_train_batch_size=s.batch_size, per_device_eval_batch_size=s.batch_size,
        gradient_accumulation_steps=s.grad_accum, learning_rate=s.learning_rate,
        gradient_checkpointing=True, gradient_checkpointing_kwargs={"use_reentrant": False},
        lr_scheduler_type="cosine", optim="paged_adamw_32bit",
        save_strategy="epoch", save_total_limit=3, load_best_model_at_end=True,
        metric_for_best_model="eval_loss", greater_is_better=False, logging_steps=10,
        bf16=bf16, fp16=not bf16, tf32=bf16, dataloader_num_workers=0, dataloader_pin_memory=False,
        remove_unused_columns=False, weight_decay=0.0, max_grad_norm=0.3, report_to="none",
        seed=s.seed, data_seed=s.seed, **{eval_key: "epoch", warmup_key: 0.05},
    )


def train_model(s, resume=False):
    import torch
    from peft import LoraConfig, TaskType, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, BitsAndBytesConfig, DataCollatorForSeq2Seq, Trainer, set_seed

    if not torch.cuda.is_available():
        raise ValueError("此 QLoRA 配置需要 CUDA；只检查训练数据请用 check")
    set_seed(s.seed)
    tokenizer, train, valid, report = prepare(s)
    describe(s, report)
    bf16 = torch.cuda.is_bf16_supported()
    dtype = torch.bfloat16 if bf16 else torch.float16
    config = {
        "model_path": str(s.model), "data_file": str(s.dataset), "output_dir": str(s.output_dir),
        "max_seq_length": s.max_seq_length, "validation_ratio": s.validation_ratio,
        "validation_split": report["split"], "role_anchor": ROLE_ANCHOR, "data": report,
        "settings": {k: str(v) if k in ("model", "dataset", "output_dir") else v for k, v in asdict(s).items()},
        "lora": {"r": s.rank, "alpha": s.alpha, "dropout": s.dropout},
        "training": {"learning_rate": s.learning_rate, "num_epochs": s.epochs, "seed": s.seed,
                     "per_device_batch": s.batch_size, "gradient_accumulation": s.grad_accum,
                     "effective_batch": s.batch_size * s.grad_accum},
        "versions": {p: version(p) for p in ("torch", "transformers", "peft", "bitsandbytes", "accelerate")},
    }
    checkpoint = target_checkpoint(s, resume, config)
    args = training_arguments(s, bf16)
    quant = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_use_double_quant=True,
                               bnb_4bit_quant_type="nf4", bnb_4bit_compute_dtype=dtype)
    print(f"Loading local 4-bit base on {torch.cuda.get_device_name(0)}", flush=True)
    base = AutoModelForCausalLM.from_pretrained(
        str(s.model), quantization_config=quant, device_map={"": 0},
        attn_implementation="sdpa", local_files_only=True, trust_remote_code=True,
    )
    base = prepare_model_for_kbit_training(base, gradient_checkpointing_kwargs={"use_reentrant": False})
    base.config.use_cache = False
    adapter = LoraConfig(r=s.rank, lora_alpha=s.alpha, lora_dropout=s.dropout, bias="none",
                         target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
                         task_type=TaskType.CAUSAL_LM)
    model = get_peft_model(base, adapter)
    model.print_trainable_parameters()
    trainer = Trainer(model=model, args=args, train_dataset=train, eval_dataset=valid,
                      data_collator=DataCollatorForSeq2Seq(tokenizer=tokenizer, padding=True, pad_to_multiple_of=8))
    s.output_dir.mkdir(parents=True, exist_ok=True)
    if not resume:
        (s.output_dir / "moon_training_config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    trainer.train(resume_from_checkpoint=checkpoint)
    trainer.save_model(str(s.output_dir))
    tokenizer.save_pretrained(str(s.output_dir))
    print(f"Saved adapter: {s.output_dir}")
