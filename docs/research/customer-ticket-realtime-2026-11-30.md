# 客户工单页实时更新选型（2026-11-30）

已确认的首版范围是客户工单页。客户连在 API 实例 A 时，实例 B 发布的回复也要自动出现。断线时保留已显示的会话，短暂断线自动重连，持续失败时显示连接状态和手动刷新入口。

## 会话与实时通知的边界

PostgreSQL 保存工单和客户可见会话。客户发消息、系统发布自动回复、支持人员发布人工回复都经过现有业务规则。工单地址的凭据只授权这一张工单。等待自动回复到期时，页面结束等待显示。此后仍可收到符合发布条件的迟到文档回复或人工回复。支持入口里的草稿、分流和待人工处理状态继续由后端过滤。[工单地址规则](../adr/0012-customers-use-an-unguessable-ticket-address.md) · [迟到回复规则](../adr/0011-a-late-quoted-reply-publishes-only-before-a-person-takes-over.md) · [客户读取接口](../../api/http/app.py#L256)

建议实时通道只承担更新通知，载荷仅包含不可直接识别客户的通道标识或会话版本。浏览器继续从同源工单接口获取会话，订阅就绪后立即补读，重连后也补读。请求进行中若又收到通知，合并为一次后续读取。用持久化的会话版本识别旧响应和重复事件，避免用现有的消息条数比较判断新旧，因为会话的纠正也可能减少条数。[当前客户刷新实现](../../web/app/customer/desk.tsx#L104) · [客户会话读取](../../api/tickets/inbox.py#L307)

客户读接口当前会按最后一条客户消息计算等待时限，因此时间经过本身也会改变客户看到的状态。推送改造应保留这一点。可以在读取快照时给出等待截止时间，让浏览器在截止时结束等待显示，并继续接收之后的会话更新。这里的计时器只影响等待提示。[等待状态计算](../../api/tickets/inbox.py#L167)

## 投递方案

| 方案 | 能交给供应商的工作 | 项目侧要交付的工作 |
| --- | --- | --- |
| 自建 SSE + PostgreSQL `LISTEN/NOTIFY` | 两个 API 实例之间的通知由现有数据库传递。浏览器使用标准 `EventSource`。 | 业务变更和通知同事务提交。每个 API 进程维护数据库监听会话和本地订阅，监听失联时重建并让浏览器补读。验证代理无缓冲、心跳能穿透闲置超时，并监控长连接与恢复。 [PostgreSQL LISTEN](https://www.postgresql.org/docs/current/sql-listen.html) · [PostgreSQL NOTIFY](https://www.postgresql.org/docs/current/sql-notify.html) · [WHATWG SSE](https://html.spec.whatwg.org/multipage/server-sent-events.html) |
| Pusher Channels | 私有频道、WebSocket 连接生命周期与重连。服务端可通过 HTTP API 发布事件。 | 后端核对工单凭据，为指定工单的私有频道签发订阅授权。订阅成功和重连后补读。用持久化待发记录跨过数据库提交与外部发布之间的失败窗口。 [频道授权](https://pusher.com/docs/channels/server_api/authorizing-users/) · [连接状态](https://pusher.com/docs/channels/using_channels/connection/) · [HTTP API](https://pusher.com/docs/channels/library_auth_reference/rest-api/) |
| Ably Pub/Sub | 托管连接和自动重连，支持按频道与权限签发令牌，约两分钟的连续恢复窗口。 | 后端给浏览器签发仅可订阅指定频道的短期令牌。首连、订阅重新建立时补读。外部发布也要处理提交与投递的失败窗口。 [权限](https://ably.com/docs/auth/capabilities) · [连接恢复](https://ably.com/docs/platform/architecture/connection-recovery) · [频道状态](https://ably.com/docs/channels/states) |
| 腾讯云 IM Web SDK | 提供单聊、群聊、消息接收及历史能力。服务端也可发送只投递给在线用户的自定义单聊消息。 | 若只做更新通知，服务端验证工单地址后仍需维护工单与 IM 身份的映射，签发 UserSig，处理续期并验证多标签页行为。浏览器只把可信服务端发来的通知当作补读信号。若以后把 IM 用作完整消息系统，还要确定身份、会话成员、历史保留与工单审计的边界。 [Web SDK](https://cloud.tencent.com/document/product/269/37411) · [服务端单聊](https://intl.cloud.tencent.com/zh/document/product/1047/34919) · [Web 登录与事件](https://intl.cloud.tencent.com/zh/document/product/1047/47967) |
| Intercom 或 Zendesk | 接入客户已有客服工作台、客服渠道和流程。Zendesk Sunshine Conversations 可通过 API 和 Webhook 管理对话及自定义机器人衔接。 | 为外部对话和本地工单建立映射，明确哪边接受人工回复，并对回调做鉴权、去重与防止回传循环。适合客户已经有该客服平台的交付。 [Zendesk Messaging](https://developer.zendesk.com/documentation/conversations/) · [Intercom Conversations API](https://developers.intercom.com/docs/references/rest-api/api.intercom.io/conversations) |

对本项目而言，自建 SSE 已能覆盖已确认的产品行为，故障域集中在已有数据库、API 和部署代理。Pusher 和 Ably 的价值在于托管浏览器长连接。选型要同时验证实际部署拓扑、目标客户网络、可用地域与合规，以及并发连接、消息数和重连等用量口径。仓库目前给出了本地 Uvicorn 启动和 Next.js API 转发，实际生产代理的限制要在部署环境核实。[运行说明](../../README.md) · [前端 API 转发](../../web/next.config.ts)

采用外部供应商时，建议工单更新和一条待发通知同事务提交。后台投递负责失败退避、告警和成功标记。供应商受理后进程崩溃仍可能让同一条通知再次发送，前端按版本重复读取同一会话应当安全。若使用 `LISTEN/NOTIFY` 作为内部通道，则在写入事务内发送通知，监听重建后先让客户端补读，覆盖监听会话离线期间的缺口。[事务发件箱](https://docs.aws.amazon.com/prescriptive-guidance/latest/cloud-design-patterns/transactional-outbox.html) · [PostgreSQL 监听建立顺序](https://www.postgresql.org/docs/current/sql-listen.html)

## Upwork 的客户需求样本

以客户发布的原始需求为证据。关键词检索和公开职位页只构成定性样本，样本中的点名、现有使用和已部署情况各自以原帖为准。样本无法估计全站份额，也无法从无匹配推断无人采用。

- **客服平台。** 一家已经用 Intercom 做全天在线客服的客户，需要接 CRM、后台和知识库工作流。另一家已有 Zendesk 与自研 AI，希望用 Sunshine Conversations 和 Webhook 做交接。这两条最接近本项目的客服业务。[Intercom 集成需求](https://www.upwork.com/freelance-jobs/apply/Intercom-specialist_~022091910515207053952/) · [Zendesk 与自研 AI](https://www.upwork.com/freelance-jobs/apply/Zendesk-Setup-Integration-Specialist_~022095696159006080041/)
- **实时传输。** 一个已有的 Laravel 产品把 Pusher 用于实时通知。另一条实时消息职位把 Pusher、Ably、Socket.IO 和其他方案作为候选。前者是明确的现有采用，后者是接受候选技术的信号。[Laravel 产品上线需求](https://www.upwork.com/jobs/~022126580592364234630) · [实时消息架构需求](https://www.upwork.com/jobs/~022125121143874627720)
- **语音和短信。** Twilio 样本集中在外呼、短信、语音或 CRM 集成。这一类客户需求可以指导后续渠道接入，无法据此判断他们对网页工单实时传输的偏好。[Twilio CRM 需求](https://www.upwork.com/jobs/~022127107759862982534)
- 按 Sendbird、GetStream 和 Tencent Cloud Chat 搜索时，本次没有取得可核实的客户职位样本。三者的市场认可度由此仍无法比较。

## 首版决策

保留现有客户工单页、支持入口和 PostgreSQL 会话记录。把实时交付定义为按工单隔离的更新通知。已提交的客户可见变更推进会话版本。受影响的浏览器收到信号后从业务 API 补读。通知不带消息正文、客户身份、工单地址里的凭据或支持入口内部数据。

首版已定为 **自建 SSE + PostgreSQL**，覆盖客户工单页。使用同源连接和已有数据库即可交付当前范围。需要托管长连接时可评估 Ably Pub/Sub 或 Pusher Channels。需要完整站内聊天或客户已有腾讯云 IM 时可评估腾讯方案。Intercom 和 Zendesk 作为客户已有客服系统的集成选项。[首版 ADR](../adr/0014-customer-ticket-updates-use-sse-and-postgresql.md)

运营指标优先覆盖 SSE 连接、数据库监听恢复、重连补读成功率和提交到页面显示的耗时。后续若接入托管服务，再监控其待发记录积压与投递错误。通知持续失败时，已保存的回复仍可通过同源读取接口和手动刷新查看。

## 生产验收建议

- 客户连到实例 A，支持人员经实例 B 发布回复，两个打开同一工单的标签页都自动更新。顺带验证其他工单收不到通知。
- 落库前回滚、重复通知、乱序响应以及通知到达时已有 GET 在途，都不会让客户端显示错误或过期的会话。等待提示按时结束，之后的迟到回复仍能自动出现。
- 浏览器离线期间连续产生两条回复，重连后一次补读即可看到完整会话。重启实时监听但保留浏览器连接也应恢复。持续失败时仍可看到旧会话和手动刷新入口。
- 通过实际入口代理验证 SSE 数据及时到达、空闲时没有周期会话 GET、关闭工单页会释放订阅。托管方案则验证目标网络访问、订阅令牌权限、供应商故障时的待发积压和恢复。 [WHATWG 心跳说明](https://html.spec.whatwg.org/dev/server-sent-events.html#authoring-notes) · [Nginx 响应缓冲](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_buffering)
