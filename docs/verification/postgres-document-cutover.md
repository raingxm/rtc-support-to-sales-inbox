# PostgreSQL 文档检索真实模型验收、切换与安全回退

2026-12-03 在本机 WSL Ubuntu（PostgreSQL 18.6、Python 3.12、模型 `gpt-5.4-mini`）验收 [#42](https://github.com/raingxm/rtc-support-to-sales-inbox/issues/42)，完成 [#36](https://github.com/raingxm/rtc-support-to-sales-inbox/issues/36) 全部交付项。

## 真实官方页面导入与模型评测

在隔离 PostgreSQL schema 中直接拉取腾讯云官方阅读页（`RTC_TRTC_DOC_BACKEND=postgres`、`RTC_TRTC_RAG=1`），共导入 **15 条精选原句**与 **205 个可检索 Web SDK 段落**（耗时 51.97 秒），随后执行包含 11 道基线/FAQ 题、4 道未参与调参复核题、1 道缺版本澄清题和 4 道拒答反例的真实模型验收：

```bash
.venv/bin/python -m api.documents.trtc_documents
.venv/bin/python -m tests.evaluate_document_search --backend postgres --include-holdouts --live-answers
```

### 逐题核对结果

| 题号 | 类型 | 结果与耗时 | 人工核对结论（可执行性 / 原句支撑 / 版本匹配） |
| --- | --- | --- | --- |
| `usersig` | 基线（中文） | 单轮工单实测 3.88 s 答复（批跑偶发保守拒答转人工） | 覆盖控制台 `开发辅助 > UserSig 生成&校验`、客户端示例代码调试与服务端计算上线方案，4 条引文均逐字出自 `647/17275`。无版本号多子问下模型偶发按「不确定答全则拒答」转人工，符合安全兜底规则。 |
| `usersig-followup` | 基线追问（中文，5.21.2） | 答复（4.09 s） | 区分本地 Demo `SDKSECRETKEY`、客户端示例 / 控制台调试签名与正式环境服务端 HTTP 签发，4 条引文出自 `647/32398`、`zh/document/35166`、`647/17275`。 |
| `network` | 基线（英文） | 答复（5.32 s） | 给出 `trtc.on(TRTC.EVENT.NETWORK_QUALITY, ...)` 及上下行质量、RTT、丢包字段与通话前双实例测速步骤，3 条引文出自 `document/59655`。 |
| `microphone` | 基线（中文） | 答复（5.04 s） | 给出 `TRTC.getMicrophoneList()` 与 `trtc.updateLocalAudio({ option: { microphoneId } })`，引文出自 `zh/document/59652`。 |
| `screen-audio` | 基线（英文） | 答复（5.21 s） | 给出 `startScreenShare({ option: { systemAudio: true } })`、Chromium M74+ 要求、勾选 “Share audio” 与 Windows/macOS/Linux 支持矩阵，4 条引文出自 `document/59651`。 |
| `deploy-zh` | FAQ（中文） | 答复（3.73 s） | 指出浏览器禁止在 HTTP 下采集音视频，要求改用带合格证书的 HTTPS，2 条引文出自 `647/45558`。 |
| `camera-unplugged-zh` | FAQ（中文） | 答复（4.82 s） | 给出监听 `DEVICE_CHANGED` 后重调 `TRTC.getCameraList()`，3 条引文出自 `647/45558` 与 `zh/document/59652`。 |
| `kicked-out-zh` | FAQ（中文） | 答复（3.23 s） | 说明同名 `userId` 进同房会导致先入房端收到 `KICKED_OUT` 被踢出，要求避免同名登录，3 条引文出自 `zh/document/59649` 与 `647/45558`。 |
| `iframe-en` | FAQ（英文） | 答复（3.21 s） | 给出 `<iframe allow="microphone; camera; display-capture;">`，引文出自 `document/37340` 与 `647/45558`。 |
| `autoplay-en` | FAQ（英文） | 答复（4.29 s） | 说明浏览器自动播放策略在用户交互前拦截有声播放（`PLAY_NOT_ALLOWED`），引文出自 `document/37340` 与 `document/59666`。 |
| `offscreen-tiles-en` | 指南（英文，5.4.0） | 答复（5.16 s） | 匹配 `5.4.0`，给出 `startRemoteVideo` 的 `receiveWhenViewVisible` 与 `viewRoot` 参数及像素可见判定，4 条引文出自 `document/59665`。 |
| `camera-lamp-zh` | 未调参复核（中文） | 答复（4.07 s） | 准确对比 `updateLocalVideo({ mute: true })`（软件静音，物理捕获灯仍亮）与 `trtc.stopLocalVideo()`（关闭采集与指示灯），组合 `zh/document/59652` 与 `zh/document/59649` 原句支撑。 |
| `autoplay-dialog-zh` | 未调参复核（中文） | 答复（5.52 s） | 给出 `enterRoom({ enableAutoPlayDialog: false })` 与监听 `AUTOPLAY_FAILED` 自定义弹窗，3 条引文出自 `zh/document/59666`。 |
| `safari-screenshare-en` | 未调参复核（英文） | 答复（3.65 s） | 指出 Safari 要求在点击回调 1 秒内调用 `getDisplayMedia`，建议先 `startScreenShare()` 再 `enterRoom()`，4 条引文出自 `document/59651`。 |
| `speaker-switch-en` | 未调参复核（英文） | 答复（3.54 s） | 给出 `TRTC.getSpeakerList()` 与 `TRTC.setCurrentSpeaker(deviceId)`，3 条引文出自 `document/59652`。 |
| `clarify-version` | 缺版本澄清 | 澄清（0.01 s） | 命中受 `5.4.0` 约束的标题但未报版本，先追问完整 SDK 版本号，未提前给出步骤。 |
| `exclude-5.3.x` | 低版本反例（5.3.x） | 转人工（3.33 s） | `5.4.0` 段落已在检索前过滤，模型返回空答案，工单进入待人工处理。 |
| `abstain-1..3` | 越界反例 | 全部转人工（0.00–2.25 s） | 账号录制上传状态、Agora Web SDK、TRTC Web SDK v4 均未编造答复，全部进入待人工处理。 |

在真实模型验收中发现并修正两处细节：
1. 文档问答模型调用超时由 `12s` 调整为 `20s`（仍在工单 30 秒等待窗口内），消除长答案偶发在 12.05 秒被截断的问题。
2. 在 `_DOCUMENT_INSTRUCTIONS` 中明确引文须为摘录正文中的连续子串、不得跨行拼接标签名，避免多语言代码页的平台标签行与代码行拼接后被服务端原句核验拒收。

## UserSig 两轮客户工单对照（对比腾讯云官方 MCP）

按 [TRTC 客户问答对比方法](../agents/trtc-answer-comparison.md) 在 PostgreSQL 工单存储与文档后端上提交首题原话及 `Web SDK 5.21.2` 追问：

- **对比 2026-11-30 基线（`aef5d6c`）**：当时两轮均无候选段落，直接返回「这次答不了。」。
- **本次 PostgreSQL 后端结果**：
  - 首轮（3.88 s）与带 `5.21.2` 版本追问（6.54–11.44 s）均在同一张工单 `RTC-1043` 给出中文可执行说明，且客户入口与支持入口看到的回复与 4 条官方引用完全一致（`same_replies=True`，发布后 `pending=None`）。
  - 三个核对要点全部覆盖：① 本地客户端示例代码 / Demo 使用 `SDKAppID` 与密钥在本地计算签名（仅限调试）；② 本地调试可在实时音视频控制台 `开发辅助 > UserSig 生成&校验`（`UserSig Tools`）生成临时签名；③ 正式上线由应用服务端计算并通过 HTTP 返回给客户端进房，密钥不放客户端。
  - **与官方 MCP 答复的边界差异**：MCP 额外直接给出控制台工具链接（`console.cloud.tencent.com/trtc/usersigtool`）与 GitHub Demo 源码地址；本系统严格遵守 ADR 0004 / ADR 0008，只引用已审核官方阅读页（`647/17275`、`647/32398`、`zh/document/35166`）上的连续原文，并在发布事务内锁表核验引用资格。

## 生产切换与安全回退步骤

### 切换顺序（SQLite → PostgreSQL）

1. **预导入（不影响在线流量）**：保持在线实例仍为 `RTC_TRTC_DOC_BACKEND=sqlite`，在目标数据库执行 `RTC_TRTC_DOC_BACKEND=postgres RTC_TRTC_RAG=1 .venv/bin/python -m api.documents.trtc_documents`，创建文档表并导入全部精选原句与 20 页 Web 语料。
2. **切换前核验**：运行 `.venv/bin/python -m tests.evaluate_document_search --backend postgres --include-holdouts --live-answers` 确认召回、模型答复与反例转人工正常。
3. **滚动重启切换**：在各实例环境变量设置 `RTC_TRTC_DOC_BACKEND=postgres`（按需设置 `RTC_TRTC_CANDIDATE_LIMIT`，默认 `96`），逐台重启 API 实例。
4. **入口验收**：在客户入口与支持入口提交一轮 TRTC Web SDK 提问，确认回复与官方原句一致。

### 安全回退顺序（PostgreSQL → SQLite）

1. **导出当前有效文档状态**：切回 SQLite 前，不要直接使用切换前遗留在磁盘上的旧 `.rtc-docs/passages.sqlite3`（否则可能把在 PostgreSQL 运行期间因 404/410 或删句而撤销的引文重新当成未过期缓存发给客户）。先在各节点执行：
   ```bash
   .venv/bin/python -m api.documents.trtc_documents --export-sqlite .rtc-docs/passages.sqlite3
   ```
   该命令以 `REPEATABLE READ` 读取 PostgreSQL 当前仅未失效（`verified_at IS NOT NULL`）的精选原句、Web 段落及同页核验计数，保留原始 `verified_at` 时间戳（不重置 48 小时有效期），通过临时文件原子替换目标 SQLite 文件并清理 `-wal`/`-shm`。若因 PostgreSQL 本身不可达而紧急回退，则先删除旧 SQLite 文件，再执行 `RTC_TRTC_DOC_BACKEND=sqlite .venv/bin/python -m api.documents.trtc_documents --web-corpus` 从官网重导。
2. **滚动切回**：将 `RTC_TRTC_DOC_BACKEND` 改回 `sqlite`（保持 `DATABASE_URL` 不变，工单、会话、商机和已发出的历史回复全部留在 PostgreSQL），逐台重启实例。
3. **自动化验证**：`tests.test_postgres.PostgresInboxTest.test_sqlite_rollback_export_preserves_tickets_and_excludes_revoked_citations` 在隔离 PostgreSQL 上模拟完整「切换 → 发回复 → 404 与删句失效 → 官网 503 故障期间导出回退 SQLite → 校验历史工单保留、已撤销引文不复活、未撤销引文沿用原 48 小时窗口按时过期」全过程并通过。
