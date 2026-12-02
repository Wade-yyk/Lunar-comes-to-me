import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from configs import MODELS, ROOT
from training.config import load_settings
from training.data import encode_rows, load_rows, split_rows
from training.runner import target_checkpoint


class TinyTokenizer:
    eos_token_id = 99999

    def __call__(self, text, **kwargs):
        return {"input_ids": [ord(c) for c in text]}


class TrainingTests(unittest.TestCase):
    def test_settings_precedence_and_root_relative_paths(self):
        with tempfile.TemporaryDirectory() as d, patch.dict("os.environ", {"MOON_LORA_R": "8"}, clear=True):
            f = Path(d) / "profile.json"
            f.write_text('{"rank":4, "dataset":"test.jsonl"}', encoding="utf-8")
            self.assertEqual(load_settings(f).rank, 8)
            self.assertEqual(load_settings(f, {"rank": 2}).rank, 2)
            self.assertEqual(load_settings(f).dataset, ROOT / "test.jsonl")
            with self.assertRaises(ValueError):
                load_settings(overrides={"learning_rate": -1})

    def test_split_is_deterministic_and_keeps_prefixes_together(self):
        rows = [{"scene_group": g} for g in "AABBCC"]
        a, b = split_rows(rows, .3, 42)
        self.assertFalse({r["scene_group"] for r in a} & {r["scene_group"] for r in b})
        self.assertEqual((a, b), split_rows(rows, .3, 42))
        for bad in (rows + [{}], rows[:2], [{}]):
            with self.assertRaises(ValueError):
                split_rows(bad, .2, 42)
        self.assertEqual(list(map(len, split_rows([{}, {}], .9, 1))), [1, 1])

    def test_reader_reports_bad_line(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "bad.jsonl"
            f.write_text('{"instruction":"ok","output":"ok"}\n{"output":null}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "bad.jsonl:2"):
                load_rows(f)

    def test_only_response_and_eos_supervised(self):
        rows = [{"instruction": "who?", "output": "moon"}]
        item, = encode_rows(rows, TinyTokenizer(), 2048)
        visible = list(map(ord, "moon")) + [TinyTokenizer.eos_token_id]
        self.assertEqual(item["labels"][-5:], visible)
        self.assertEqual(set(item["labels"][:-5]), {-100})
        self.assertEqual(len(item["labels"]), len(item["attention_mask"]))
        with self.assertRaises(ValueError):
            encode_rows(rows, TinyTokenizer(), 2)

    def test_no_overwrite_resume_and_protected_paths(self):
        s = load_settings()
        with self.assertRaises(ValueError):
            target_checkpoint(replace(s, output_dir=ROOT / MODELS["wechat_adapter"]), False, {})
        with tempfile.TemporaryDirectory() as d:
            s = replace(s, output_dir=Path(d) / "run")
            self.assertIsNone(target_checkpoint(s, False, {}))
            s.output_dir.mkdir()
            (s.output_dir / "moon_training_config.json").write_text(json.dumps({"x": 1}))
            with self.assertRaises(ValueError):
                target_checkpoint(s, False, {})
            with self.assertRaises(ValueError):
                target_checkpoint(s, True, {"x": 2})
            ck = s.output_dir / "checkpoint-10"
            ck.mkdir()
            with self.assertRaises(ValueError):
                target_checkpoint(s, True, {"x": 1})
            for name in ("optimizer.pt", "scheduler.pt", "trainer_state.json", "adapter_model.safetensors"):
                (ck / name).touch()
            self.assertEqual(Path(target_checkpoint(s, True, {"x": 1})), ck)
