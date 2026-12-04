# 双支持人员人工接手走查

可复跑清单，对应 [#47](https://github.com/raingxm/rtc-support-to-sales-inbox/issues/47)。两名支持人员各用自己的访问令牌。客户入口不登录。

## 准备

在 `.env` 里给两名支持人员各设一个令牌。名字和令牌换成当次走查使用的值。

```dotenv
RTC_SUPPORT_STAFF=Support A=token-a,Support B=token-b
```

设置 `DATABASE_URL`，这样走查可以在重启 API 后核对操作历史。按仓库说明启动 FastAPI 和 Next.js。打开支持入口 `http://127.0.0.1:3000`，另开一个客户入口 `http://127.0.0.1:3000/customer`。

两名支持人员用两个浏览器配置（或一个普通窗口、一个隐私窗口）分别登录。下文称先登录的为支持人员 A，后登录的为支持人员 B。

Playwright 覆盖同一三条路径：`npx playwright test tests/workbench.spec.ts` 中「two support people」「confirmed handoff」「late draft」三项。本清单是人用真实令牌再走一遍。

## 1. 无文档进入待人工处理，两人接力后交还

- [ ] 客户开出一张文档答不了的工单，例如 “Do you support a private recording cluster?”。
- [ ] 支持人员 A **不刷新整页**。队列里出现这张新工单，并同时看得到待人工处理的原因（No documentation page）和等待时长。
- [ ] 支持人员 A 发出第一条回复。队列出现 **With support**。待人工处理的徽标消失。详情里的支持活动记下 A 开始人工接手的时间。
- [ ] 支持人员 B 打开同一张工单，再发一条回复，然后选择 **Hand back**。
- [ ] 两边详情都按时间显示：A 人工接手，B 交还。会话里客户原话、系统回复、A 的回复、B 的回复按发生顺序交错，回复仍署各自的名字。
- [ ] 客户接着问一个文档能回答的问题，例如 “Which parameters does TRTC Web SDK v5 need to join a room?”。客户看到系统回复和官方引文。
- [ ] 客户入口看不到 Support activity，也看不到人工接手、交还、确认或撤销。

## 2. 已确认商机再次进入待人工处理

- [ ] 客户原话里既有商机，又有文档能回答的技术问题，例如 “We want to launch a pilot next month. Which parameters does TRTC Web SDK v5 need to join a room?”。
- [ ] 支持人员 A 先停在另一张工单上。新工单出现后，确认商机并指定一名解决方案工程师。
- [ ] 客户再发一条文档答不了的消息。A **仍停在原来的工单上、不刷新整页**。队列里这张未选中的工单同时显示 **Handoff assigned**、待人工处理的原因和等待时长。
- [ ] 队列筛选选 **Needs a person**。这张工单还在。没有进入待人工处理的工单不在列表里。
- [ ] A 在原工单上回复。商机仍是刚才那名解决方案工程师。客户看得到这条回复，看不到解决方案工程师、确认商机的支持人员，或支持活动。

## 3. 人工接手期间的迟到草稿在客户再开口后丢掉

- [ ] 客户开出一张工单。再发一条会较晚才返回文档结果的消息，并等到支持入口显示 **Stopped waiting**。
- [ ] 在文档结果返回之前，支持人员发出回复，工单进入 **With support**。
- [ ] 迟到结果只出现在支持入口的回复框，并标为 **Suggested draft · Only visible to support**。客户入口没有这段原文，也没有对应引文。
- [ ] 客户再发一条消息。支持入口的草稿消失，回复框被清空。客户入口仍然没有那段迟到原文。

## 4. 重启后操作历史仍在，客户入口仍然没有

- [ ] 对一张工单依次做：确认商机、撤销、再次确认、回复并开始人工接手、交还。
- [ ] 停掉 API 再启动，仍用同一个 `DATABASE_URL`。
- [ ] 支持入口的支持活动仍按上面的顺序保留支持人员、时间和解决方案工程师。
- [ ] 用客户地址重新打开同一张工单。页面和接口响应里都没有 `operations`、支持活动或解决方案工程师。
