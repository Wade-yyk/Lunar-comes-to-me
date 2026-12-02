# 月下本地训练与微信聊天

Lunar Comes to Me 是一个基于 Qwen 7B/14B 的角色多轮对话项目。当前训练入口面向本地 14B 基座。

从这里找：[项目目录和训练指南](PROJECT_LAYOUT.md) · [微信使用说明](docs/README_WECHAT.md) · [旧版归档索引](archive/README.md)。

## 第一次在自己的电脑上运行

下面的命令在项目根目录的 PowerShell 执行。**已有可以使用的本地配置不用重建。** 基座、LoRA、完整训练集、微信登录凭据都不随仓库发布。

```powershell
if (!(Test-Path configs/models.json)) { Copy-Item configs/models.example.json configs/models.json }
if (!(Test-Path wechat_bot_config.json)) { Copy-Item wechat_bot_config.example.json wechat_bot_config.json }
```

1. **模型放在哪里**：编辑 `configs/models.json`。`base_model` 填包含 `config.json`、tokenizer 和权重的本地基座目录；`wechat_adapter` 填包含 `adapter_config.json` 和 LoRA 权重的目录。可以用项目相对路径，或你电脑上的绝对路径；Windows 路径在 JSON 里建议写成 `E:/Models/...`。不需要移动已有权重。
2. **和谁聊天**：编辑 `wechat_bot_config.json`。模板的 `allowed_chats` 故意为空，不会监听任何人。桌面微信（`transport.mode = "uia"`）填自己的联系人备注；iLink（默认）填本地会话名，例如 `["demo-contact"]`。单会话可让 `transport.ilink.peers` 保持 `{}`，扫码者会自动绑定；多会话须配置各自的账号映射。已有记忆库不要随意更换会话名。详见 [iLink 登录步骤](docs/ILINK_USAGE.md)。
3. **用哪个 Python**：激活已装好依赖的环境；训练依赖见 [requirements-training.txt](requirements-training.txt)，微信依赖见 [微信说明](docs/README_WECHAT.md)。启动脚本找错解释器时，用 `-PythonPath (Get-Command python).Source` 指定当前环境。先做只读检查：

```powershell
.\start_wechat_bot.cmd -PythonPath (Get-Command python).Source -CheckConfig
```

配置通过且模型就绪后，iLink 首次需按说明扫码；去掉 `-CheckConfig` 才会正式启动机器人。

4. **要训练而不是聊天**：使用自己的 JSONL，每行至少有 `instruction` 和 `output`。例如 `python -m training check --dataset data/training/my-train.jsonl` 先预检，换成 `train` 才开始训练。默认配置使用本机 v12 数据；只有拿到了相应数据，才能复现 v12。`python 14btrain.py` 仍是兼容入口。旧的 `MOON_*` 环境变量可能覆盖本地模型路径和训练参数，请以预检输出为准。

实际的两个 JSON 配置、凭据、聊天记忆、日志和旧私有数据工具均被 Git 忽略。不要把真实备注、账号 ID 或绝对用户目录填进 `.example.json`，也不要用 `git add -f` 提交本地配置。提交前可用 `git config --local user.email` 检查作者邮箱；需要隐藏私人邮箱时使用 GitHub 设置中给出的 noreply 邮箱。

GitHub 保留了[早期公开数据模板](data/cloudemoonTemplate.jsonl)和[早期训练代码](train/README.md)。当前 v12 数据集、本地模型权重与微信凭据未随仓库发布，克隆后需要自行准备。
