import unittest
from pathlib import Path

from transformers import GenerationConfig

from inference import TheresaInference, default_adapter_path


class InferenceEmotionStyleTests(unittest.TestCase):
    def test_default_adapter_is_v11(self):
        self.assertEqual(
            Path(default_adapter_path()).name,
            "moon_lunar_vow_14b_sft_adapter_v11_lived_in",
        )

    def test_user_anger_does_not_make_moon_angry(self):
        self.assertEqual(TheresaInference._anger_style_level("我现在很生气。"), 0)

    def test_explicit_angry_roleplay_uses_strong_style(self):
        self.assertEqual(TheresaInference._anger_style_level("你说句气话给我听。"), 2)

    def test_relationship_breach_uses_strong_style(self):
        prompt = "我答应今晚陪你，结果却跑去和观星玩了。"
        self.assertEqual(TheresaInference._anger_style_level(prompt), 2)

    def test_apology_only_continues_an_existing_angry_turn(self):
        calm_history = [("我很生气", "先别急着做决定。")]
        angry_history = [("你生气了吗", "我当然生气，你这次太过分了。")]
        self.assertEqual(
            TheresaInference._anger_style_level("我错了。", calm_history),
            0,
        )
        self.assertEqual(
            TheresaInference._anger_style_level("我错了。", angry_history),
            1,
        )

    def test_angry_sampling_profile_does_not_change_default_profile(self):
        model = object.__new__(TheresaInference)
        model.gen_config = GenerationConfig(
            do_sample=True,
            temperature=0.5,
            top_p=0.82,
            top_k=30,
            repetition_penalty=1.16,
            no_repeat_ngram_size=4,
        )

        default = model._generation_config_for("今天天气不错。")
        angry = model._generation_config_for("你说句气话给我听。")

        self.assertIs(default, model.gen_config)
        self.assertIsNot(angry, model.gen_config)
        self.assertGreaterEqual(angry.temperature, 0.68)
        self.assertGreaterEqual(angry.top_p, 0.90)
        self.assertLessEqual(angry.repetition_penalty, 1.10)
        self.assertEqual(model.gen_config.temperature, 0.5)


if __name__ == "__main__":
    unittest.main()
