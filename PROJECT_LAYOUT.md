# Project Layout

This workspace is organized around the active WeChat bot, training assets, and
older generated artifacts.

## Active WeChat Bot

Keep these files in the project root because the start scripts import them by
relative path:

- `start_wechat_bot.cmd`
- `start_wechat_bot.ps1`
- `stop_wechat_bot.cmd`
- `stop_wechat_bot.ps1`
- `wechat_bot.py`
- `weixin4_client.py`
- `inference.py`
- `memory_store.py`
- `conversation_agent.py`
- `wechat_bot_config.json`
- `requirements-wechat.txt`
- `README_WECHAT.md`

The active 14B adapter used by the bot is:

- `moon_lunar_vow_14b_sft_adapter_v11_lived_in/`

The start script falls back to `moon_lunar_vow_14b_sft_adapter_v10_full_curated/`, then
`moon_lunar_vow_14b_sft_adapter_v9_natural_hp_v2/`, then
`moon_lunar_vow_14b_sft_adapter_v8_hp_v2/`, then
`moon_lunar_vow_14b_sft_adapter_v8_wechat_repair/`, then
`moon_lunar_vow_14b_sft_adapter_v7_claude/`, then
`moon_lunar_vow_14b_sft_adapter_v2/` if the v11 adapter has not been trained yet.

## Data

- `data/root_corpus/`: loose root-level corpus and text/jsonl files that were
  previously mixed into the project root.
- `data/memory/`: runtime SQLite long-term memory database, created on first
  bot start, plus persisted proactive-chat and expression-control state.
- `emoji/`: optional emotion images named `happy`, `shy`, `jealous`, `worried`,
  `angry`, `sleepy`, and `comfort`.
- `moon_training_build/`: curated and generated Moon training datasets.
- `output_dialogues/`: extracted dialogue jsonl files.
- `txtfile/`: extracted plain text files.
- `old/`: older jsonl datasets and previous generated files.

## Scripts

- `scripts/training/`: older training, conversion, model download, video/text
  processing, and one-off helper scripts moved out of the root.
- `tools/`: newer dataset-building and review utilities.

## Models And Checkpoints

Large model/checkpoint directories were left in place to avoid breaking saved
paths or training configs:

- `14b1.0ver/`
- `moon_7b_sft_adapter/`
- `moon_7b_sft_merged/`
- `theresa_14b_direct_sft_full/`
- `Theresa_Luna_Final_v1_first_usable_7b/`

## Packages, Logs, And System Artifacts

- `packages/`: downloaded install wheels.
- `logs/`: WeChat bot runtime logs.
- `_system_artifacts/appledouble/`: macOS `._*` sidecar files.
- `_system_artifacts/python_cache/`: Python `__pycache__` directories moved out
  of the working areas.
