# 产品能力的回复只摘打开的那一页

回复里的产品能力和操作步骤使用文档原句：发出前在官方阅读页核对，并给出该页地址。一句只来自一页。两页说法不同时，回复分别引用。

TRTC 试点遇到阅读页超时、限流或临时故障时，可以引用发出时距上次成功核验未满 48 小时的原句。404、410 或确认原句已删除会立即撤销对应缓存的引用资格。产品、平台或 SDK 版本不适用时，继续查找其他依据。找不到可引用的依据时转人工处理。 [文档问答验收决议](https://github.com/raingxm/rtc-support-to-sales-inbox/issues/23#issuecomment-6999512405)

TRTC 的两页对云录制能否存到 AWS 说法不同。[On-Cloud Recording](https://trtc.io/document/45169) 写目前只能存到腾讯云 COS 或 VOD，第三方存储还是计划。 [CreateCloudRecording](https://trtc.io/document/46960) 写可以存到 VOD、COS 或 AWS。合成一句会让客户无法打开同一页核对。
