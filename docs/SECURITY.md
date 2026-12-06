# 安全与权限

## 1. 身份认证

### 飞书 OAuth（生产）

1. `GET /api/auth/feishu/login` 生成一次性 `state`（HS256 JWT，`type=oauth_state`，10 分钟有效，含随机 nonce），302 到飞书授权页，scope 仅 `contact:user.base:readonly`。
2. 回调 `GET /api/auth/feishu/callback?code&state`：先验 state 的类型与签名（不存服务端 nonce，靠短有效期 + 签名），再用 code 换 `user_access_token`，拉取 `open_id / name / email / avatar`。
3. 按 `feishu_open_id` upsert `agent.users`；新用户默认 `member`。写 `audit_logs(action=login)`。
4. 签发会话 JWT 写入 Cookie，302 到 `POST_LOGIN_REDIRECT`。

### 会话 Cookie

| 属性 | 值 |
|---|---|
| 名称 | `xq_at` |
| 内容 | HS256 JWT：`sub`(用户 id)、`role`、`sv`(scope_version)、`type=access`、`iat`、`exp`、`jti` |
| HttpOnly | 是 |
| SameSite | `Lax` |
| Secure | `COOKIE_SECURE`（生产应为 `true`） |
| 有效期 | `JWT_TTL_HOURS`，默认 168 小时（7 天） |
| Path | `/` |

**授权不使用 token 里的 role**：每次请求 `get_current_user` 都从数据库重读用户并校验 `status=active`，角色变更立即生效。`sv` 目前只作预留版本号。

### 开发登录

`POST /api/auth/dev-login` 仅在 `APP_ENV != production` 可用；默认角色 `admin`，并会直接把用户角色改成请求值。这是一个**后门**，上线前必须确认 `APP_ENV=production`（此时端点返回 404）。

### 登出

`POST /api/auth/logout` 删除 Cookie 并写 `audit_logs(action=logout)`。没有服务端会话表/黑名单：已泄露的 token 在过期前仍然有效。

## 2. 角色与授权

| 角色 | 数据范围 | 额外能力 |
|---|---|---|
| `admin` | 全量 | 知识库 reindex / 删除、运营指标、可审批自己的申请 |
| `manager` | 全量 | `run_sql`、审批、运营指标 |
| `member` | `biz.customer_assignments` 命中的客户 | 无 |

行级 scope（`app/services/scope.py`）每次请求实时计算：

```
customer_assignments.fde_open_id / fde_b_open_id = users.feishu_open_id
OR fde_name / csm_name / rm_name = users.name
```

- `admin` / `manager` 返回 `None`（不过滤）。
- 命中不到任何客户 → 空集合，看板与工具都无数据。
- **注意**：姓名匹配（csm/rm/fde_name）存在重名风险；open_id 匹配更可靠。分配数据由 `/api/ingest/assignments` 更新，立即影响权限。

授权落点：

- 看板：不可见客户与不存在客户统一 `404 customer_not_found`，避免探测。
- Agent 工具：SQL 一律带 `customer_id IN scope`；按客户名取数的工具先校验可见性，越权抛 `PermissionError` 并转成工具错误。
- 知识库：检索 SQL 前置可见性过滤（见下）。
- 审批：member 只能看到自己发起的单据；决策仅 manager/admin。

## 3. 知识库文档权限

| visibility | 可见范围 |
|---|---|
| `customer` | `customer_id` 在 scope 内（客户全景文档） |
| `team` | 所有登录用户 |
| `public` | 所有登录用户 |

客户名无法归一到 `biz.customers` 的客户级文档 `customer_id=null`，因此 `member` 不可见；`team/report` 类文档全员可见。

## 4. 数据写入凭证（ingest）

- 鉴权头：`Authorization: Bearer $INGEST_TOKEN`，使用 `secrets.compare_digest` 常量时间比较。
- `INGEST_TOKEN` 为空时：dev/test 放行；production 返回 `503 ingest token not configured`。
- token 与用户身份无关，只代表「可信采集器」；拿到 token 即可写 `biz` 三张表。应使用 32 字节以上随机值、定期轮换，并在网络层限制来源。
- ingest 不写 `audit_logs`（只返回统计），批次记录表为预留。

## 5. SQL 安全

`run_sql` 只对 admin/manager 开放（详见 [ANALYTICS.md §7](ANALYTICS.md#7-自由-sql-守卫)）。chat 的 `sql` 意图会把自然语言交给 LLM 生成 SQL，生成的语句同样先过守卫；member 既不会命中该意图，直接调用工具也会被拒绝。具体四层是：

1. 单条 SELECT/WITH，禁分号与 DDL/DML/系统函数；
2. 仅 8 张 `biz` 白名单表，必须 schema 全名，禁系统目录，禁双引号标识符（会绕过表名匹配）；
3. `LIMIT 200`（缺省自动补），`statement_timeout=5s`；
4. 连接使用 `DATABASE_READONLY_URL` 对应角色 `agent_readonly`，只授予 `biz` 的 `USAGE` + `SELECT`（`scripts/grant_readonly.py` 幂等执行）。

应用主连接使用 `app_rw`，拥有 `biz` 与 `agent` 的写权限；因此只读保证依赖「工具始终走只读连接」这一实现约束，而不是数据库层面的全局限制。

## 6. 审批与外部发送

- 唯一的高风险动作是**报告发送**：`report` 意图生成草稿后创建 `agent.approvals(status=pending)`，run 进入 `waiting_approval`；审批通过才调用飞书 Webhook。
- 幂等键 `report:{run_id}`；24 小时过期（超时决策会把状态置 `expired` 并返回 410）。
- 禁止非 admin 审批自己发起的申请。
- 审批通过后草稿全文以纯文本 POST 到 `FEISHU_WEBHOOK_URL`；未配置时 `sendStatus=disabled`，不重试。
- 每次创建/决策写 `audit_logs`（`approval.create` / `approval.approved` / `approval.rejected`，含操作者、意见、发送状态）与 `agent.notifications`。

## 7. 审计

`agent.audit_logs` 追加写，当前覆盖：

- `login`（feishu / dev）、`logout`
- `approval.create`、`approval.approved`、`approval.rejected`

记录 `actor_id`、`action`、`resource_type/id`、`detail`、`ip`、`user_agent`。问答与看板查询不逐条写审计；`agent.runs` / `run_steps` 提供运行级追溯（问题、路由、工具输入输出、延迟、token）。

知识库的 reindex 与**硬删除**文档目前不写 `audit_logs`，仅有应用日志。

## 8. 密钥与环境

- 所有密钥只来自环境变量；`.env` 已被 `.gitignore` 排除，仓库只保留 `deploy/.env.example` 占位符。
- 需要保护的变量：`JWT_SECRET`、`FEISHU_APP_SECRET`、`LLM_API_KEY`、`INGEST_TOKEN`、`POSTGRES_PASSWORD`、`APP_DB_PASSWORD`、`RO_DB_PASSWORD`、`FEISHU_WEBHOOK_URL`（URL 内含机器人 token）。
- 日志不打印请求体与密钥；`configure_logging()` 生产输出 JSON。
- 上线检查：`JWT_SECRET` ≥32 字节随机；三个数据库密码互不相同；`COOKIE_SECURE=true`；`APP_ENV=production`；`INGEST_TOKEN` 非空；dev-login 确认 404。

## 9. 传输与部署基线

- Compose 只发布 `web` 的 `${WEB_PORT:-80}`；PostgreSQL、Redis、API 均不发布端口。
- 生产应在 nginx 前加 TLS 终止（公司网关或另加 443 server），并设置 `COOKIE_SECURE=true`。
- CORS 由 `CORS_ORIGINS` 控制（逗号分隔），`allow_credentials=true`。
- nginx 对 `/api/chat` 关闭缓冲，其余 `/api/` 正常代理。

## 10. 客户名称脱敏

- 所有对外响应在序列化边界统一脱敏：`/api/dashboard/*`、`/api/my-customers`、`/api/me/customers`、`/api/chat`（含 SSE）、`/api/sessions/*`、`/api/approvals/*`、`/api/knowledge/*`。真实名称不会出现在 JSON、SSE、CSV 导出来源或报告草稿中。
- 脱敏后的名称是拟真假名：同一用户可见客户按名称排序后依次分配合成公司名（如 `深圳星海科技有限公司`、`杭州远景数据科技有限公司`）；不可见客户仍会分配假名，避免团队/公开知识库片段泄露名称。同一响应/会话内同一客户始终使用同一假名。
- 假名池由城市、字号与公司类型组合生成，并在分配时排除与真实客户名重叠的候选；不会修改 `biz.customers` 或任何客户数值。
- 请求参数（看板路径、`compare?names=`、知识库 `customer`/`q`）接受假名，服务端在内部映射回真实名称后再查询；映射表只存在于进程内存，不写入响应、prompt、日志或前端 payload。
- 映射按请求重算，不落库、不写 Cookie，因此不需要迁移或清理敏感映射表；假名分配随用户可见集合变化，但在同一响应/会话内稳定。
- Agent 的 prompt、工具结果、引用、历史、模型输出与报告草稿全部脱敏；SSE 的 `step`/`citation`/`chart`/`token`/`final` 事件使用同一假名。流式输出按“可能成为客户名的后缀”缓冲，避免名称跨 token 分片泄露。
- 结构化日志通过 structlog 处理器统一替换客户名（包含异常文本、`source_key` 等字段）。进程启动、认证请求与索引任务都会刷新名称表。
- 数值字段（`total`、`quota`、`burn`、`changePct`、预测值等）不做任何改写；权限模型不变。
- 管理端「查看真实名称」开关暂不提供（开放问题）。如后续需要，必须走独立权限与审计，不得复用当前脱敏边界。

## 11. 已知缺口（v1）

| 缺口 | 影响 | 建议 |
|---|---|---|
| 无 token 吊销 | 登出后旧 token 仍有效至过期 | 缩短 TTL；后续加 `jti` 黑名单或 `scope_version` 失效 |
| 无 CSRF token | 依赖 SameSite=Lax 防护 | 如改 SameSite=None 必须补 CSRF |
| 无速率限制 | 可被刷 LLM 成本 / ingest | 网关限流或应用层令牌桶 |
| 无安全响应头 | 缺 CSP/HSTS/X-Frame-Options | 在 nginx 添加 |
| 姓名匹配权限 | 重名可能越权 | 尽快用 open_id 覆盖全部角色 |
| ingest 不审计 | 写入来源不可追溯 | 启用 `ingest_batches` 并记录来源 IP |
| 知识库删除无审计 | 管理员操作不可追溯 | 删除前写 `audit_logs` |
| 报告外发为明文 | 飞书群成员可见全文（客户名已脱敏） | 确认 webhook 目标群范围；敏感数字仍需人工判断 |
| 无用户管理页 | 角色靠脚本改 | `scripts/set_user_role.py`，后续做 admin 页 |
