# iLink 直连微信使用说明

## 这条链路是什么

月下现在可以通过腾讯 ClawBot/iLink 的 HTTP 接口直接收发微信消息。它不需要安装完整
OpenClaw，也不会搜索联系人、移动鼠标、复制粘贴或把微信窗口拉到前台。

iLink 会在微信里形成一个独立的机器人会话。配置中的 `demo-contact` 是本地会话与记忆使用的稳定名称，
扫码者的 iLink 用户 ID 会自动映射到这个名称；它不是在原来的 `demo-contact` 好友窗口里代发。

## 第一次启用

所有命令都在普通 Anaconda Prompt 或 Windows Terminal 中执行，不需要先激活环境。启动脚本会
默认选择：

```text
C:\Users\ExampleUser\anaconda3\envs\video_ocr\python.exe
```

1. 检查配置和运行环境：

```bat
cd /d .
.\start_wechat_bot.cmd -CheckConfig
```

2. 扫码登录 iLink，不会加载 14B 模型：

```bat
.\start_wechat_bot.cmd -ILinkLogin
```

终端会显示二维码，也会保存到 `.\data\ilink\login_qr.png`。使用手机微信扫码并确认；
如果手机显示配对数字，就在终端输入。凭据只保存在被 Git 忽略的
`.\data\ilink\credentials.json`，日志不会输出令牌。

3. 做 60 秒“只收不回”测试，不加载模型也不发消息：

```bat
.\start_wechat_bot.cmd -ILinkDryRun -DryRunSeconds 60
```

在新的 ClawBot 会话里发一条测试文字。终端应显示 `收到 iLink 消息`。输入 `stop`、`quit` 或
`exit` 可提前结束。测试期间收到的消息会被标记为已测试，正式启动后不会补回。

4. 只在扫码和只读测试成功后，把 `wechat_bot_config.json` 中的模式设为：

```json
"transport": {
  "mode": "ilink"
}
```

5. 正式启动：

```bat
.\start_wechat_bot.cmd
```

看到 `WeChat bot is ready` 后即可在 ClawBot 会话聊天。停止时在该终端输入 `stop`、`quit` 或
`exit` 并回车。

## 依赖

依赖已经安装完成。需要重新安装时，只允许安装到 `video_ocr`：

```bat
.\start_wechat_bot.cmd -InstallDependencies -CheckConfig
```

脚本会拒绝使用 base 环境执行依赖安装。

## 故障查看

查看明确失败或发送结果未知的记录，不加载模型、不发送消息：

```bat
.\start_wechat_bot.cmd -OutboxReport
```

`send_unknown` 表示请求可能已经到达微信，但客户端没有收到确定结果。程序不会自动重发这类消息，
以免出现连续刷屏。持久收件箱、游标、会话令牌和发件箱位于
`.\data\ilink\ilink_state.db`。

iLink 返回会话失效时，机器人会停止并要求重新运行 `-ILinkLogin`，不会悄悄切回桌面自动化。

## 显式切回 UIA

把 `wechat_bot_config.json` 中的模式改回：

```json
"transport": {
  "mode": "uia"
}
```

然后重启。UIA 代码和依赖仍然保留，但不会由 iLink 故障自动触发。

## Git 回退点

升级前完整版本：

```text
commit [historical revision]
tag desktop-uia-baseline-20260716
```

Transport 重构后的中间回退点：

```text
commit [historical revision]
tag ilink-phase1-transport
```
