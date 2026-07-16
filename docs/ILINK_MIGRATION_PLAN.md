# iLink 直连迁移架构与实施流程

> 状态：Claude Fable 5 提出架构，Codex 审核修订，2026-07-16 达成实施基线。

## 1. 目标与边界

把当前依赖桌面微信 UI Automation 的消息传输层升级为腾讯 ClawBot iLink
HTTP/JSON 链路，不安装完整 OpenClaw。模型、LoRA、长期记忆、Conversation
Agent、多气泡、主动聊天和表情图片能力继续复用。

新链路必须满足：

- 不移动鼠标，不使用剪贴板，不抢占微信或终端窗口焦点。
- `ilink` 与 `uia` 只能显式选择，修改配置后重启生效，禁止自动降级。
- ClawBot 会话是独立机器人会话，不假定它与原来的好友聊天是同一通道。
- 收取消息按 at-least-once 设计，使用持久化 inbox 去重和恢复。
- 在协议没有幂等键时，不承诺 exactly-once 发送；发送结果不确定时宁可停发，
  不盲目重试造成连发。
- 被动回复始终使用触发它的入站消息自己的 `context_token`；最近 token 只可用于
  主动消息。
- 所有新增 pip 依赖只能安装到
  `C:\Users\ExampleUser\anaconda3\envs\video_ocr`，禁止写入 base。

## 2. 回退基线

- 基线 commit：`[historical revision] chore: snapshot desktop WeChat bot before iLink migration`
- 基线 tag：`desktop-uia-baseline-20260716`
- 基线测试：原有 32 个单元测试全部通过。
- 当前分支：`main`

如迁移需要整体回退，以该 tag 创建恢复分支；实施阶段不删除旧 UIA 后端。

## 3. 协商与审核结论

Claude 第一版提出 Transport 抽象、iLink 客户端、SQLite 状态库和阶段式迁移。
Codex 审核后要求并由 Claude 在第二版采纳以下修正：

1. 游标、入站事件和最近 token 必须在同一个 SQLite 事务中持久化。不能先提交
   游标、再仅靠内存队列分发，否则崩溃会丢消息。
2. 引入 durable inbox/outbox。出站状态至少包含 `pending`、`sending`、`sent`、
   `failed`、`send_unknown`、`canceled`。
3. 若请求可能已经到达服务端但响应丢失，状态必须是 `send_unknown`，停止该组剩余
   气泡且禁止自动重发。
4. 被动回复绑定触发事件的 token；主动消息才读取该用户最新 token。
5. 取消 `auto` 和 `fallback_to_uia`，避免把 ClawBot 消息错误发到好友会话。
6. 长轮询使用独立 asyncio 线程和 `httpx.AsyncClient`，通过取消任务终止挂起请求；
   不依赖跨线程关闭同步 Session。
7. 消息主键以官方源码确认的 `message_id` / `seq` 为准，不虚构 `update_id`。
8. Windows 上 `chmod 600` 不构成安全保证。凭据主要通过 Git ignore 隔离，ACL 仅
   best effort。
9. 媒体引用是否可复用未证实前，每次重新上传，不实现缓存。

## 4. 目标架构

```text
wechat_bot.py
  -> Transport (中立接口)
     -> UIATransport -> Weixin4Client / wxauto
     -> ILinkTransport
          -> ILinkPoller (async long poll)
          -> ILinkReceiver (事务写 inbox + cursor + peer context)
          -> ILinkDispatcher (领取持久事件)
          -> ModelWorker / ConversationAgent / MemoryStore
          -> durable outbox -> ILinkSender
          -> ILinkMedia (后续阶段)
```

计划文件：

```text
transport/
  __init__.py
  base.py              # Transport 协议、中立消息与发送结果
  uia_adapter.py       # 旧 UIA 后端薄适配
  rate_limiter.py      # 共享的用户级/全局限速

ilink/
  __init__.py
  client.py            # 短请求 HTTP/JSON API
  poller.py            # AsyncClient 长轮询与可取消停机
  auth.py              # 扫码、凭据原子保存、会话验证
  store.py             # inbox/outbox/cursor/context SQLite
  receiver.py          # update batch 的原子落库
  dispatcher.py        # 领取、恢复、过期处理
  sender.py            # outbox 状态机
  media.py             # AES/CDN，协议确认后实施
  transport.py         # ILinkTransport 组装

identity_map.py        # iLink user id <-> 原会话键（例如 demo-contact）
docs/ilink_protocol_notes.md
requirements-ilink.txt
```

`conversation_agent.py`、`memory_store.py` 和 `inference.py` 不感知具体微信传输方式。
身份映射必须继续把原备注名作为 memory/session 的 canonical key，避免历史记忆断层。

## 5. 可靠性设计

### 5.1 入站事务

一次 `getupdates` 返回后，在同一事务里：

1. `INSERT OR IGNORE` 每条消息到 `inbound_events`。
2. 更新该 peer 的 `latest_context_token`，仅供主动消息。
3. 保存服务端返回的 `get_updates_buf`。
4. 提交后唤醒 dispatcher。

内存队列只负责唤醒，不是消息真相来源。崩溃发生在提交前，服务端可重放；发生在
提交后，dispatcher 可从 inbox 恢复。

### 5.2 入站状态

```text
pending -> processing -> reply_ready -> sending -> sent
                    \-> skipped / failed / send_unknown
```

- 启动时继续处理 `pending`。
- `processing` 且从未产生可能已发送的 outbox，可退回 `pending`。
- 对超过配置时效的旧 `pending`，默认标记 `skipped`，避免重启后回复很久以前的消息。
- `sending` 在进程崩溃后必须恢复为 `send_unknown`，不能自动再发。

### 5.3 出站状态

模型生成完成后，用一个事务写入整组气泡的 outbox，并把入站事件置为
`reply_ready`。每个气泡发送前先落盘为 `sending`。

- 明确成功：`sent`。
- 明确且可重试的失败：只按官方错误码白名单有限重试。
- 请求确定尚未连上服务端：允许安全重试。
- 请求可能已被服务端接收，但客户端没拿到结果：`send_unknown`。
- 一组中出现 `failed` 或 `send_unknown` 后，剩余气泡置为 `canceled`。
- `send_unknown` 只报告给用户人工核对，不自动清理或重发。

因此目标语义是：入站 at-least-once，出站优先 at-most-once。只有官方协议证实存在
服务端幂等键后，才允许升级安全重试语义。

## 6. context_token 规则

- 每个 `InboundMessage` 保存自己的 `context_token`。
- token 随 `ModelTask -> BotReply -> outbound_messages` 传递。
- 模型生成期间收到的新消息不能替换旧任务的 token。
- 主动消息没有触发事件，才查询 `peer_context.latest_context_token`。
- 被动 token 失效时不改用 latest token 补发，避免把回复挂到错误上下文。
- 多气泡是否可以重复使用同一 token、是否要使用上一条响应返回的新 token，必须以
  官方源码和真实测试为准。

## 7. 长轮询与停机

- poller 在独立线程内运行 asyncio event loop。
- 使用现有 `httpx 0.28.1` 的 `AsyncClient`。
- `stop()` 使用 `loop.call_soon_threadsafe(task.cancel)`；退避等待也必须可取消。
- `finally` 中关闭 AsyncClient 并结束 event loop。
- 正常停机目标：挂起长轮询在 stop 后 2 秒内退出；线程 join 最长 5 秒，超时记录
  ERROR，但 daemon 线程不能卡住整个进程。
- 网络错误在 poller 内指数退避；会话失效上报状态机处理，不清空 inbox、游标或
  outbox。

## 8. 配置原则

配置只允许：

```json
{
  "transport": {
    "mode": "uia",
    "ilink": {
      "credentials_file": "data/ilink/credentials.json",
      "state_database_file": "data/ilink/ilink_state.db",
      "long_poll_read_timeout_seconds": 35,
      "send_min_interval_seconds": 1.0,
      "max_sends_per_minute": 6,
      "stale_pending_hours": 2,
      "peers": {
        "demo-contact": { "user_id": "" }
      }
    }
  }
}
```

默认迁移期间保持 `uia`。只有 iLink 文本链路通过真实测试后才由用户显式改为
`ilink`。登录失败不得自动启动 UIA。

凭据和运行状态位于 `data/ilink/`，该目录必须被 Git 忽略。凭据写入采用临时文件
加 `os.replace`。Windows ACL 收紧为 best effort，不把它描述成绝对安全保证。

## 9. 分阶段实施流程

任何阶段的测试门禁未通过，不进入下一阶段。

### Phase 0：官方协议核对

入口：本文件完成。

工作：读取 Tencent/openclaw-weixin 当前官方源码（核对时为 `2.4.6`），固定 revision，记录 endpoint、
headers、`base_info`、登录、updates、发送、错误码、媒体字段和 token 语义。核实
`video_ocr` 的 Python、httpx 和 crypto 依赖。

产物：`docs/ilink_protocol_notes.md`。

退出条件：游标语义、去重主键、发送幂等性、token 消耗/续链、错误码分类均有源码
依据；不确定项必须明确留为真实链路试验，不能凭猜测实现。

### Phase 1：Transport 纯重构

入口：Phase 0 完成。

工作：创建中立 Transport、UIA adapter、共享限速器；主循环改用中立消息结构。

退出条件：`video_ocr` 中全部原测试通过，UIA 真机完成收一条/回一条/多气泡冒烟，
行为不变。此阶段打可回退 tag。

### Phase 2：iLink 客户端和扫码登录

工作：客户端、登录状态机、凭据原子存储、`--ilink-login`，不加载模型。

退出条件：fake API 单测通过；凭据路径确认被 Git 忽略；真实扫码、`getconfig` 和
重启免扫码通过。

### Phase 3：只读收取链路

工作：poller、store、receiver、只读 dispatcher、`--ilink-listen-dry-run`。

退出条件：重复投递、事务崩溃点、重启恢复、500 退避、会话失效、挂起长轮询 stop
均通过自动测试；真实 dry-run 证明重启不丢不重。

### Phase 4：文本收发和 outbox

工作：ILinkTransport、sender、`--outbox-report`，把 message id/context token 贯穿
模型任务和回复。

退出条件：outbox 全状态测试通过；真实单 peer 文本、命令、多气泡、限速通过；人为
断网时出现 `send_unknown` 但不连发。

### Phase 5：typing 与气泡节奏

退出条件：typing 失败不影响正文，真实聊天节奏通过人工验收。

### Phase 6：图片媒体

工作：根据官方协议实现 AES 和 CDN 上传，每次完整上传，不缓存引用。

退出条件：AES 已知向量、上传 stub 和真实 `/表情测试 开心` 均通过。

### Phase 7：主动聊天

退出条件：只走 latest token；token 缺失或失效时不发、不崩溃并进入既有失败调度；
真实 `/主动一次` 通过。

### Phase 8：默认切换与观察

工作：用户确认后默认模式改为 `ilink`，文档保留显式切回 UIA 的步骤。

退出条件：会话失效后重新扫码恢复且记忆/游标完好，整晚运行稳定；一周无高优先级
故障后再考虑是否精简旧依赖，但当前不删 UIA 代码。

## 10. 测试门禁总表

自动测试至少覆盖：

- inbox 事务提交前/后故障和持久去重。
- pending/processing/reply_ready/sending 的重启恢复。
- outbox 所有状态以及 `send_unknown` 永不自动重试。
- 被动事件 token 与主动 latest token 隔离。
- 长轮询取消和 2 秒停机目标。
- 登录凭据原子写入。
- 共享限速和部分气泡失败。
- 本地 HTTP stub 的重复 updates、500、超时、断连、会话失效。
- 媒体阶段的 AES 已知向量和上传协议。

真实链路按阶段执行：

1. 扫码登录、getconfig、重启免扫码。
2. dry-run 收消息和重启续传。
3. 文本、命令、多气泡、限速、断网不连发。
4. 图片表情。
5. 主动一次与坏 token。
6. 会话失效和重新登录恢复。
7. 整晚运行观察。

## 11. Phase 0 必须闭环的问题

- `get_updates_buf` 是不透明透传值还是可解析游标，何时视为 ack？
- `message_id` 与 `seq` 的唯一性范围是什么，持久去重主键如何组成？
- `sendmessage` 是否存在客户端幂等键？
- 一个 context token 能否发送多条，响应是否产生新 token？
- 官方错误码中哪些明确可重试，哪些表示 token 或会话失效？
- context token 有效期和主动消息能力边界是什么？
- `from_user_id` 是否跨重登录稳定，是否存在自己消息的回显？
- 图片 AES key、padding、上传方法和消息引用的精确结构是什么？
- CDN 引用能否跨消息复用？未证实前保持无缓存。

这些问题的答案以固定 revision 的官方源码和真实链路观察为准，第三方文章只可作为
线索，不作为实现依据。
