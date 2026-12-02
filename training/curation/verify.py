"""Offline release QA. Pass --tokenize in the training environment to check labels."""
import argparse
import json
import re
from collections import Counter, defaultdict

from . import build as corpus


def require(test, message):
    if not test:
        raise ValueError(message)


def verify(tokenize):
    root = corpus.ROOT / "data/sources"
    rows = corpus.jsonl(corpus.RELEASE)
    manifest = json.loads((corpus.EDIT / "manifest.json").read_text(encoding="utf-8"))
    require(manifest["release_sha256"] == corpus.digest(corpus.RELEASE), "release hash")
    for file, expected in manifest["author_file_sha256"].items():
        require(expected == corpus.digest(corpus.EDIT / file), file)
    ledger = corpus.jsonl(corpus.EDIT / "decisions.jsonl")
    require([x["id"] for x in ledger if x["id"].startswith("v11:")] ==
            [f"v11:{i}" for i in range(1, 857)], "old disposition coverage")
    require(sorted(x["v12_line"] for x in ledger if "v12_line" in x) == list(range(1, len(rows) + 1)), "release line mapping")
    holdout = [*corpus.jsonl(corpus.BUILD / "moon_v10_holdout_eval.jsonl"),
               *corpus.jsonl(corpus.BUILD / "moon_v11_holdout_eval.jsonl"), *corpus.jsonl(corpus.EDIT / "holdout.jsonl")]
    blocked = {corpus.norm(x["prompt"]) for x in holdout}
    groups, scene_prefixes, questions = defaultdict(set), {}, set()
    for entry in ledger:
        if "v12_line" not in entry:
            continue
        row = rows[entry["v12_line"] - 1]
        turns = corpus.parse(row)
        group = row["scene_group"]
        groups[corpus.norm(turns[0][0])].add(group)
        key = corpus.norm(row["instruction"])
        require(key not in questions and corpus.prompt(turns) == row["instruction"], entry["id"])
        questions.add(key)
        for t in range(1, len(turns) + 1):
            require(corpus.norm(corpus.prompt(turns[:t])) not in blocked, ("holdout", entry["id"]))
            if "scene" in entry:
                pos = entry["scene"], t
                require(scene_prefixes.setdefault(pos, turns[:t]) == turns[:t], ("stale history", pos))
        for fname, num in re.findall(r"(txtfile/[^:；]+\.txt):(\d+)", entry.get("basis", "") + entry["source"]):
            lines = (root / fname).read_text(encoding="utf-8-sig").splitlines()
            require(0 < int(num) <= len(lines), (fname, num))
    require(all(len(v) == 1 for v in groups.values()), "opening split across groups")
    print(f"OK: {len(rows)} rows, {len(groups)} opening groups; ledger, histories, reference locations and holdouts checked")
    if not tokenize:
        return
    from transformers import AutoTokenizer
    from training.config import load_settings
    from training.data import encode_rows, load_rows, split_rows
    settings = load_settings()
    loaded = load_rows(corpus.RELEASE)
    require(loaded == rows, "training loader differs")
    tr, va = split_rows(loaded, settings.validation_ratio, settings.seed)
    require(tr and va and Counter(x["instruction"] for x in tr + va) == Counter(x["instruction"] for x in rows), "incomplete split")
    require(not {r["scene_group"] for r in tr} & {r["scene_group"] for r in va}, "group leak")
    tokenizer = AutoTokenizer.from_pretrained(str(settings.model), local_files_only=True, trust_remote_code=True)
    ds = encode_rows(loaded, tokenizer, settings.max_seq_length)
    require(len(ds) == len(loaded), "examples discarded after tokenization")
    for i, (row, item) in enumerate(zip(loaded, ds), 1):
        labels = item["labels"]
        first = next(n for n, x in enumerate(labels) if x != -100)
        require(first > 0 and labels[first:] == item["input_ids"][first:], ("mask", i))
        decoded = tokenizer.decode(labels[first:], skip_special_tokens=True, clean_up_tokenization_spaces=False)
        require(decoded == row["output"], ("supervised answer differs", i, decoded))
        require(labels[-1] == tokenizer.eos_token_id, ("missing EOS", i))
    longest = max(len(x["input_ids"]) for x in ds)
    print(f"OK: actual local tokenizer, {len(tr)} train / {len(va)} validation, no shared groups; all answers fully supervised with EOS; maximum {longest} tokens")


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--tokenize", action="store_true")
    verify(cli.parse_args().tokenize)
