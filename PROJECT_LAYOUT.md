# 月下项目目录

| 要做的事 | 去哪里 |
| --- | --- |
| 看、改当前训练参数 | [configs/training.json](configs/training.json)。默认 v12、r=32、alpha=64、学习率 3e-5、4 个 epoch。 |
| 找基座、查看微信当前模型 | 按 [模型模板](configs/models.example.json) 配置本地 configs/models.json；训练输出和上线选择互相独立。 |
| 修改默认角色提示 | [configs/role_anchor.txt](configs/role_anchor.txt)。训练与推理共用默认值；已有 adapter 保留自己保存的提示。 |
| 改台词，继续人工校对 | [data/training/v12/editorial/PROGRESS.md](data/training/v12/editorial/PROGRESS.md)。改编辑稿，不直接改下次构建会覆盖的 train.jsonl。 |
| 直接使用训练集 | [data/training/v12/train.jsonl](data/training/v12/train.jsonl)。baseline 下四份锁定输入用于复现，不依赖 archive。 |
| 对照剧情 | data/sources/txtfile 存 OCR、百科和截图；data/sources/videos 存原项目里的剧情视频。外部录屏及其音频工程没有搬迁。 |
| 看训练代码 | training/config.py 解析参数、data.py 读样本/按场景切分/制作回复掩码、runner.py 负责本地 QLoRA 和 checkpoint、curation/ 负责构建及审计。 |
| 找模型输出 | models/adapters/。v11 是微信现役，v12 是下一次默认训练的目标，不会自动上线。 |
| 改微信或推理 | 根目录 wechat_bot.py、inference.py 是入口；bot_core/ 是会话、记忆、身份与桌面微信实现；ilink/、transport/ 是通信层。微信使用说明在 [docs/README_WECHAT.md](docs/README_WECHAT.md)。 |
| 查日志和本机状态 | logs/、data/memory/、data/ilink/。搬迁未改变记忆库、凭据、白名单或传输方式。 |
| 找过去的版本 | [archive/README.md](archive/README.md)。旧模型、旧数据、旧脚本和下载包都在这里，训练和启动微信不需要扫描归档。 |

## 训练入口

在项目根目录和现有 `video_ocr` 环境下运行：

```console
python -m training check
python -m training train
```

本机已配置的训练依赖版本记录在 [requirements-training.txt](requirements-training.txt)，现有环境无需重装。在新环境恢复时先安装与显卡匹配的 CUDA 版 PyTorch。

- 修改编辑稿后运行 `python -m training build`，再运行 `python -m training verify --tokenize`；直接训练已发布的数据不需要重新 build。
- `check` 读取本地 tokenizer，打印本次有效基座、数据、输出、超参和切分结果，不加载基座权重。原命令 `python 14btrain.py` 等价于 `python -m training train`。
- 参数优先级由高到低为显式命令行参数、旧版兼容的 `MOON_*` 环境变量、`--config` 指定的 JSON、仓库默认配置。数据/模型/输出的相对路径按项目根目录解析。以前手设过路径时，先看 check 的输出。
- 新实验使用单独目录，例如 `python -m training train --output-dir models/adapters/v12_trial2`。不会自动覆盖非空目录，也不允许把现役 adapter、基座、数据或归档当输出。
- 意外中断且已有完整 epoch checkpoint 时，在相同环境/参数下运行 `python -m training train --resume`，非默认输出需再次传入同一个 `--output-dir`。训练配置和数据摘要保存在该次输出下的 moon_training_config.json。
- 正式切换微信前，可用 `start_wechat_bot.cmd -AdapterPath "新模型目录" -CheckConfig` 检查路径和微信配置；不加 -CheckConfig 才会启动。确认效果后再改 models.json 的 wechat_adapter。

数据、权重、原片和运行状态仍是本地资产，不会随 Git 提交。异机恢复时需要另外备份。
