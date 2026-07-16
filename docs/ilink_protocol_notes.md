# 腾讯 ClawBot iLink 协议核对记录

> 本文是实现依据，不是对公网 API 稳定性的承诺。协议来自腾讯官方源码固定版本，
> 后续升级官方版本时必须重新核对差异。

## 1. 固定来源

- 官方仓库：`https://github.com/Tencent/openclaw-weixin`
- package：`@tencent-weixin/openclaw-weixin`
- 版本：`2.4.6`
- commit：`cef0bfc390393f716903e16d50408118047f87e0`
- commit 时间：`2026-06-25T14:50:12+08:00`
- 本地只读镜像：`.reference/openclaw-weixin`（被 Git 忽略）
- 许可证：MIT

主要核对文件：

- `src/api/api.ts`
- `src/api/types.ts`
- `src/auth/login-qr.ts`
- `src/auth/accounts.ts`
- `src/monitor/monitor.ts`
- `src/messaging/inbound.ts`
- `src/messaging/send.ts`
- `src/cdn/aes-ecb.ts`
- `src/cdn/cdn-upload.ts`
- `src/cdn/upload.ts`
- `src/channel.ts`

官方 README 有两处与当前实现不一致：README 写“所有接口均为 POST”，但二维码状态
实际为 GET；README 的 CDN 步骤写 PUT，但当前源码实际为 POST。实现以固定 commit 的
源码和测试为准。

## 2. 基础地址与公共元数据

- 登录申请固定地址：`https://ilinkai.weixin.qq.com`
- 常规 API 地址：扫码确认响应里的 `baseurl`；缺失时回退登录固定地址。
- CDN 默认地址：`https://novac2c.cdn.weixin.qq.com/c2c`
- `iLink-App-Id`：`bot`
- `iLink-App-ClientVersion`：版本号按 `(major << 16) | (minor << 8) | patch`
  编码；`2.4.6` 为 `132102`。
- `base_info.channel_version`：`2.4.6`
- `base_info.bot_agent`：官方默认 `OpenClaw`。本项目使用符合官方清洗规则的
  `MoonBot/1.0`，仅用于观测，不参与鉴权或路由。

登录后的 JSON POST 请求头：

```text
Content-Type: application/json
AuthorizationType: ilink_bot_token
Authorization: Bearer <bot_token>
X-WECHAT-UIN: <随机 uint32 的十进制字符串再做 base64>
iLink-App-Id: bot
iLink-App-ClientVersion: 132102
```

无 token 的二维码申请仍带 `Content-Type`、`AuthorizationType`、`X-WECHAT-UIN` 和
iLink 两个 header，只省略 `Authorization`。二维码状态 GET 只带两个 iLink header。
官方还支持可选 `SKRouteTag`，本项目第一版不配置该私有路由字段。

## 3. 扫码登录

### 3.1 申请二维码

```http
POST /ilink/bot/get_bot_qrcode?bot_type=3
```

请求：

```json
{
  "local_token_list": []
}
```

重新绑定时可放入本机最近的有效 `bot_token`，官方最多发送 10 个，用于让服务端识别
`binded_redirect`，避免重复绑定。

响应：

```json
{
  "qrcode": "opaque-status-key",
  "qrcode_img_content": "content-rendered-as-qr"
}
```

展示给用户扫描的是 `qrcode_img_content`；轮询状态使用 `qrcode`。

### 3.2 轮询状态

```http
GET /ilink/bot/get_qrcode_status?qrcode=<urlencoded>
GET /ilink/bot/get_qrcode_status?qrcode=<urlencoded>&verify_code=<urlencoded>
```

官方客户端 read timeout 为 35 秒，网络/网关错误视为 `wait` 后继续。状态：

| status | 行为 |
|---|---|
| `wait` | 继续轮询 |
| `scaned` | 已扫码，继续等待确认 |
| `need_verifycode` | 从终端读取手机显示的数字，下一次轮询携带 |
| `verify_code_blocked` | 清除验证码并刷新二维码，最多有限次数 |
| `expired` | 刷新二维码，官方最多 3 次 |
| `scaned_but_redirect` | 使用 `redirect_host` 组成 `https://<host>`，后续状态轮询改到该地址 |
| `binded_redirect` | 已绑定本端；没有新凭据，继续使用本地已有凭据 |
| `confirmed` | 取得并保存凭据 |

确认响应可包含：

```json
{
  "status": "confirmed",
  "bot_token": "secret",
  "ilink_bot_id": "...@im.bot",
  "baseurl": "https://...",
  "ilink_user_id": "...@im.wechat"
}
```

本项目凭据文件保存 `bot_token`、原始 `ilink_bot_id`、`base_url`、扫码者
`ilink_user_id`、保存时间和协议 revision。写入采用临时文件加 `os.replace`。

## 4. getUpdates 长轮询

```http
POST /ilink/bot/getupdates
```

请求：

```json
{
  "get_updates_buf": "",
  "base_info": {
    "channel_version": "2.4.6",
    "bot_agent": "MoonBot/1.0"
  }
}
```

响应：

```json
{
  "ret": 0,
  "msgs": [],
  "get_updates_buf": "opaque-base64-or-string",
  "longpolling_timeout_ms": 35000
}
```

事实与设计结论：

- `get_updates_buf` 是服务端给出的不透明完整上下文，下一次原样回传；不自行解析或
  自增。
- 官方插件在取得响应后先把新 buf 写文件，再逐条处理消息。该顺序在处理过程中崩溃
  可能造成消息丢失。本项目不照搬，而是在一个 SQLite 事务里同时写 inbox、最新
  peer token 和新 buf。
- 回传 buf 很可能具有确认/续传作用，但官方源码没有给出更强的 ack 合同。事务性
  inbox 让客户端在“buf 已前移”的同时已经拥有消息副本。
- 服务端可下发下一次长轮询 timeout；客户端仍配置略高于服务器等待时间的 read
  timeout。
- read timeout 是正常空轮询，不应记为业务失败。

## 5. 入站消息结构与去重

`WeixinMessage` 当前字段：

```text
seq, message_id, from_user_id, to_user_id, client_id,
create_time_ms, update_time_ms, delete_time_ms,
session_id, group_id, message_type, message_state,
item_list, context_token, run_id
```

- `message_id` 在官方 README 中称“消息唯一 ID”，类型为 JSON number。
- `seq` 为消息序列号，类型为 JSON number。
- 官方没有声明唯一性的跨账号范围，也没有实现持久去重。
- JavaScript number 可能无法无损表达大于 `2^53-1` 的整数；Python JSON 可保留 int，
  但数据库中仍以规范化十进制文本存储，避免 SQLite INTEGER 范围或精度问题。

本项目事件键：

1. 有 `message_id`：`mid:<canonical message_id>`，数据库主键再与 `account_id` 组合。
2. 缺 `message_id` 但有 `seq`：`seq:<seq>:<from_user_id>:<session_id>`。
3. 两者都缺失：对稳定规范化后的原始消息 JSON 做 SHA-256，键为 `sha256:<digest>`。

`seq` 只作为诊断与同批次辅助顺序，不单独假定全局唯一。数据库另存接收批次和批内
序号，dispatcher 以本地自增 id 保持确定顺序。

只处理 `message_type=1` 的用户消息；未知或 bot 类型保留 raw JSON 并标记 skipped，
避免意外回复自己消息。文本 item type 为 1；第一版对其他媒体只返回既有“不支持”
提示，发送图片阶段不影响入站媒体下载。

## 6. context_token

官方源码明确注释：token 由每条 `getupdates` 消息签发，出站发送时原样回传。官方
实现也把 account+user 的最新 token 持久化，用于 cron 等主动出站。

已从源码确认：

- `sendmessage` 响应只有 `ret/errmsg`，不返回新 token。
- 官方同一条回复中的文本 caption 与媒体会以多个独立请求发送，并重复使用同一个
  token 和同一个 `run_id`。
- 官方回复 dispatcher 的多次 deliver 也重复使用触发消息的 token。

因此本项目允许一个被动回复组的多个气泡重复使用触发事件 token；每个气泡使用独立
`client_id`，整组共用 `run_id/group_id`。

仍保持更严格的业务规则：

- 被动回复使用事件自身 token，不读取后来消息覆盖后的 latest token。
- 主动消息只使用该 peer 持久化的 latest token。
- token 过期时间未在官方源码公开，主动发送属于 best effort。
- 不存在 token 时，官方会警告后仍尝试发送；本项目第一版主动路径选择不发并记录
  原因，避免无上下文滥发。真实测试证实无 token 主动发送可用后再放宽。

## 7. sendMessage

```http
POST /ilink/bot/sendmessage
```

文本请求：

```json
{
  "msg": {
    "from_user_id": "",
    "to_user_id": "<peer @im.wechat>",
    "client_id": "moonbot:<timestamp>-<random>",
    "message_type": 2,
    "message_state": 2,
    "item_list": [
      {"type": 1, "text_item": {"text": "你好"}}
    ],
    "context_token": "<trigger token>",
    "run_id": "<reply group uuid>"
  },
  "base_info": {
    "channel_version": "2.4.6",
    "bot_agent": "MoonBot/1.0"
  }
}
```

响应只有：

```json
{"ret": 0, "errmsg": ""}
```

- 官方为每条出站生成唯一 `client_id`，格式是前缀、毫秒时间和 4 字节随机 hex。
- 源码和 README 均未声明 `client_id` 是服务端幂等键，也没有用同一个 client id
  自动重试的实现。
- 所以本项目持久化 `client_id`，但不能据此宣称 exactly-once。
- HTTP 成功且 `ret=0` 才是明确成功。
- connect 阶段确定未发送可用相同 `client_id` 有限重试；请求可能已经写出但响应
  丢失时标记 `send_unknown`，禁止自动重发。
- 未知非零 `ret` 默认不可重试，直到有官方依据或真实测试证明。

## 8. getConfig、typing 与在线通知

### getConfig

```http
POST /ilink/bot/getconfig
```

```json
{
  "ilink_user_id": "<peer>",
  "context_token": "<optional>",
  "base_info": {}
}
```

成功响应包含 base64 `typing_ticket`。官方按用户缓存，成功后在 24 小时内随机刷新，
失败指数退避。本项目可用 SQLite/内存短期缓存；typing 失败不能阻断正文。

### sendTyping

```http
POST /ilink/bot/sendtyping
```

状态 `1` 表示正在输入，`2` 表示取消；正文生成期间官方每 5 秒 keepalive。

### notifyStart / notifyStop

```http
POST /ilink/bot/msg/notifystart
POST /ilink/bot/msg/notifystop
```

请求只含 `base_info`。官方把这两个通知视为 best effort，失败只警告。项目启动 poller
前发 start，正常停机取消 poller 后发 stop。

## 9. 会话和错误语义

官方当前唯一明确分类的业务错误码是 `-14`：stale/expired bot token。它既可能出现在
`ret`，也可能出现在 `errcode`。官方插件暂停账号一小时后再试；本项目更明确地进入
`SESSION_INVALID`，停止 API 循环并要求重新扫码，不自动切到 UIA。

官方没有公开完整错误码表。因此第一版策略：

- `ret=0`：成功。
- `ret=-14` 或 `errcode=-14`：凭据失效，需要重新登录。
- 其他非零业务码：明确失败、默认不重试，完整脱敏记录。
- DNS/TCP connect failure 且可以证明请求未送达：有限退避重试。
- read timeout、响应中断、HTTP 5xx：对 getupdates 可重试；对 sendmessage 结果可能
  不确定，进入 `send_unknown`。
- HTTP 4xx：明确失败，不重试；401/403 同时提示凭据可能无效，但不伪造业务码。

日志必须遮蔽 `Authorization`、`bot_token`、`context_token`、二维码状态 key 和 CDN
加密参数。

## 10. 媒体上传与图片发送

当前官方发送流程：

1. 读取明文。
2. `rawsize` 为明文字节数，`rawfilemd5` 为小写 hex MD5。
3. 随机生成 16 字节 `filekey`（hex）和 16 字节 AES key。
4. AES-128-ECB + PKCS#7 padding；密文大小为
   `ceil((rawsize + 1) / 16) * 16`。
5. 调 `getuploadurl`，图片 `media_type=1`，`no_need_thumb=true`，`aeskey` 传 hex。
6. 优先使用响应 `upload_full_url`；缺失时用 `upload_param` 拼 CDN URL。
7. 对目标 URL 做 `POST`，`Content-Type: application/octet-stream`，body 为密文。
8. CDN HTTP 200，并从响应 header `x-encrypted-param` 取得下载参数。
9. 图片 item 的 `media.encrypt_query_param` 放该参数，`media.aes_key` 放 AES key 的
   base64，`encrypt_type=1`，`mid_size` 放密文字节数。

`getuploadurl`：

```http
POST /ilink/bot/getuploadurl
```

关键请求字段：

```text
filekey, media_type, to_user_id,
rawsize, rawfilemd5, filesize,
no_need_thumb, aeskey, base_info
```

响应可含 `upload_full_url`、`upload_param`、`thumb_upload_param`。默认 CDN 拼接：

```text
https://novac2c.cdn.weixin.qq.com/c2c/upload
  ?encrypted_query_param=<urlencoded upload_param>
  &filekey=<urlencoded filekey>
```

图片 sendmessage item：

```json
{
  "type": 2,
  "image_item": {
    "media": {
      "encrypt_query_param": "<x-encrypted-param>",
      "aes_key": "<base64 16-byte key>",
      "encrypt_type": 1
    },
    "mid_size": 12352
  }
}
```

官方每次生成新 filekey/key 并上传，没有媒体引用缓存。第一版保持相同行为。

`video_ocr` 已安装 `pycryptodome`（可导入 `Crypto`），因此 AES 不需要新增 crypto
依赖；实现使用 `Crypto.Cipher.AES.MODE_ECB` 和 PKCS#7 padding。Pillow 已安装。

## 11. 环境核对

- Python：`3.10.19`
- httpx：`0.28.1`
- `Crypto` / pycryptodome：`3.23.0`
- Pillow：已安装
- qrcode：`8.2`
- 旧 UIA 所需的 `wxauto`、`pyperclip`、`uiautomation`、`pywin32` 和 `comtypes`
  也已安装到 `video_ocr`，用于保留显式回退能力。

依赖修复必须使用：

```powershell
& 'C:\Users\ExampleUser\anaconda3\envs\video_ocr\python.exe' -m pip install ...
```

不得用 base Python。`requirements-wechat.txt` 与 `requirements-ilink.txt` 已全部安装到
`video_ocr`；iLink 第一版无需 requests/websockets/额外 crypto 库。完整测试已在该环境通过。

## 12. Phase 0 假设闭环

| 假设 | 结论 | 实现调整 |
|---|---|---|
| A1 buf 语义 | 已确认是不透明、原样回传的完整同步上下文；精确 ack 时机未公开 | inbox+buf 同事务；真实 dry-run 再验证重放 |
| A2 幂等/token | `client_id` 存在但幂等性未声明；响应无新 token；官方同 token 多次发送 | 保留 send_unknown；同组可复用触发 token |
| A3 错误码 | 仅 `-14` 有官方明确语义，完整表未公开 | 未知业务错误默认不重试 |
| A4 媒体 | key、padding、POST、header 与 item 结构已由源码确认 | 每次上传，无缓存 |
| A5 token 有效期 | 未公开 | 主动消息 best effort，必须有 latest token |
| A6 user id 稳定性 | 官方按 account+user 持久 token，并用它做 cron 路由；跨重新绑定仍需真测 | identity map 持久化，扫码后核对 |
| A7 身份模型 | bot id 以 `@im.bot` 结尾，用户 id 以 `@im.wechat` 结尾，是独立机器人通道 | 禁止自动 UIA fallback；过滤非 USER 入站 |
| A8 环境 | Python/httpx/Crypto 已确认；UIA 依赖缺失 | 仅在 video_ocr 补依赖并跑全测试 |
| A9 消息唯一性 | README 称 message_id 唯一，但未声明跨账号范围 | 主键 account+event_key，缺字段时分级 fallback |

Phase 0 的源码研究门禁已通过。仍标为“真测”的项目不会阻塞 Transport 纯重构、登录
和 dry-run；它们会在对应真实验收阶段闭环，未闭环前不放宽可靠性策略。
