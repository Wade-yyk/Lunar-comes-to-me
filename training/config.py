import json
import math
import os
from dataclasses import dataclass
from pathlib import Path

from configs import MODELS, ROOT


@dataclass(frozen=True)
class Settings:
    model: Path
    dataset: Path
    output_dir: Path
    max_seq_length: int
    validation_ratio: float
    seed: int
    rank: int
    alpha: int
    dropout: float
    learning_rate: float
    epochs: float
    batch_size: int
    grad_accum: int


ENV = {
    "model": ("MOON_BASE_MODEL", str), "dataset": ("MOON_SFT_DATA", str),
    "output_dir": ("MOON_OUTPUT_DIR", str), "max_seq_length": ("MOON_MAX_SEQ_LENGTH", int),
    "validation_ratio": ("MOON_VALIDATION_RATIO", float), "seed": ("MOON_SEED", int),
    "rank": ("MOON_LORA_R", int), "alpha": ("MOON_LORA_ALPHA", int),
    "dropout": ("MOON_LORA_DROPOUT", float), "learning_rate": ("MOON_LR", float),
    "epochs": ("MOON_EPOCHS", float), "batch_size": ("MOON_BATCH", int), "grad_accum": ("MOON_GRAD_ACCUM", int),
}


def load_settings(config=None, overrides=None):
    values = {"model": MODELS["base_model"], **json.loads((ROOT / "configs/training.json").read_text(encoding="utf-8"))}
    if config:
        values.update(json.loads(Path(config).read_text(encoding="utf-8-sig")))
    values.update({k: os.environ[name] for k, (name, _) in ENV.items() if os.environ.get(name)})
    values.update({k: v for k, v in (overrides or {}).items() if v is not None})
    extra = values.keys() - ENV.keys()
    if extra:
        raise ValueError(f"未知训练配置项: {sorted(extra)}")
    for k, (_, cast) in ENV.items():
        values[k] = cast(values[k])
    for k in ("model", "dataset", "output_dir"):
        values[k] = (ROOT / Path(values[k]).expanduser()).resolve()
    s = Settings(**values)
    for k in ("rank", "alpha", "batch_size", "grad_accum", "max_seq_length", "epochs", "learning_rate"):
        if not math.isfinite(getattr(s, k)) or getattr(s, k) <= 0:
            raise ValueError(f"{k} 必须是正数")
    if not 0 < s.validation_ratio < 1 or not 0 <= s.dropout < 1:
        raise ValueError("validation_ratio 或 dropout 超出范围")
    return s
