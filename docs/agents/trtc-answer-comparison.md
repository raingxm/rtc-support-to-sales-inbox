# TRTC 客户问答对比方法

验收 [#25 客户侧 MVP](https://github.com/raingxm/rtc-support-to-sales-inbox/issues/25) 时，从实际接入遇到的卡点提炼客户问题，用同一句话分别问客户入口和腾讯云官方 TRTC MCP。MCP 的回答供验收对照，事实以能核对的官方文档为准。

## 怎么跑

1. 走一遍官方接入流程，记下 SDK 版本、卡住的步骤和实际提示。用当时的疑问写成客户原话，保留会影响答案的平台、版本或报错。涉及凭据时用字段名或占位符。
2. 用新的工单和新的 Codex 对话分别提交同一句问题。Codex 对话中明确指定 `tencentcloud-sdk-mcp`。对比多轮问答时，两边按同一顺序发送相同的补充消息。保存两边客户实际看到的完整回答和链接，并记录客户入口的提交版本、MCP 版本与 Codex 模型。
3. 点开每条关键引用，检查出处能否支撑答复、产品和平台版本是否适用，以及客户看完是否知道下一步怎么做。分别记下两边漏掉的信息、引用问题和需要追问的地方。

## 首题 Web SDK 进房鉴权

接入记录（2026-11-30）｜用 Chrome 在 `localhost` 跑腾讯云官方原生 JS Demo，加载 Web SDK 5.21.2。Demo 要填 `SDKAppID` 和 `SDKSecretKey`，快速接入指南中的 `enterRoom()` 示例传的是 `userSig`。当时无测试应用凭据，走到进房前的参数校验。 [跑通 Demo](https://cloud.tencent.com/document/product/647/32398) · [Web SDK 快速接入](https://cloud.tencent.com/document/product/647/116544)

> 官方 Demo 要填 SDKSecretKey，但我自己接 SDK 时 enterRoom() 要的是 userSig。我本地调试应该去哪里拿 userSig，上线后又该由谁生成？

核对回答是否讲清三件事：原生 JS Demo 在本地根据测试密钥生成 `UserSig`，自己接 SDK 时可以从控制台获取调试用的 `UserSig`，正式环境由应用服务端签发 `UserSig`，SDK 密钥留在服务端。 [原生 JS Demo 的进房逻辑](https://github.com/Tencent-RTC/TRTC_Web/blob/695aaca/quick-demo-js/js/index.js) · [腾讯云用户鉴权](https://cloud.tencent.com/document/product/647/17275)

对照环境使用腾讯云中国站的 `@tencentcloud/sdk-mcp@1.9.14`，在 Codex 中注册为 `tencentcloud-sdk-mcp`，免凭据模式即可查文档。用首题验证过 MCP 文档检索，下方记录客户入口可运行后的对照结果。 [腾讯云 MCP 文档](https://cloud.tencent.com/document/product/647/129285)

## 本地对照结果（2026-11-30）

客户入口使用 `main` 的 `aef5d6c`，通过 Chrome 在本地已启动的应用创建工单 `RTC-1044`。官方对照在本次 Codex 对话里开启一条新的腾讯云 TRTC MCP 查询，两轮使用同一条查询。当前连接器没有返回可核对的包版本。两边均提交首题原话，再追加同一句：

> 我用的是 TRTC Web SDK 5.21.2，参考的是官方原生 JS Demo。这个版本下，我自己接入时本地调试怎么拿 UserSig，正式环境又该怎么拿？

客户入口两轮均显示「这次答不了。」，没有引用。用现有题集中的进房参数题另开一张工单，同一服务给出了中文答复和可点击的 [官方 Web SDK 指南](https://trtc.io/zh/document/48424)。用当前代码检查，首问、同工单追问以及单独提交追问都没有文档候选，进房参数题则匹配 `web-entry`。

根据两轮 MCP 返回的文档整理的对照答复：

> 官方原生 JS Demo 在浏览器本地用 SDKAppID、UserID 和 SDKSecretKey 调用 genTestUserSig，再将得到的 userSig 传给 enterRoom()。自己接入 Web SDK 5.21.2 时，本地调试可以使用腾讯云实时音视频控制台的 UserSig 生成工具，用与你进房相同的 SDKAppID 和 UserID 获取临时签名。正式上线由你的应用服务端签发 UserSig，密钥留在服务端，浏览器向服务端请求签名并将它传给 enterRoom()。
>
> 参考 [UserSig 生成工具](https://console.cloud.tencent.com/trtc/usersigtool) · [腾讯云用户鉴权](https://cloud.tencent.com/document/product/647/17275) · [Web SDK 通话教程](https://web.sdk.qcloud.com/trtc/webrtc/doc/zh-cn/tutorial-11-basic-video-call.md)

另核对 [原生 JS Demo 源码](https://github.com/Tencent-RTC/TRTC_Web/blob/695aaca/quick-demo-js/js/index.js#L1283-L1294) 和 [腾讯云用户鉴权](https://cloud.tencent.com/document/product/647/17275)，分别可以核对 Demo 从测试密钥生成签名、控制台获取调试签名和正式环境服务端签发。

建议把 Web SDK 的 UserSig 获取与签发加入首批覆盖。验收保留原话和带版本的追问，检查三个要点及各自引用，并继续用现有进房参数题覆盖拿到签名后的步骤。
