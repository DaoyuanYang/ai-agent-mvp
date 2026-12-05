# 数据模型

单一 PostgreSQL 数据库，两个业务 schema：`biz`（客户业务数据）与 `agent`（平台状态）。定义在 `app/db/models/`，迁移在 `app/migrations/versions/`。

设计原则：

- `biz` 表尽量保留源系统的列与语义，非关键列整体存进 `raw` JSONB，不丢数据。
- `agent` 表承担可审计的状态机（run / approval / audit / notification）。
- 时间一律 `timestamptz`（`biz.customer_ai_quota.record_date` 例外，为 `date`）。

## 1. `biz` schema

### customers
客户主数据。`customer_name` 唯一；`aliases` 为别名数组（GIN 索引），`customer_name` 有 `pg_trgm` GIN 索引用于模糊匹配。`raw` 保存源行。

### customer_ai_quota（核心事实表）
每客户每日 AI 用量宽表，主键 `record_id`，唯一键 `(customer_id, record_date)`：

| 列 | 说明 |
|---|---|
| `total` | 源系统合计 |
| `bitable_ai` `miaoda` `doc_ai_summary` `smart_minutes` `knowledge_qa` `feishu_openclaw` `feishu_apaas` `aily_pro` `aily_dedicated` `aily_app` `aily_companion` `aily_agent` `feishu_project_ai` | 13 个产品列 |
| `account_id` `main_tenant` `view_source` `data_source` `scrape_batch` `scrape_time` `synced_at` | 采集元数据 |

`PRODUCT_COLUMNS` 常量列出 13 列；看板与 agent 的「总量」使用其中 12 列（不含 `feishu_project_ai`），与旧看板一致。

### customer_ai_quota_summary
每客户最新配额快照（主键 `record_id`）。两组指标：

- `ai_general_*`：总配额、服务起止日、时间进度、预测进度、额度剩余天数、实际剩余天数。
- `aily_special_*`：同结构。
- `raw` 保留原始字段。

### customer_quota_entitlement
各项资源额度（存储、会议、自动化、PSTN、帮助台等）的 limit/used 对。

### customer_profile
97 列画像的「热点列 + raw」版本：行业四层、员工规模、有效 ARR、CSM、风险类型、商机计数/金额、主协议状态与到期日、联系人/KDM 计数、周期 AI 消耗与 ARPU 等。

### customer_contact / customer_service_ticket
联系人与服务单。服务单含 `service_status`、`service_product_arr_cny`、`service_risk`、`business_risk`，是商机 L1 的输入。

### customer_assignments
客户角色归属：`fde_open_id/fde_name`、`fde_b_open_id/fde_b_name`、`csm_name`、`rm_name`、`group`。行级权限与「我的客户」都以此为准。

### import_runs
快照导入审计：`source`、`status`、`counts`、`checks`（对账结果）。

## 2. `agent` schema

### 身份与权限
| 表 | 关键列 |
|---|---|
| `users` | `feishu_open_id` 唯一、`name`、`email`、`avatar_url`、`role`（admin/manager/member，默认 member）、`status`（active/...）、`scope_version`、`last_login_at` |
| `user_customer_scope` | `(user_id, customer_id)` 物化视图表，`source` 记录来源；当前权限计算走实时查询，表为 worker 预留 |

### 会话与运行
| 表 | 关键列 | 说明 |
|---|---|---|
| `sessions` | `id` (hex)、`user_id`、`title`、`langgraph_thread_id`、`deleted_at` | 软删除；`langgraph_thread_id` 为未来图运行时预留 |
| `messages` | `session_id`、`run_id`、`role`、`content` JSONB、`created_at` | assistant 内容为 `{text, citations, charts, route, status}` |
| `runs` | `status`、`route`、`model`、`latency_ms`、`first_token_ms`、`prompt_tokens`、`completion_tokens`、`cost_cny`、`error_code`、`error_detail` | 一次提问一行 |
| `run_steps` | `run_id`、`node`、`tool`、`input`、`output`、`latency_ms` | 路由与每个工具调用各一行 |

`runs.status`：`running` → `done` / `failed` / `stopped` / `waiting_approval` → `rejected`。
`runs.error_code`：`llm_error`、`empty_completion`（存于 `error_detail` 并伴随 `llm_error` 前缀）、`stream_failed`、`client_disconnected`。

### 审批与通知
| 表 | 关键列 |
|---|---|
| `approvals` | `run_id`、`type`（v1 仅 `report_send`）、`status`（pending/approved/rejected/expired）、`payload` JSONB（title/question/draft/citations/route/anchor）、`requested_by`、`assignee_role`、`decided_by`、`decided_at`、`comment`、`idempotency_key` 唯一、`expires_at` |
| `notifications` | `approval_id`、`channel`（feishu）、`target`（webhook）、`payload`、`status`（sent/disabled/error）、`attempts`、`idempotency_key` |

### 审计
`audit_logs`：`actor_id`、`action`（`login`、`logout`、`approval.create`、`approval.approved`、`approval.rejected` 等）、`resource_type`、`resource_id`、`detail`、`ip`、`user_agent`。追加写，不更新删除。

### 知识库
| 表 | 关键列 | 索引 |
|---|---|---|
| `documents` | `source_type`、`source_key`（与 source_type 唯一）、`title`、`doc_type`（customer_overview/topic/report）、`customer_id`、`customer_name_raw`、`url`、`visibility`（customer/team/public）、`content_hash`、`status`（active/archived）、`indexed_at`、`metadata` | 客户、状态 |
| `chunks` | `document_id`、`seq`、`content`、`content_tokens`（jieba 空格文本）、`ts_tokens`（生成列 `to_tsvector('simple', content_tokens)`）、`section_path`、`embedding vector(1024)`、`metadata` | HNSW(cosine)、GIN(ts_tokens)、`(document_id, seq)` 唯一 |

### 评测
| 表 | 关键列 |
|---|---|
| `eval_cases` | `id`（cust-01… / topic-01…）、`category`（customer/topic）、`question`、`expected_sources` JSONB（`{"source_keys": [...]}`）、`customer_name` |
| `eval_runs` | `git_sha`、`status`、`metrics` JSONB（按分类 + overall） |
| `eval_results` | `(eval_run_id, case_id)` 主键、`retrieved`、`recall_at_5`、`recall_at_10`、`mrr` |

### 反馈与 ingest
- `feedback`：`run_id`、`user_id`、`rating`（1 / 0 / -1）、`reason`。
- `ingest_batches`：`source`、`stats`、`ok`。注意：ingest 服务当前在响应中返回统计，批次记录表为预留。

## 3. 枚举速查

| 字段 | 取值 |
|---|---|
| `users.role` | `admin` `manager` `member` |
| `runs.status` | `running` `done` `failed` `stopped` `waiting_approval` `rejected` |
| `approvals.status` | `pending` `approved` `rejected` `expired` |
| `documents.visibility` | `customer` `team` `public` |
| `documents.status` | `active` `archived` |
| `feedback.rating` | `1`（赞） `0` `-1`（踩） |

## 4. 数据来源与口径

- 种子数据：`~/Desktop/feishuCLI_claude/xinqidian/03_topics/customer-ai-quota/snapshots/2026-07-17/`，导入后 107,745 行、344 客户、`total` 合计 32,667,955（与旧看板对账一致）。
- 增量：C360 采集脚本改为调用 `POST /api/ingest/quota`，契约见 [API.md §5](API.md#5-ingest-写接口)。
- 口径差异：源 CSV 中 3 行非法日期（`2026-05/06/07`）被导入管道拒绝，均为 0 值。

## 5. 迁移

```bash
uv run alembic upgrade head        # 本地
uv run alembic revision --autogenerate -m "..."   # 新增迁移（需已连接开发库）
```

现有迁移：`86008ab71c50_initial_schema`、`7d1f2a9c4b10_users_role_default_member`、`9a3c1f7b2d44_chunks_content_trgm`。
