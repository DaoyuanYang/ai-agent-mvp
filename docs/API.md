# HTTP API 参考

基础前缀：`/api`（`Settings.api_prefix`）。除特别说明外，所有端点需要登录 Cookie `xq_at`，未登录返回 `401 {"detail": "not authenticated"}`。

- 请求/响应均为 JSON（SSE 除外）。
- 时间格式：ISO 8601（日期 `YYYY-MM-DD`，时间带时区）。
- 错误体统一为 FastAPI 形式 `{"detail": "<code>"}`，`detail` 为稳定的机器可读串（见各端点）。
- 角色：`admin` / `manager` / `member`。`member` 只能访问名下客户。
- **客户名称脱敏**：所有响应（含 SSE、导出与报告草稿）中的客户名称都替换为拟真假名，如 `深圳星海科技有限公司`、`杭州远景数据科技有限公司`。同一响应/会话内同一客户始终使用同一假名；数值、日期、产品与图表结构不变。请求中的 `customer`/`name`/`names` 参数既接受假名，也接受服务端内部已知的真实名称。真实名称与假名的映射只保存在服务端，不进入响应、prompt 或日志。详见 [SECURITY.md](SECURITY.md#客户名称脱敏)。

---

## 1. 认证

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/auth/feishu/login` | 302 跳转飞书授权页；未配置 OAuth 时 `503 feishu oauth not configured` |
| GET | `/api/auth/feishu/callback?code=&state=` | 校验 state JWT → 换 token → upsert 用户 → 设置 Cookie → 302 到 `POST_LOGIN_REDIRECT`。`state` 非法 `400`；上游失败 `502` |
| POST | `/api/auth/dev-login` | 仅非 production。body `{"name": "...", "open_id": "可选", "role": "admin|manager|member"}` → 用户 JSON 并设置 Cookie。production 下 `404` |
| POST | `/api/auth/logout` | 清 Cookie 并写审计 → `{"ok": true}` |
| GET | `/api/me` | `{"user": {id,name,email,avatar_url,role}, "scope": {"all": bool, "customer_count": n}}` |
| GET | `/api/me/customers` | 当前用户可见客户 `{"customers": [{"id","name"}]}`（上限 500） |

Cookie 属性：`httpOnly`、`SameSite=Lax`、`Path=/`、`max_age=JWT_TTL_HOURS`；`Secure` 由 `COOKIE_SECURE` 控制（生产应设为 `true`）。

---

## 2. 对话与会话

### POST `/api/chat`（SSE）

请求：

```json
{ "message": "深圳星海科技有限公司上个月妙搭用了多少？", "sessionId": "可选，hex 会话 id" }
```

- `message`：1–4000 字符。
- 不带 `sessionId` 时自动创建会话（标题取问题前 30 字）。
- 会话不存在或不属于当前用户：`404 session_not_found`。
- 响应 `text/event-stream`，事件协议见第 3 节。

### POST `/api/chat/{run_id}/stop`

请求停止某个 run。仅能停止自己的 run，否则 `404 run_not_found`。

```json
{ "stopped": true, "runId": "…" }
```

`stopped=false` 表示该 run 不在当前进程的注册表中（已结束，或请求落到了另一个 worker —— 见[架构 §11](ARCHITECTURE.md#11-已知边界)）。

### GET `/api/agent/runtime`

返回当前请求的 Agent 运行时、是否可用与能力声明（需登录）。

```json
{
  "runtime": "native",
  "requested": "native",
  "default": "native",
  "available": true,
  "supported": ["native"],
  "capabilities": {
    "streaming": true,
    "citations": true,
    "charts": true,
    "approval": true,
    "usage": true,
    "stop": true,
    "disconnect_persisted": true
  }
}
```

`requested` 是 `AGENT_RUNTIME` 的值；未知值回退 `runtime=native` 且 `available=false`。当前只支持 `native`（见 [ADR 0002](adr/0002-agent-runtime.md)）。

### 会话

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/sessions?limit=50` | `{"sessions":[{"id","title","messageCount","createdAt","updatedAt"}]}`，按更新时间倒序，软删除不返回；`limit` 1–200 |
| POST | `/api/sessions` | body 可省略或 `{"title":"..."}` → `{"id","title"}` |
| GET | `/api/sessions/{id}?limit=200` | `{"id","title","messages":[{"id","runId","role","content","createdAt"}]}`；`limit` 1–500 |
| DELETE | `/api/sessions/{id}` | 软删除 → `{"deleted": true}` |

`content`：用户消息 `{"text": "..."}`；助手消息 `{"text","citations","charts","route","status"}`。

### POST `/api/feedback`

```json
{ "runId": "uuid", "rating": 1, "reason": "可选，≤500 字" }
```

`rating` ∈ `1`（赞）/ `0` / `-1`（踩）。run 必须属于当前用户。→ `{"ok": true}`

---

## 3. SSE 事件协议

每个事件：

```
event: <name>
data: <json>

```

（`data` 为单行 JSON，`ensure_ascii=false`；帧以空行分隔。）

| 事件 | 触发时机 | data |
|---|---|---|
| `session` | 流开始，固定第一个 | `{"sessionId","runId"}` |
| `step` | 路由完成 / 工具开始 / 工具完成 | router：`{"node":"router","status":"done","detail":{route}}`；工具开始：`{"node":"tool","tool","status":"start"}`；工具完成：`{"node":"tool","tool","status":"done","latencyMs","summary"}` |
| `token` | 模型增量 | `{"content","kind":"content"\|"reasoning"}` |
| `citation` | 检索命中（去重后） | `{"documentId","chunkId","title","section","customer","sourceKey","docType","url"}` |
| `chart` | 工具产出图表 | `{"option": <ECharts option>}` |
| `approval_required` | 报告草稿生成后 | 审批单：`{"approvalId","runId","type":"report_send","status":"pending","title","draft","citations","expiresAt","requestedBy","decidedBy":null,"decidedAt":null,"comment":null}` |
| `error` | 可恢复/不可恢复错误 | `{"message": "用户可读说明", "detail"?: "错误码或异常摘要"}` |
| `final` | 本轮结束（正常、停止、`run_turn` 内捕获的失败均发；流级未捕获异常只发 `error` + `done`） | `{"runId","status","usage":{"promptTokens","completionTokens","costCny"},"latencyMs","citations","approvalId"?}` |
| `done` | 流结束，固定最后一个 | `{}` |

`final.status`：`done` / `waiting_approval` / `stopped` / `failed`。**没有独立的 `stopped` 事件**——停止通过 `final.status` 表达。

路由 `detail`（`route.as_dict()`）：

```json
{
  "intent": "usage_analysis",
  "customers": ["深圳星海科技有限公司"],
  "allCustomers": false,
  "start": "2026-06-15",
  "end": "2026-07-14",
  "future": false,
  "product": "妙搭",
  "wantChart": true,
  "withKnowledge": false
}
```

工具 `summary` 由 `_summarize()` 生成，例如 `query_usage` → `{"total","changePct","customers"}`，`rag_search` → `{"hits": n}`，`run_sql` → `{"rowCount": n}`。

---

## 4. 看板

所有看板端点按当前用户 scope 过滤；不可见客户与不存在客户同样返回 `404 customer_not_found`。

### GET `/api/dashboard/customers`

参数：`search`（名称或别名模糊匹配）、`industries_l1`、`industries_l2`（可重复或逗号分隔）。

```json
{
  "customers": [
    {"id": "深圳星海科技有限公司", "name": "深圳星海科技有限公司", "industries": {"l1": "…", "l2": "…"}, "aliases": []}
  ],
  "industries": {"l1": ["…"], "l2": ["…"]}
}
```

### GET `/api/dashboard/overview?from=&to=`

全客户聚合，`from`/`to` 为 `YYYY-MM-DD`（非法值忽略、倒置自动交换）。响应同单客户 dashboard，`customer.name` 为 `📊 全部客户合计`。

### GET `/api/dashboard/customers/{name}?from=&to=`

```json
{
  "customer": {"id": "深圳星海科技有限公司", "name": "深圳星海科技有限公司"},
  "dates": ["2026-07-01", "…"],
  "series": [{"name": "妙搭", "data": [1,2], "total": 3, "color": "#5B8FF9"}],
  "kpi": {"totalAll": 3, "avgDaily": 1, "days": 2, "productCount": 1},
  "peakDay": {"date": "2026-07-02", "total": 2},
  "topProducts": [{"name": "妙搭", "total": 3, "ratio": 100.0}],
  "syncedAt": "…",
  "dataMaxDate": "2026-07-14"
}
```

`series` 仅含 12 个图表产品，按 total 倒序；`syncedAt`/`dataMaxDate` 始终是全表口径（不受 `from/to` 限制）。

### GET `/api/dashboard/customers/{name}/quota-summary`

```json
{
  "data": {
    "customerName": "…",
    "scrapeTime": "…",
    "scrapeBatch": "…",
    "dataSource": "…",
    "aiGeneral": {"totalQuota": …, "timeProgress": …, "forecastProgress": …, "quotaRemainingDays": …, "serviceStartDate": "…", "serviceEndDate": "…"},
    "ailySpecial": {…},
    "maxForecastProgress": 88.0,
    "maxBurnRate": 1.24
  },
  "syncedAt": "请求时刻"
}
```

无快照时 `data` 为 `null`。

### GET `/api/dashboard/compare?names=a,b`

`names` 可重复或逗号分隔，去重后最多 5 个；每项可以是假名或真实名称。`member` 请求不可见客户时，该客户仍按请求顺序出现在 `customers` 中，但 `dates`/`daily` 为空、KPI 为 0——不报 404，避免批量对比时整体失败。响应中的 `name` 始终是拟真假名。

```json
{
  "customers": [
    {"name": "深圳星海科技有限公司", "dates": ["…"], "daily": [1], "kpi": {"totalAll": 1, "avgDaily": 1, "days": 1}}
  ],
  "syncedAt": "…",
  "dataMaxDate": "…"
}
```

### GET `/api/my-customers`

返回当前用户担任任一角色的客户数组（字段：`customerId`、`customerName`、`roles`、`myRoles`、`syncedAt`、`industries`、`quotaSummary`）。`customerName` 为拟真假名；`roles` 中的姓名是内部人员，不做客户名脱敏。admin/manager 若没有 assignments 行则返回空数组。

---

## 5. Ingest 写接口

鉴权：`Authorization: Bearer $INGEST_TOKEN`。`INGEST_TOKEN` 为空时：dev/test 放行，production 返回 `503 ingest token not configured`；token 不匹配 `401`。

三个端点 body 均为 `{"source": "c360", "records": [...]}`，`records` 必须是数组。

| 端点 | 说明 |
|---|---|
| POST `/api/ingest/quota` | 日用量记录。流程：清洗 → 批内 recordId 去重 → 业务键 `(customer_id, record_date)` 去重 → 事务 upsert。返回 legacy 兼容计数（`received/inserted/updated/rejected/...`） |
| POST `/api/ingest/quota-summary` | 配额快照，按 `record_id` upsert |
| POST `/api/ingest/assignments` | 客户角色分配，按 `record_id` upsert；立即影响行级权限 |

字段兼容：既接受 camelCase（`recordId`/`customerName`/`recordDate`），也接受飞书字段 id（如 `fldsJL7eSy`）与中文列名（`客户名称`/`日期`）；产品列见 `app/services/ingest.py:PRODUCT_ALIASES`。

---

## 6. 知识库

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/api/knowledge/search?q=&limit=8&customer=&doc_type=` | 登录 | 混合检索（含 rerank，若配置），按权限过滤；返回 `{query,count,results:[{documentId,chunkId,title,section,customer,sourceKey,docType,url,score,routes,snippet}]}` |
| GET | `/api/knowledge/documents?search=&doc_type=&status=active&limit=50&offset=0` | 登录 | 文档列表，`{total,items}`；可见性同检索 |
| GET | `/api/knowledge/stats` | 登录 | `{documents,chunks,embeddedChunks,byType,lastIndexedAt}`（按权限计算） |
| POST | `/api/knowledge/reindex?limit=200` | admin | 为缺失向量的切块补 embedding → `{embedded: n}`；embedding 不可用 `503` |
| DELETE | `/api/knowledge/documents/{id}` | admin | **硬删除**文档及其切块 → `{ok: true}` |

文档可见性：`visibility=customer` 且 `customer_id` 不在 scope 内时不可见；`team`/`public` 全员可见；无法归属客户的文档 `customer_id=null`，`member` 不可见。

---

## 7. 审批

| 方法 | 路径 | 角色 | 说明 |
|---|---|---|---|
| GET | `/api/approvals?status=pending&limit=50` | 登录 | manager/admin 看全部；member 只看自己发起。`{approvals: [...]}` |
| GET | `/api/approvals/{id}` | 登录 | 同上可见性；不存在或无权 `404 approval_not_found` |
| POST | `/api/approvals/{id}/decide` | manager/admin | body `{"decision": "approved"\|"rejected", "comment": "可选 ≤1000"}` |

审批单 JSON：

```json
{
  "approvalId": "…", "runId": "…", "type": "report_send", "status": "pending",
  "title": "客户运营报告草稿 · …", "draft": "markdown 全文",
  "citations": [ … ], "expiresAt": "…",
  "requestedBy": "uuid", "decidedBy": null, "decidedAt": null, "comment": null
}
```

决策响应在审批单基础上追加 `"sendStatus": "sent" | "disabled" | "skipped" | "error: …"`。

错误：

| HTTP | detail | 场景 |
|---|---|---|
| 403 | `insufficient role` | member 调用 decide |
| 403 | `cannot_decide_own_request` | 非 admin 审批自己的申请 |
| 404 | `approval_not_found` | 不存在或不可见 |
| 409 | `approval_not_pending` | 已处理 |
| 410 | `approval_expired` | 超过 24h（同时把状态置 `expired`） |

---

## 8. 运营指标（admin/manager）

| 方法 | 路径 | 参数 | 说明 |
|---|---|---|---|
| GET | `/api/ops/summary` | `days` 1–90，默认 7 | `{windowDays,runs,statuses,successRate,latencyMs:{p50,p95},tokens:{prompt,completion},costCny,pendingApprovals}` |
| GET | `/api/ops/quality` | `days` 1–365，默认 30 | `{windowDays,feedback:{up,down,likeRate},approvals:{...,passRate},eval:{runId,finishedAt,metrics,categories},knowledge:{documents,chunks,embedded}}` |
| GET | `/api/ops/costs` | `days` 1–365，默认 30 | `{windowDays,daily:[{day,runs,costCny}],byRoute:[{route,runs,costCny}],byUser:[{user,runs,costCny}]}` |

成功率 = (`done` + `waiting_approval`) ÷ (`done` + `waiting_approval` + `failed` + `stopped`)。`eval.metrics` 为最新一次 `done` 评测的 `{"overall": {...}, "customer": {...}, "topic": {...}}`。

---

## 9. 健康

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | 始终 200。`{"status":"ok"\|"degraded","env","components":{"db":{ok,detail},"redis":{ok,detail},"llm":{ok,detail},"embedding":{ok,detail}}}`。`llm.ok` 仅表示配置了 `LLM_API_KEY`，不发真实请求 |
| GET | `/healthz` | 存活探针 `{"ok": true}` |
| GET | `/readyz` | 就绪探针；DB 或 Redis 不可用时 `503 {"ready":false,...}` |

---

## 10. 角色与权限矩阵

| 能力 | member | manager | admin |
|---|---|---|---|
| 看板 / 我的客户 / 对比 | 名下客户 | 全量 | 全量 |
| AI 助手 | 名下客户 | 全量 | 全量 |
| `run_sql` 工具 | ✗ | ✓ | ✓ |
| 审批查看 | 自己发起 | 全部 | 全部 |
| 审批决策 | ✗ | ✓ | ✓（可审自己） |
| 知识库检索 | 按文档权限 | 全量 | 全量 |
| 知识库 reindex / 删除 | ✗ | ✗ | ✓ |
| 运营指标 | ✗ | ✓ | ✓ |
| ingest | 仅 Bearer token（与用户身份无关） | | |

---

## 11. 完整路由清单

```
GET  /api/health
GET  /healthz
GET  /readyz
GET  /api/auth/feishu/login
GET  /api/auth/feishu/callback
POST /api/auth/dev-login
POST /api/auth/logout
GET  /api/me
GET  /api/me/customers
POST /api/chat
POST /api/chat/{run_id}/stop
GET  /api/agent/runtime
GET  /api/sessions
POST /api/sessions
GET  /api/sessions/{session_id}
DELETE /api/sessions/{session_id}
POST /api/feedback
GET  /api/dashboard/customers
GET  /api/dashboard/overview
GET  /api/dashboard/compare
GET  /api/dashboard/customers/{name}
GET  /api/dashboard/customers/{name}/quota-summary
GET  /api/my-customers
POST /api/ingest/quota
POST /api/ingest/quota-summary
POST /api/ingest/assignments
GET  /api/knowledge/search
GET  /api/knowledge/documents
GET  /api/knowledge/stats
POST /api/knowledge/reindex
DELETE /api/knowledge/documents/{document_id}
GET  /api/approvals
GET  /api/approvals/{approval_id}
POST /api/approvals/{approval_id}/decide
GET  /api/ops/summary
GET  /api/ops/quality
GET  /api/ops/costs
```
