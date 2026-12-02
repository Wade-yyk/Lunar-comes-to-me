"""Opt-in end-to-end test with temporary, randomly initialized weights."""
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch


@unittest.skipUnless(os.getenv("MOON_GPU_SMOKE") == "1", "set MOON_GPU_SMOKE=1 for a real GPU step")
class QLoRASmokeTest(unittest.TestCase):
    def test_train_evaluate_save(self):
        from transformers import Qwen2Config, Qwen2ForCausalLM, Qwen2Tokenizer, Trainer
        from safetensors.torch import load_file
        from training.config import load_settings
        from training.runner import train_model, target_checkpoint

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            base = root / "tiny-base"
            vocab = {v: i for i, v in enumerate(["<|endoftext|>", "y", "e", "s", "n", "o", "h", "l", "#"])}
            tok = Qwen2Tokenizer(vocab=vocab, merges=[])
            tok.save_pretrained(base)
            model_config = Qwen2Config(vocab_size=64, hidden_size=128, intermediate_size=256, num_hidden_layers=1,
                                       num_attention_heads=4, num_key_value_heads=2, max_position_embeddings=1024,
                                       bos_token_id=0, eos_token_id=0, pad_token_id=0)
            Qwen2ForCausalLM(model_config).save_pretrained(base)
            rows = [{"instruction": "hello", "output": a, "scene_group": str(i)} for i, a in enumerate(("yes", "no"))]
            dataset = root / "train.jsonl"
            dataset.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
            s = replace(load_settings(), model=base, dataset=dataset, output_dir=root / "out",
                        batch_size=1, grad_accum=1, epochs=2, rank=4, alpha=8, max_seq_length=1024)
            save_checkpoint = Trainer._save_checkpoint

            def interrupt_after_save(trainer, *args, **kwargs):
                save_checkpoint(trainer, *args, **kwargs)
                raise InterruptedError("simulated interruption")

            with patch.object(Trainer, "_save_checkpoint", interrupt_after_save):
                with self.assertRaisesRegex(InterruptedError, "simulated interruption"):
                    train_model(s)
            train_model(s, resume=True)
            meta = json.loads((s.output_dir / "moon_training_config.json").read_text(encoding="utf-8"))
            ck = Path(target_checkpoint(s, True, meta))
            state = json.loads((ck / "trainer_state.json").read_text(encoding="utf-8"))
            self.assertEqual(state["global_step"], 2)
            self.assertTrue(any("eval_loss" in event for event in state["log_history"]))
            weights = load_file(str(ck / "adapter_model.safetensors"))
            self.assertTrue(any("lora_B" in k and v.abs().sum().item() > 0 for k, v in weights.items()))
            self.assertTrue((s.output_dir / "adapter_model.safetensors").is_file())
            self.assertTrue((s.output_dir / "tokenizer.json").is_file())
