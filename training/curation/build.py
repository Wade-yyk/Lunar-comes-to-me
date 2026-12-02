"""Rebuild the Moon v12 release and its disposition ledger without a model."""
import hashlib
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

from configs import ROOT

VERSION = ROOT / "data/training/v12"
BUILD = VERSION / "baseline"
EDIT = VERSION / "editorial"
BASE = BUILD / "moon_sft_train_v11_lived_in_balanced.jsonl"
META = BUILD / "moon_sft_v11_lived_in_balanced_with_meta.jsonl"
RELEASE = VERSION / "train.jsonl"
SCENE_DROP = {
    3, 9, 13, 16, 22, 23, 24, 25, 29, 30, 38, 42, 44, 46, 48,
    69, 81, 82, 83, 85, 87, 88, 89, 90, 93, 95, 96, 97, 98, 99,
}
CORE_DROP = {
    9, 16, 39, 52, 54, 55, 57, 74, 79, 114, 115, 123, 124, 125, 127,
    130, 131, 134, 135, 171, 176, 182, 185, 201, 204, 208, 211, 214, 215,
    216, 222, 231, 240, 287, 289, 290, *range(244, 274),
} - {256}
RECOVERY_KEEP = {773, 775, 776, 777, 785, 790, 794, 798, 799, 801, 805,
                 810, 827, 833, 839, 841, 843, 848, 853, 854}
MEMORY_NOTES = {
    1: "txtfile/27.txt:263", 3: "录像 5160、5200", 70: "txtfile/25.txt:57",
    81: "txtfile/27.txt:150", 146: "txtfile/27.txt:263", 149: "txtfile/1.txt:270；txtfile/24.txt:770",
    150: "txtfile/1.txt:874", 151: "txtfile/萌娘百科.txt:25", 152: "txtfile/25.txt:30",
    153: "txtfile/萌娘百科.txt:33；txtfile/萌娘百科.txt:42", 155: "txtfile/24.txt:772",
    156: "txtfile/24.txt:731；txtfile/25.txt:138", 160: "txtfile/24.txt:349",
    218: "txtfile/25.txt:138", 288: "txtfile/27.txt:272；微信情况为外推",
    291: "txtfile/25.txt:138", 293: "txtfile/25.txt:138", 785: "txtfile/24.txt:770",
}


def jsonl(path):
    return [json.loads(s) for s in path.read_text(encoding="utf-8-sig").splitlines() if s.strip()]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def norm(text):
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum()) or text.strip()


def prompt(turns):
    if len(turns) == 1:
        return turns[0][0]
    parts = []
    for q, a in turns[:-1]:
        parts.extend(("人类：" + q, "月下：" + a))
    return "\n".join([*parts, "人类：" + turns[-1][0]])


def parse(row):
    lines = row["instruction"].splitlines()
    if len(lines) == 1:
        return [(lines[0], row["output"])]
    lines.append("月下：" + row["output"])
    if len(lines) % 2 or any(not s.startswith(("人类：", "月下：")[i % 2]) for i, s in enumerate(lines)):
        raise ValueError(f"Unexpected dialogue roles: {lines}")
    return [(q[3:], a[3:]) for q, a in zip(lines[::2], lines[1::2])]


def fields(line):
    a, b = line.split("|", 1)
    if not a.strip() or not b.strip():
        raise ValueError(line)
    return a.strip(), b.strip()


def sources():
    lines = (EDIT / "旧行编辑.txt").read_text(encoding="utf-8").splitlines()
    overrides = {}
    for line in lines:
        if line.strip() and not line.startswith("#"):
            key, value = fields(line)
            if key in overrides:
                raise ValueError(f"Duplicate edit: {key}")
            overrides[key] = value
    lines = (EDIT / "新对话.txt").read_text(encoding="utf-8").splitlines()
    blocks = re.split(r"\n\s*\n", "\n".join(x for x in lines if not x.startswith("#")).strip())
    scenes = {}
    for block in blocks:
        (key, refs), *pairs = [fields(x) for x in block.splitlines()]
        if key in scenes or len(pairs) < 2:
            raise ValueError(f"Invalid scene: {key}")
        scenes[key] = refs, pairs
    return overrides, scenes


def write(path, s):
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(s.encode("utf-8"))
    tmp.replace(path)


def encode(rows):
    return "".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows)


def main():
    if digest(BASE) != "fc1c9b2d4833df5f5b2d213e1b5725d2302593a83936a7683aadf4860f26e920" or digest(META) != "ef0d96aadbff4c13a6b34fa3629409f7f12cc0b1142f0ec768d7ded22f8b8307":
        raise ValueError("v11 inputs changed: review the line-number edit map before rebuilding")
    old, meta = jsonl(BASE), jsonl(META)
    if len(old) != 856 or len(meta) != len(old):
        raise ValueError("Incomplete v11 corpus")
    edits, authors = sources()
    used = set()
    scenes = {}
    for row in meta:
        if row.get("turn_index") == 4:
            idx = row["scene_index"]
            pairs = parse(row)
            new = []
            for t, (q, a) in enumerate(pairs, 1):
                k = f"S{idx}.{t}"
                if k in edits:
                    used.add(k)
                    a = edits[k]
                new.append((q, a))
            scenes[idx] = pairs, new
    if len(scenes) != 120:
        raise ValueError("Incomplete scene histories")
    holdout = [*jsonl(BUILD / "moon_v10_holdout_eval.jsonl"), *jsonl(BUILD / "moon_v11_holdout_eval.jsonl"), *jsonl(EDIT / "holdout.jsonl")]
    blocked = {norm(h["prompt"]) for h in holdout}
    ledger, candidates = [], []

    def candidate(entry, pairs, priority):
        if any(not q.strip() or not a.strip() or "\n" in q + a for q, a in pairs):
            raise ValueError(f"Invalid turn: {entry}")
        if any(norm(prompt(pairs[:i])) in blocked for i in range(1, len(pairs) + 1)):
            entry.update(action="drop", reason="与保留评测的开场或上下文重合")
            return
        group = hashlib.sha256(norm(pairs[0][0]).encode()).hexdigest()[:16]
        payload = {"instruction": prompt(pairs), "output": pairs[-1][1], "scene_group": group}
        candidates.append((priority, entry, payload))

    for i, (row, m) in enumerate(zip(old, meta), 1):
        if any(row[k] != m[k] for k in ("instruction", "output")):
            raise ValueError(f"Misaligned metadata at {i}")
        entry = {"id": f"v11:{i}", "source": m["source"], "tier": m["tier"]}
        if i in MEMORY_NOTES:
            entry["basis"] = MEMORY_NOTES[i]
        ledger.append(entry)
        if "scene_index" in m:
            idx, t = m["scene_index"], m["turn_index"]
            oldpairs, newpairs = scenes[idx]
            if parse(row) != oldpairs[:t]:
                raise ValueError(f"Old prefix mismatch: {i}")
            entry.update(scene=f"S{idx}", turn=t)
            if idx in SCENE_DROP:
                entry.update(action="drop", reason="整段退役：缩减教程、代计时或同类场景的训练比重")
                continue
            pairs = newpairs[:t]
        else:
            if str(i) not in edits and (i in CORE_DROP or i >= 772 and i not in RECOVERY_KEEP):
                entry.update(action="drop", reason="旧恢复片段不选入本版" if i >= 772 else "缩减重复措辞、未经铺垫的前提或指导口吻")
                continue
            pairs = parse(row)
            if str(i) in edits:
                used.add(str(i))
                pairs[-1] = pairs[-1][0], edits[str(i)]
        changed = prompt(pairs) != row["instruction"] or pairs[-1][1] != row["output"]
        entry.update(action="revise" if changed else "keep",
                     reason="回复或前文已按编辑稿改写" if changed else "保留旧版所写对话；非逐字剧情引文")
        candidate(entry, pairs, 1 if changed else 2)
    if used != set(edits) or any(any(k.startswith(f"S{s}.") for k in edits) for s in SCENE_DROP):
        raise ValueError(f"Unused/conflicting edits: {set(edits) - used}")
    for scene, (refs, pairs) in authors.items():
        for t in range(1, len(pairs) + 1):
            entry = {"id": f"new:{scene}:{t}", "scene": scene, "turn": t,
                     "source": refs, "action": "add", "reason": "原创改写对白；来源仅说明相关情节或创作语境"}
            ledger.append(entry)
            candidate(entry, pairs[:t], 0)
    chosen = {}
    for _, entry, row in sorted(candidates, key=lambda x: x[0]):
        key = norm(row["instruction"])
        if key in chosen:
            entry.update(action="drop", reason="标准化后同一输入仅保留一种监督回复", duplicate_of=chosen[key][0]["id"])
        else:
            chosen[key] = entry, row
    retained = {x["id"]: r for x, r in chosen.values()}
    release = []
    for entry in ledger:
        if entry["id"] in retained:
            row = retained[entry["id"]]
            if prompt(parse(row)) != row["instruction"]:
                raise ValueError(entry)
            release.append(row)
            entry["v12_line"] = len(release)
            entry["scene_group"] = row["scene_group"]
    stats = {
        "base_sha256": digest(BASE), "meta_sha256": digest(META),
        "author_file_sha256": {f: digest(EDIT / f) for f in ("旧行编辑.txt", "新对话.txt", "holdout.jsonl")},
        "release_sha256": hashlib.sha256(encode(release).encode()).hexdigest(),
        "old_rows": len(old), "old_decisions": dict(Counter(e["action"] for e in ledger[:len(old)])),
        "new_scenes": len(authors), "new_decisions": dict(Counter(e["action"] for e in ledger[len(old):])),
        "total": len(release), "groups": len({r["scene_group"] for r in release}),
        "turn_lengths": dict(sorted(Counter(len(parse(r)) for r in release).items())),
        "manual_holdout": len(jsonl(EDIT / "holdout.jsonl")),
    }
    write(RELEASE, encode(release))
    write(EDIT / "decisions.jsonl", encode(ledger))
    write(EDIT / "manifest.json", json.dumps(stats, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(stats, ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
