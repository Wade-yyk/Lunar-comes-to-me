# 月下微信机器人

这个项目把微信消息交给本地 `TheresaInference`，再把回答发回聊天。现在支持两种明确选择的链路：

- `ilink`：腾讯 ClawBot/iLink HTTP 直连，不需要安装完整 OpenClaw，不移动鼠标、不使用剪贴板，也不会抢窗口焦点。
- `uia`：原有 Windows 微信桌面自动化，保留为显式回退方案。

两种链路不会自动互相切换。iLink 是独立的机器人会话，不等同于原来的个人好友聊天。完整扫码与启动步骤见
[iLink 使用说明](ILINK_USAGE.md)。下文命令从项目根目录运行。

## 已实现

- 只监听 `allowed_chats` 白名单，不会扫描并回复所有联系人。
- 忽略自己、系统、时间和撤回消息，避免机器人回复自己形成循环。
- 每个聊天独立保存上下文，不会把不同联系人的聊天混在一起。
- 单线程串行调用 GPU，后续消息进入有上限的队列。
- 支持重复消息去重、超长消息限制、长回答分段和错误恢复。
- 微信 4.x 同一聊天默认每分钟最多自动发送 6 条，防止 UI 变化导致循环刷屏。
- 支持选择性长期记忆：先检索相关记忆辅助回答，再在聊天空闲时由 14B 模型判断本轮是否值得保存。
- 支持对话导演：普通回复多数保持一个气泡，内容较多或情绪较强时最多拆成三个短气泡。
- 支持可选主动聊天和 7 种情绪图片，并带安静时段、每日限额、冷却和等待回复保护。
- 支持 `/clear`、`/status`、`/memory`、`/memories`、`/forgetall`、`/help`，不执行任何系统命令。
- 日志只记录联系人、发送者和字符数，不记录聊天正文。

## 1. 准备微信

1. 建议准备一个备用微信号，并在这台 Windows 电脑上登录微信桌面版。
2. 微信 3.9 使用 wxauto 归档后端；微信 4.x 使用项目内置的 `mmui` UI Automation
   后端。当前已在微信 `4.1.10.51` 上完成控件识别。
3. 给允许使用机器人的联系人设置固定备注名，避免昵称变化导致监听失败。

## 2. 配置白名单

编辑 `wechat_bot_config.json`：

```json
{
  "allowed_chats": ["你的微信备注名"]
}
```

多个联系人可以写成：

```json
{
  "allowed_chats": ["联系人A", "联系人B"]
}
```

也可以临时用环境变量覆盖配置：

```powershell
$env:WECHAT_ALLOWED_CHATS="联系人A,联系人B"
```

## 3. 使用原模型环境安装 wxauto

必须使用原本能够成功运行 `inference.py` 的 Python 环境。先找到该环境的
`python.exe`，然后执行：

```powershell
cd .
.\start_wechat_bot.cmd -PythonPath "你的python.exe完整路径" -InstallWxauto -CheckConfig
```

脚本会安装 `requirements-wechat.txt` 并检查配置，但不会加载 14B 模型。

如果 Python 已在 PATH，命令可以简化为：

```powershell
.\start_wechat_bot.cmd -InstallWxauto -CheckConfig
```

## 4. 先验证本地模型

```powershell
$env:MOON_BASE_MODEL="models/base/Qwen-14B"
$env:MOON_ADAPTER_PATH=".\models\adapters\moon_lunar_vow_14b_sft_adapter_v11_lived_in"
& "你的python.exe完整路径" .\inference.py
```

能够在终端正常聊天后，再启动微信机器人。

先检查微信 4.x 窗口，不会加载模型或发送消息：

```powershell
.\start_wechat_bot.cmd -PythonPath "C:\Users\ExampleUser\anaconda3\python.exe" -CheckWechat
```

输出中的 `search_box`、`chat_input` 和 `message_list` 应为 `true`。如果尚未打开
任何聊天，后两项可能为 `false`；手动点开一个聊天后重新检查即可。

## 5. 启动

1. 登录并保持 Windows 微信主窗口可用。
2. 关闭会遮挡微信的全屏程序，避免 UI 自动化失效。
3. 启动机器人：

```powershell
cd .
.\start_wechat_bot.cmd -PythonPath "你的python.exe完整路径"
```

这台机器已确认模型环境位于：

```text
C:\Users\ExampleUser\anaconda3\python.exe
```

因此可直接使用：

```powershell
.\start_wechat_bot.cmd -PythonPath "C:\Users\ExampleUser\anaconda3\python.exe"
```

看到 `WeChat bot is ready` 后，用白名单中的另一个微信账号发文字测试。

停止机器人时，点击运行机器人的终端，输入 `stop`、`quit` 或 `exit` 后按回车。
`Ctrl+C` 仍作为备用方式保留。

旧版本进程或终端无法接收输入时，可以另开一个终端执行：

```powershell
.\stop_wechat_bot.cmd
```

## 微信命令

- `/clear`：只清空当前聊天的短期上下文，长期记忆仍保留。
- `/status`：查看当前聊天保留了多少轮上下文。
- `/memory`：查看长期记忆数量和已经判断过的对话轮数。
- `/memories`：查看当前聊天最近的 5 条长期记忆。
- `/forgetall`：清除当前聊天的全部长期记忆和短期上下文。
- `/主动开启`、`/主动关闭`、`/主动状态`：控制和查看主动聊天。
- `/主动一次`：立即生成一条主动聊天内容，用于测试，不计入自动主动次数。
- `/表情开启`、`/表情关闭`、`/表情状态`：控制和查看自动情绪图片。
- `/表情测试 开心`：明确发送指定图片进行测试；也支持害羞、吃醋、担心、生气、困倦、安慰。
- `/help`：显示命令帮助。

## 多气泡、主动聊天与情绪图片

`conversation` 配置位于 `wechat_bot_config.json`。多气泡默认开启，基础概率为一条 82%、
两条 15%、三条 3%；高情绪或较长回复会适度提高两到三条的概率。一次回复永远不超过
三个气泡，全部气泡在模型历史和长期记忆中仍只算一轮。发送前还会检查微信 4.x 的每分钟
剩余名额；名额不足时会先取消图片，再把多气泡合并成一条。

主动聊天默认关闭，必须在微信中发送 `/主动开启` 后才会生效。开启后会在最后一条用户
消息过去 2 到 6 小时之间随机选择时机，每天最多两次，23:30 到 08:00 不打扰。如果上一
条主动消息没有收到回复，不会继续追发。主动消息生成期间若收到新消息，尚未发送的主动
内容会立即作废。

自动情绪图片也默认关闭，发送 `/表情开启` 后才会偶尔使用。只有情绪强度达到阈值时才有
8% 概率发送，两小时冷却且每天最多一张。图片读取自 `.\emoji`：

```text
happy.png  shy.png  jealous.png  worried.png
angry.png  sleepy.png  comfort.png
```

主动聊天与图片开关、每日计数和等待回复状态保存在
`.\data\memory\conversation_state.db`，重启后仍然有效。日志会记录计划而不保存
聊天正文，例如：

```text
Reply plan chat=demo-contact group=... bubbles=2 emotion=happy expression=none proactive=False
Queued proactive message chat=demo-contact
Sent reply chat=demo-contact group=... bubbles=2 expression=happy.png proactive=False
```

需要在不加载 14B 模型的情况下验证真实微信发送时，可以使用受控实测参数。下面的命令会
明确向白名单 `demo-contact` 发送两条固定测试文字和一张 `happy.png`，不是只读检查：

```powershell
& "C:\Users\ExampleUser\anaconda3\python.exe" .\wechat_bot.py `
  --live-test-output --test-chat demo-contact
```

## 长期记忆

记忆数据库默认位于 `.\data\memory\moon_memory.db`。每轮普通回复仍优先完成；
聊天空闲 4 秒后，14B 模型才会判断用户消息中是否包含稳定偏好、个人信息、计划、
项目、重要经历或长期要求。寒暄、短暂状态和敏感信息不会保存，默认也不保存完整聊天原文。

后续收到新消息时，程序会先按中文关键词、记忆类型、重要程度和时间，从数据库中选出
最多 5 条相关记忆，再作为隐藏背景交给模型。与当前问题无关的记忆不会加入提示词；若旧
记忆和用户的新消息冲突，以新消息为准。用户修正同一件事时，判断器会尽量更新原记忆，
而不是不断新增重复条目。

首次测试可以发送：

```text
以后请记住，我喜欢喝不加糖的咖啡。
```

等至少 4 秒后发送 `/memory` 或 `/memories`。停止并重新启动机器人，再问：

```text
你还记得我的咖啡偏好吗？
```

日志中会出现 `Memory judgement ... accepted=1` 和后续的 `Memory recall ... count=1`。
配置项位于 `wechat_bot_config.json` 的 `memory` 段；将 `enabled` 改为 `false` 可完全关闭，
将 `use_model_judge` 改为 `false` 可只使用较保守的规则判断。

## 常见问题

### 自动回复频率限制

微信 4.x 默认每个聊天每分钟最多发送 6 条。需要调整时，在启动前设置：

```powershell
$env:WEIXIN4_MAX_SENDS_PER_MINUTE="4"
```

### 找不到微信窗口

确认微信桌面版已经登录。不要同时打开多个微信主窗口实例。

### 找不到联系人

`allowed_chats` 应填写微信中的完整备注名或聊天名称。先手动打开一次该聊天，再启动程序。

### 缺少 torch、transformers 或 peft

启动脚本使用了错误的 Python。用 `-PythonPath` 指向原本训练或运行模型所用环境。

### 模型回复期间微信看起来没有反应

14B 模型生成是串行的，新消息会进入队列。可以发送 `/status`，但它也会按队列顺序处理。

### 日志位置

日志默认在 `.\logs\wechat_bot.log`，不会保存消息正文。
