# 月下本地训练与微信聊天

[English](README.md) | **简体中文**

Lunar Comes to Me 是一个基于 Qwen 的角色多轮对话项目。你可以在微信里和《崩坏3》的月下聊天，也可以用训练工具微调她在多轮文字对话中的说话风格。项目使用过 7B 和 14B 模型，当前训练入口面向本地 14B 基座。

[项目目录和训练指南](PROJECT_LAYOUT.md) · [微信使用说明](docs/README_WECHAT.md) · [旧版归档索引](archive/README.md)

## 首次配置

以下命令在项目根目录的 PowerShell 中运行。仓库不含模型权重、完整训练集或微信登录凭据。**已有可用的本地配置不用重建。** 下面的命令只创建缺少的文件：

```powershell
if (!(Test-Path configs/models.json)) { Copy-Item configs/models.example.json configs/models.json }
if (!(Test-Path wechat_bot_config.json)) { Copy-Item wechat_bot_config.example.json wechat_bot_config.json }
```

### 设置模型路径

编辑 `configs/models.json`。`base_model` 填包含 `config.json`、tokenizer 和基座权重的目录；`wechat_adapter` 填包含 `adapter_config.json` 和 LoRA 权重的目录。两者都支持相对于项目根目录的路径，也支持 `E:/Models/...` 这样的绝对路径。不需要移动已有权重。

### 配置微信

编辑 `wechat_bot_config.json`。模板中的 `allowed_chats` 故意留空，未指定会话前，机器人不会开始监听。

- **iLink（默认）：** 填一个本地会话名，例如 `["demo-contact"]`。只有一个会话时，`transport.ilink.peers` 可保留为 `{}`，扫码账号会自动绑定到这个名字。多个会话需要分别配置账号映射。已有聊天记忆时不要随意更换会话名。
- **桌面微信：** 把 `transport.mode` 设为 `"uia"`，在 `allowed_chats` 中填写联系人的微信备注名。

激活已安装[微信依赖](docs/README_WECHAT.md)的 Python 环境。先做只读配置检查，不启动机器人：

```powershell
.\start_wechat_bot.cmd -PythonPath (Get-Command python).Source -CheckConfig
```

`-PythonPath` 用来指定当前环境的解释器。检查通过且模型就绪后，首次使用 iLink 需按 [iLink 扫码登录步骤](docs/ILINK_USAGE.md)完成登录。再运行同一条命令，去掉 `-CheckConfig` 即可正式启动。

## 用自己的数据训练

使用已安装[训练依赖](requirements-training.txt)的环境。准备一个 JSONL 文件，每行至少包含 `instruction` 和 `output`。把示例路径替换成你的文件路径。第一条命令检查数据并打印生效的配置，只有第二条才开始训练。

```powershell
python -m training check --dataset data/training/my-train.jsonl
python -m training train --dataset data/training/my-train.jsonl
```

默认配置使用本机 v12 数据，仓库不发布这份训练集。仓库里的[早期公开数据模板](data/cloudemoonTemplate.jsonl)和[早期训练代码](train/README.md)可供参考，不是 v12 发布版。旧命令 `python 14btrain.py` 仍然可用。已有的 `MOON_*` 环境变量可能覆盖模型路径和训练参数，请以预检输出为准。

## 隐私

两个本地 JSON 配置、凭据、聊天记忆、日志和含私人训练示例的旧工具都被 Git 忽略。不要把真实备注、账号 ID 或用户主目录路径填进受版本控制的 `.example.json`，也不要用 `git add -f` 强行提交本地配置。提交前可用 `git config --local user.email` 检查仓库级作者邮箱；需要隐藏私人邮箱时，使用 GitHub 设置中提供的 noreply 邮箱。
