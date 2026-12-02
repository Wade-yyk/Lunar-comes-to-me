# 月下本地训练与微信聊天

Lunar Comes to Me 是一个基于 Qwen 7B/14B 的角色多轮对话项目。当前训练入口面向本地 14B 基座。

从这里找：[项目目录和训练指南](PROJECT_LAYOUT.md) · [微信使用说明](docs/README_WECHAT.md) · [旧版归档索引](archive/README.md)。

在 `.` 激活 `video_ocr` 环境后，`python -m training check` 查看本次训练会使用什么，`python -m training train` 才开始训练。`start_wechat_bot.cmd` 仍是微信入口，默认 v11，与待训练的 v12 分开。

GitHub 保留了[早期公开数据模板](data/cloudemoonTemplate.jsonl)和[早期训练代码](train/README.md)。当前 v12 数据集、本地模型权重与微信凭据未随仓库发布，克隆后需要自行准备。
