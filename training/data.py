"""Read SFT rows, isolate scenes, and mask everything except the current answer."""
import json
import random

from configs import ROLE_ANCHOR


def load_rows(path):
    rows = []
    with path.open(encoding="utf-8-sig") as src:
        for i, line in enumerate(src, 1):
            if not line.strip():
                continue
            try:
                obj = json.loads(line)
                fields = ("instruction", "output", "scene_group") if "scene_group" in obj else ("instruction", "output")
                row = {k: obj[k].strip() for k in fields}
                if not all(row.values()):
                    raise ValueError("空字段")
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                raise ValueError(f"{path}:{i}: {exc}") from exc
            rows.append(row)
    return rows


def split_rows(rows, ratio, seed):
    if len(rows) < 2 or not 0 < ratio < 1:
        raise ValueError("至少需要两条数据，验证比例须在 0 和 1 之间")
    rng = random.Random(seed)
    target = max(1, min(len(rows) - 1, round(len(rows) * ratio)))
    if not any("scene_group" in r for r in rows):
        pool = list(rows)
        rng.shuffle(pool)
        return pool[target:], pool[:target]
    if not all(r.get("scene_group") for r in rows):
        raise ValueError("数据中的场景分组不完整")
    sizes = {}
    for r in rows:
        key = r["scene_group"]
        sizes[key] = sizes.get(key, 0) + 1
    keys = list(sizes)
    if len(keys) < 2:
        raise ValueError("场景组不足两组")
    rng.shuffle(keys)
    held = set()
    count = 0
    for key in keys[:-1]:
        held.add(key)
        count += sizes[key]
        if count >= target:
            break
    return ([r for r in rows if r["scene_group"] not in held],
            [r for r in rows if r["scene_group"] in held])


def build_prompt(instruction):
    return f"### Instruction:\n{ROLE_ANCHOR}\n\n{instruction.strip()}\n\n### Response (月下):\n"


def encode_rows(rows, tokenizer, limit):
    if tokenizer.eos_token_id is None:
        raise ValueError("Tokenizer 缺少 EOS")
    result = []
    for row in rows:
        prefix = tokenizer(build_prompt(row["instruction"]))["input_ids"]
        answer = tokenizer(row["output"], add_special_tokens=False)["input_ids"]
        if not answer:
            raise ValueError(f"空监督目标: {row['instruction'][:60]}")
        ids = prefix + answer + [tokenizer.eos_token_id]
        if len(ids) > limit:
            raise ValueError(f"样本为 {len(ids)} tokens，超过 {limit}，未静默截断: {row['instruction'][:60]}")
        result.append({"input_ids": ids, "attention_mask": [1] * len(ids),
                       "labels": [-100] * len(prefix) + answer + [tokenizer.eos_token_id]})
    return result
