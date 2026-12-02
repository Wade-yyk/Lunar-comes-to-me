# Lunar Comes to Me

**English** | [简体中文](README.zh-CN.md)

Lunar Comes to Me is a Qwen-based project for chatting with Luna (月下) from *Honkai Impact 3rd* on WeChat. It includes tools for fine-tuning her voice in multi-turn text conversations. The project has used both 7B and 14B models; the current training pipeline targets a local 14B base model.

[Project layout and training guide](PROJECT_LAYOUT.md) · [WeChat guide](docs/README_WECHAT.md) · [Archive index](archive/README.md) (in Chinese)

## First-time setup

Run the commands below in PowerShell from the repository root. The repository does not include model weights, the full training dataset, or WeChat credentials. **Keep any working local configuration.** These commands create only the files that are missing:

```powershell
if (!(Test-Path configs/models.json)) { Copy-Item configs/models.example.json configs/models.json }
if (!(Test-Path wechat_bot_config.json)) { Copy-Item wechat_bot_config.example.json wechat_bot_config.json }
```

### Set the model paths

Edit `configs/models.json`. Set `base_model` to the directory containing `config.json`, the tokenizer, and the base weights. Set `wechat_adapter` to the directory containing `adapter_config.json` and the LoRA weights. Both accept paths relative to the repository root or absolute paths such as `E:/Models/...`. You do not need to move your existing weights.

### Configure WeChat

Edit `wechat_bot_config.json`. The template leaves `allowed_chats` empty so the bot cannot start listening until you choose a chat.

- **iLink (default):** Choose a local conversation name, for example `["demo-contact"]`. For a single conversation, leave `transport.ilink.peers` as `{}` to bind that name to the account that scans the QR code. For multiple conversations, configure a separate account mapping for each. Keep conversation names stable if you already have chat memory.
- **Desktop WeChat:** Set `transport.mode` to `"uia"` and add the contact's WeChat remark name to `allowed_chats`.

Activate the Python environment with the [WeChat dependencies](docs/README_WECHAT.md) installed. To check the configuration without starting the bot, run:

```powershell
.\start_wechat_bot.cmd -PythonPath (Get-Command python).Source -CheckConfig
```

`-PythonPath` selects the interpreter from your active environment. Once the check passes and your model is ready, follow the [iLink QR login steps](docs/ILINK_USAGE.md) if this is your first iLink session. Run the same command without `-CheckConfig` to start the bot.

## Train on your own data

Use an environment with the [training dependencies](requirements-training.txt) installed. Supply a JSONL file with at least `instruction` and `output` in each row. Replace the example path with your own. The first command checks the dataset and prints the effective settings; only the second starts training.

```powershell
python -m training check --dataset data/training/my-train.jsonl
python -m training train --dataset data/training/my-train.jsonl
```

The default profile expects the local v12 dataset, which is not published here. The earlier [public data template](data/cloudemoonTemplate.jsonl) and [training scripts](train/README.md) are available for reference; they are not the v12 release. The legacy command `python 14btrain.py` still works. Previously set `MOON_*` environment variables can override model paths and training parameters, so check the preflight output before training.

## Privacy

Git ignores both local JSON configuration files, credentials, chat memory, logs, and legacy tools containing private training examples. Do not put real contact names, account IDs, or home directory paths in the tracked `.example.json` files, or use `git add -f` to commit local configuration. Before committing, check the repository-specific author email with `git config --local user.email`. To keep your personal address private, use the noreply address from your GitHub settings.
