# 客户工单页 SSE 入口验收

2026-12-01 在本机 WSL Ubuntu 验收 [#31](https://github.com/raingxm/rtc-support-to-sales-inbox/issues/31)。

## 环境

```text
Chromium → Nginx 1.28.3 (127.0.0.1:8088)
         → Next.js 16.4.5 (生产构建，127.0.0.1:3101)
         → API A / Uvicorn 0.54.0 (127.0.0.1:8100)
                       ↕ PostgreSQL 18.6
           API B / Uvicorn 0.54.0 (127.0.0.1:8101)
```

用 `RTC_API_ORIGIN=http://127.0.0.1:8100` 执行 `npm run build`，再用 `npm run start -- --port 3101` 启动生产构建。两个 API 运行 `tests.letter_analyzer:app`，通过同一个 `RTC_PLAYWRIGHT_DATABASE_URL` 连接临时数据库。测试使用固定文档数据和合成工单，可在指定时刻释放待发布的系统回复。Uvicorn 的 graceful shutdown 超时设为 5 秒。

Nginx 对普通请求代理到同一个 Next.js 实例。SSE 路径使用以下配置。验收时关闭了入口和 API 的访问日志。

```nginx
location ~ ^/api/customer-tickets/[^/]+/[^/]+/events$ {
    proxy_pass http://127.0.0.1:3101;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header Connection "";
    proxy_read_timeout 20s;
    proxy_buffering off;
    gzip off;
}
```

## 操作与结果

| 场景 | 操作 | 结果 |
| --- | --- | --- |
| 空闲会话读取 | 从 Nginx 打开已完成首轮回复的工单。等待首次 GET 和订阅就绪后的 GET，然后在 Playwright 中推进浏览器时钟 30 秒。 | 只读取两次。临时恢复每两秒一次的读取时，同一测试观测到额外 GET 并失败。 |
| 跨实例交付 | 浏览器通过入口订阅 API A。让 API B 发布文档系统回复，再提交人工回复。 | 两条回复均自动出现。单次观测中，从触发发布到浏览器显示系统回复约 31 ms，从发送到显示人工回复约 19 ms。 |
| 心跳保活 | 在最后一次更新后保持页面空闲，观察浏览器收到的 SSE 事件及会话 GET。 | 约 30.8 秒内，同一连接收到两次心跳，未发出额外会话 GET。 |
| 订阅隔离 | 同时打开另一张工单，仅向目标工单发回复。然后用另一张工单的凭据和无效凭据请求目标工单的 SSE。 | 另一张工单未收到更新。两个未授权订阅均返回 HTTP 404。 |
| 断线补读 | 停止承载订阅的 API A。看到断线状态后，通过 API B 连续提交两条回复，再启动 API A。 | 页面显示断线状态并保留已有会话。重连后按提交顺序显示两条回复，断线提示消失。 |
| 释放订阅 | 分别关闭打开另一张工单的标签页，以及让仍订阅目标工单的标签页导航到 `/customer`。用 API A 的临时本地诊断读取对应工单的订阅数。 | 两种操作后，对应订阅数均从 1 降至 0。 |

Playwright 通过 Nginx 执行 `tests/workbench.spec.ts` 的全部 14 项测试，其中包括订阅就绪补读、更新补读、重连、手动刷新和空闲期间无额外 GET。另用 Chromium 运行一次入口探测，覆盖上表的真实等待、API 进程重启与连接清理。这次验收的入口是本机 Nginx。
