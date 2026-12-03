# PostgreSQL 文档检索对照、候选上限与延迟评测

2026-12-03 在本机 WSL Ubuntu（PostgreSQL 18.6、Python 3.12）验收 [#41](https://github.com/raingxm/rtc-support-to-sales-inbox/issues/41)。

## 复现命令

```bash
.venv/bin/python -m tests.evaluate_document_search \
  --backend both \
  --index .rtc-docs/passages.sqlite3 \
  --stage-from-index \
  --candidate-limits 12,24,48,96,128,192 \
  --scale-factors 1,5,10,20
```

评测将 `.rtc-docs/passages.sqlite3` 中已导入的 20 页官方阅读页（共 205 个段落）原样导入 PostgreSQL 临时隔离 schema，保证 SQLite FTS5 与 PostgreSQL 全文候选 + 应用层 BM25 重排跑在同一份语料快照、同一套 SDK 最低版本规则与同一批题目上。

## 15 道基线题：SQLite 与 PostgreSQL 对照

| 候选上限 | 候选集完整命中 | BM25 重排进前 12 | `stats_loads` | p50 延迟 | p95 延迟 | 最大延迟 |
| --- | --- | --- | --- | --- | --- | --- |
| SQLite FTS5 (`cap=96`) | 15 / 15 | 15 / 15 | — | 3.68 ms | 6.91 ms | — |
| PostgreSQL (`cap=12`) | 12 / 15 | 12 / 15 | 1 | 6.14 ms | 13.56 ms | 16.66 ms |
| PostgreSQL (`cap=24`) | 12 / 15 | 12 / 15 | 1 | 6.93 ms | 10.78 ms | 16.14 ms |
| PostgreSQL (`cap=48`) | 13 / 15 | 13 / 15 | 1 | 7.55 ms | 13.26 ms | 15.45 ms |
| PostgreSQL (`cap=96`) | **15 / 15** | **15 / 15** | 1 | 8.48 ms | 15.76 ms | 19.29 ms |
| PostgreSQL (`cap=128`) | 15 / 15 | 15 / 15 | 1 | 8.57 ms | 14.93 ms | 18.66 ms |
| PostgreSQL (`cap=192`) | 15 / 15 | 15 / 15 | 1 | 8.89 ms | 13.25 ms | 21.48 ms |

- 在 `cap=96` 下，15 道基线题（5 道 UserSig 与 Web 用例、6 道官方 FAQ、4 道日常说法改写题）全部所需依据均进入候选，且重排后在前 12 名的具体名次与 SQLite 逐题完全一致（例如 `usersig=[4, 6, 9]`、`usersig-followup=[9, 7]`、`iframe-rewrite-en=[12]`、`network-rewrite-en=[9]`）。
- 三道需要较大候选窗口的题目在 PostgreSQL 原生 `ts_rank_cd` 中的候选位置分别为 `42`（`iframe-rewrite-en`）、`49`（`usersig-followup`）和 `67`（`network-rewrite-en`）；`cap < 96` 时评测准确分类为 `outside candidate cap`。
- 连续跑 6 组候选上限共 90 次查询，由于语料版本（`rtc_document_revisions.revision`）未变，整份语料的 BM25 统计量只加载了 1 次（`stats_loads=1`）。页面刷新提交后，`revision` 在同一事务递增，下一次查询在 `REPEATABLE READ` 快照下按新版本重算并缓存统计量。

## 未参与调参的中英文复核题与反例

在运行 PostgreSQL 之前编写 4 道未参与调参的中英文题，两边在 `cap=96` 下结果完全一致（均为 **3 / 4** 进前 12，**4 / 4** 进候选）：

| 题目 | SQLite 候选 / 前 12 | PostgreSQL 候选 / 前 12 | 说明 |
| --- | --- | --- | --- |
| `autoplay-dialog-zh` | `[9]` / `[9]` | `[19]` / `[9]` | 命中 `enableAutoPlayDialog: false` |
| `safari-screenshare-en` | `[1]` / `[1]` | `[1]` / `[1]` | 命中 Safari `getDisplayMedia` 手势限制说明 |
| `speaker-switch-en` | `[2]` / `[2]` | `[12]` / `[2]` | 命中 `TRTC.getSpeakerList()` 切换扬声器步骤 |
| `camera-lamp-zh` | `[17]` / `None` (`outside top 12`) | `[19]` / `None` (`outside top 12`) | 客户写「指示灯」，文档译为「物理采集灯 / 捕获灯」；目标段已进候选，但 FAQ 页占主导后未进前 12，SQLite 与 PostgreSQL 表现一致 |

关键反例验证：
- **版本排除**：`offscreen-tiles-en` 改为 Web SDK `5.3.x` 后，PostgreSQL 在取候选阶段即排除要求 `5.4.0` 的段落（`5.3.x=excluded`）。
- **带符号错误码**：`-3301` 编码为 `negative3301`，与无符号 `3301` 互不命中（`-3301 vs 3301=separated`）。

## 语料扩大后的候选上限与查询延迟

在 205 段真实语料基础上注入同领域中英文 RTC 排障段落（共享 `SDK`、`room`、`camera`、`microphone`、`network`、`摄像头`、`麦克风`、`浏览器` 等高频词），在隔离 schema 中实测 19 道题（15 基线 + 4 复核）：

| 规模 | 段落数 | `cap=48` 候选 / 前 12 | `cap=96` 候选 / 前 12 | `cap=192` 候选 / 前 12 | `cap=96` 首查（冷） | `cap=96` p50 / p95（热） | `cap=192` p50 / p95（热） |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `1x` | 205 | 17/19 · 16/19 | **19/19 · 18/19** | 19/19 · 18/19 | 13.44 ms | 8.14 ms / 13.06 ms | 9.12 ms / 13.05 ms |
| `5x` | 1,025 | 16/19 · 15/19 | 18/19 · 17/19 | **19/19 · 17/19** | 23.41 ms | 12.99 ms / 25.15 ms | 16.27 ms / 27.54 ms |
| `10x` | 2,050 | 16/19 · 15/19 | 18/19 · 16/19 | 18/19 · 16/19 | 46.48 ms | 26.14 ms / 51.61 ms | 23.26 ms / 46.73 ms |
| `20x` | 4,100 | 16/19 · 15/19 | 18/19 · 16/19 | 18/19 · 16/19 | 71.53 ms | 35.01 ms / 68.59 ms | 36.04 ms / 71.03 ms |

## 参数选择结论

- 默认生产候选上限设为 **`96`**（`DEFAULT_CANDIDATE_LIMIT = 96`，可通过环境变量 `RTC_TRTC_CANDIDATE_LIMIT` 覆盖）。在当前 20 页语料上达到 15/15 基线命中与 19/19 候选召回，热缓存 p50 约 8 ms、p95 约 16 ms。
- 当导入的官方文档扩大到约 1,000 段（`5x`）时，建议将 `RTC_TRTC_CANDIDATE_LIMIT` 调至 `192` 以保持 19/19 候选召回，热缓存 p95 仍低于 28 ms。即便扩大到 4,100 段（`20x`），冷启动统计量加载约 72 ms、热查询 p95 约 69–71 ms，远低于工单 30 秒等待上限，不会挤压工单读写连接。
