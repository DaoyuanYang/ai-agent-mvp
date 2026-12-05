# 部署与运维

目标环境：内网 Linux + Docker Engine + Compose 插件。Compose 定义见根目录 `docker-compose.yml`，日常操作见 [RUNBOOK.md](RUNBOOK.md)。

## 1. 服务拓扑

| 服务 | 镜像/构建 | 端口 | 说明 |
|---|---|---|---|
| `postgres` | `pgvector/pgvector:pg16` | 不发布 | 首次空卷执行 `deploy/postgres/init-roles.sh`：装 vector/pg_trgm/pgcrypto，建 `app_rw`、`agent_readonly` |
| `redis` | `redis:7-alpine` | 不发布 | AOF 持久化；arq 队列 + 健康检查 |
| `api` | `Dockerfile.api`（python:3.12-slim + uv） | 容器 8000，不发布 | 入口先 `alembic upgrade head` → `scripts.grant_readonly` → `uvicorn --workers ${API_WORKERS:-2}` |
| `worker` | 同 API 镜像 | — | `arq app.workers.settings.WorkerSettings`，每日 02:17 增量索引 |
| `web` | `Dockerfile.web`（node 构建 + nginx） | `${WEB_PORT:-80}:80` | SPA + `/api` 反代；`/api/chat` 关闭缓冲 |
| `backup` | `postgres:16-alpine` | — | `deploy/backup.sh`：每日 pg_dump，保留 14 天 |

卷：`pgdata`、`redisdata`、`backups`；知识库目录以只读方式挂载到 api/worker 的 `/data/xinqidian`（宿主路径由 `KB_LOCAL_DIR` 指定，默认 `./data/xinqidian`）。

## 2. 环境变量

后端读取 `deploy/.env`（通过 compose `env_file`），关键项：

### 运行与数据库

| 变量 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `APP_ENV` | 生产必填 | `dev` | `production` 时禁用 dev-login、ingest 无 token 时 503 |
| `DATABASE_URL` | 是 | 本机 `xinqidian_dev` | `postgresql+asyncpg://app_rw:...@postgres:5432/xinqidian` |
| `DATABASE_READONLY_URL` | 建议 | 空 | `agent_readonly` 连接，供 `run_sql` |
| `REDIS_URL` | 是 | `redis://localhost:6379/0` | arq 与健康检查 |

### 认证

| 变量 | 说明 |
|---|---|
| `JWT_SECRET` | 会话与 OAuth state 的签名密钥，≥32 字节随机 |
| `JWT_TTL_HOURS` | 默认 168 |
| `COOKIE_SECURE` | 生产 `true`（需 HTTPS） |
| `CORS_ORIGINS` | 逗号分隔 |
| `POST_LOGIN_REDIRECT` | 默认 `/` |
| `FEISHU_APP_ID` / `FEISHU_APP_SECRET` / `FEISHU_REDIRECT_URI` | 飞书自建应用；回调地址必须与开放平台登记一致 |
| `FEISHU_WEBHOOK_URL` | 可选，审批/报告通知机器人 |

### LLM / embedding

| 变量 | 默认 | 说明 |
|---|---|---|
| `LLM_BASE_URL` | `https://api.deepseek.com/v1` | OpenAI 兼容 |
| `LLM_API_KEY` | 空 | 空时运行会失败但服务可启动 |
| `LLM_MODEL_DEFAULT` / `LLM_MODEL_REASONER` | `deepseek-chat` / `deepseek-reasoner` | |
| `LLM_MAX_TOKENS` / `LLM_MAX_TOKENS_REPORT` | 2400 / 3200 | 推理模型需留余量 |
| `LLM_PRICE_INPUT_CNY_PER_M` / `LLM_PRICE_OUTPUT_CNY_PER_M` | 2 / 8 | 成本折算，本地模型可设 0 |
| `EMBEDDING_PROVIDER` | `openai_compat` | `openai_compat` \| `ollama` \| `fake` |
| `EMBEDDING_BASE_URL` / `EMBEDDING_MODEL` / `EMBEDDING_DIM` | 本机 Ollama / `bge-m3` / 1024 | 换模型必须重建向量 |
| `RERANK_BASE_URL` / `RERANK_MODEL` | 空（关闭） | 开启后知识库检索走 rerank |

### 其他

| 变量 | 说明 |
|---|---|
| `INGEST_TOKEN` | C360 推送凭证；生产必须非空 |
| `KB_ROOT` | 语料根目录；compose 固定为 `/data/xinqidian` |
| `POSTGRES_PASSWORD` / `APP_DB_PASSWORD` / `RO_DB_PASSWORD` | 仅供 compose 插值与初始化脚本使用 |
| `API_WORKERS` / `API_PORT` / `WEB_PORT` | 默认 2 / 8000 / 80 |
| `KB_LOCAL_DIR` / `BACKUP_KEEP_DAYS` | 宿主语料路径 / 备份保留天数（14） |

### ⚠️ `deploy/.env` 与 compose 插值

`env_file: deploy/.env` 只把变量注入容器，**不参与 compose 文件里的 `${VAR}` 插值**。插值变量（三个数据库密码、`WEB_PORT`、`KB_LOCAL_DIR`）来自 shell 环境或项目根目录的 `.env`。启动时必须显式指定：

```bash
docker compose --env-file deploy/.env up -d --build
```

否则会报 `POSTGRES_PASSWORD required`。也可以把同名变量导出到 shell。

## 3. 首次部署

```bash
# 1. 准备环境文件
cp deploy/.env.example deploy/.env
$EDITOR deploy/.env            # 填飞书、LLM、数据库密码、INGEST_TOKEN、JWT_SECRET
chmod +x deploy/*.sh deploy/postgres/*.sh

# 2. 准备知识库语料（可选，不挂载则 RAG 为空）
export KB_LOCAL_DIR=~/Desktop/feishuCLI_claude/xinqidian

# 3. 启动
docker compose --env-file deploy/.env up -d --build

# 4. 验证
curl -s http://127.0.0.1/api/health
docker compose --env-file deploy/.env ps
docker compose --env-file deploy/.env logs -f api
```

首次启动顺序：postgres 建库并执行 `init-roles.sh` → api 迁移 + 授权 → web 就绪。`init-roles.sh` **只在新数据卷上执行**；已有卷缺角色时需手工创建或重建卷（会丢数据，谨慎）。

### 导入生产快照

在 api 容器内执行（或本机连库）：

```bash
docker compose --env-file deploy/.env exec api \
  python -m scripts.import_dashboard \
  --source /data/xinqidian/03_topics/customer-ai-quota/snapshots/2026-07-17/customer_ai_dashboard_20260717
```

导入是单事务，失败自动回滚，对账结果写 `biz.import_runs`。导入后核对：344 客户、107,745 行、`total` 合计 32,667,955。

### 建第一个管理员

飞书扫码登录一次（此时是 `member`），然后：

```bash
docker compose --env-file deploy/.env exec api \
  python -m scripts.set_user_role --name 你的名字 --role admin
```

`--open-id ou_xxx` 更精确。之后可在库里直接改角色（`agent.users.role`），即时生效。

### 建知识库索引

```bash
docker compose --env-file deploy/.env exec api \
  python -m scripts.index_knowledge --root /data/xinqidian
docker compose --env-file deploy/.env exec api \
  python -m scripts.seed_eval_cases
docker compose --env-file deploy/.env exec api \
  python -m scripts.eval_rag
```

## 4. 升级

1. 先备份（见下节），确认 `backups` 卷里有新 dump。
2. `docker compose --env-file deploy/.env build api worker web`
3. `docker compose --env-file deploy/.env up -d`
4. api 入口自动 `alembic upgrade head`；观察 `logs api` 直到 `/api/health` 为 `ok`。

迁移在单容器入口执行，没有分布式锁；多副本部署时应改为独立的一次性 job。

## 5. 健康检查

| 端点 | 用途 |
|---|---|
| `GET /api/health` | 始终 200，逐项报告 db/redis/llm/embedding；compose healthcheck 用它 |
| `GET /healthz` | 存活探针 |
| `GET /readyz` | DB 或 Redis 不可用返回 503 |

`llm.ok` 只表示配置了 API key，不会发真实请求；`status=degraded` 常见原因是 Redis 未启动（只影响 worker 与停止冗余，聊天仍可用）。

## 6. 备份与恢复

备份服务每 24 小时执行一次：

```
pg_dump --format=custom --no-owner -f /backups/xinqidian-<UTC时间>.dump
```

先写 `.partial` 再原子改名；保留 `BACKUP_KEEP_DAYS`（默认 14）天。

手工备份：

```bash
docker compose --env-file deploy/.env exec backup sh -c \
  'pg_dump --format=custom --no-owner -f /backups/manual-$(date -u +%Y%m%dT%H%M%SZ).dump'
```

恢复（会覆盖同名对象，先确认目标库为空或已额外备份）：

```bash
docker compose --env-file deploy/.env exec backup sh -c \
  'pg_restore --host postgres --username postgres --dbname xinqidian \
   --clean --if-exists /backups/xinqidian-YYYYMMDDTHHMMSSZ.dump'
```

恢复后执行 `alembic upgrade head`（如版本落后）并检查 `/api/health`。建议每季度做一次恢复演练到临时库。

## 7. 扩缩容与限制

- `API_WORKERS` 默认 2。**停止功能是进程内实现**：stop 请求落到另一 worker 时不会中断当前流。要严格保证「停止 <1s」，设 `API_WORKERS=1`，或在网关做会话粘滞。
- SSE 长连接：`/api/chat` 代理读超时 600s；网关/负载均衡必须关闭响应缓冲。
- 数据库连接池：每进程 `DB_POOL_SIZE`（10）+ `DB_MAX_OVERFLOW`（10），按副本数估算 `max_connections`。
- worker 只有夜间索引一个任务；embedding 服务不可用时索引会退化为关键词-only，不阻塞 API。

## 8. 常见故障

| 现象 | 原因 | 处理 |
|---|---|---|
| compose 报 `POSTGRES_PASSWORD required` | 没带 `--env-file` | 加 `--env-file deploy/.env` |
| api 启动即退出 | `DATABASE_URL` 缺失/密码错、迁移失败 | `logs api` 看 alembic 输出 |
| `/api/health` degraded | Redis 未起 | 启动 redis 或忽略（worker 不可用） |
| 回答成块出现 | 代理缓冲未关 | 检查 nginx/网关 `proxy_buffering` |
| 停止按钮无效 | 多 worker、请求落到别的进程 | `API_WORKERS=1` 或粘滞 |
| 报告审批卡 pending | run 被断连/超时 | 查 `agent.approvals.expires_at`；24h 后自动过期 |
| 检索只有关键词结果 | embedding 服务不可达 | 修 `EMBEDDING_BASE_URL`，跑 reindex |
| `run_sql` 报无权限 | 未配置只读 URL 或角色缺 SELECT | 跑 `scripts.grant_readonly`，检查 `DATABASE_READONLY_URL` |
| 首次登录后看不到客户 | 用户是 member 且 assignments 未命中 | 用 open_id/姓名核对 `biz.customer_assignments`，或提为 manager |

## 9. 上线清单

- [ ] `APP_ENV=production`，dev-login 返回 404
- [ ] `JWT_SECRET` 随机 ≥32 字节；三个数据库密码互不相同
- [ ] HTTPS 就绪，`COOKIE_SECURE=true`，飞书回调地址与登记一致
- [ ] `INGEST_TOKEN` 已配置并同步给 C360 采集端
- [ ] 快照导入对账通过（行数 / total 合计）
- [ ] 首个 admin 已设置；至少一名 manager
- [ ] 知识库索引完成，评测 `recall@10 ≥ 0.85`
- [ ] 备份任务已产生第一份 dump，恢复演练通过
- [ ] 网关关闭 SSE 缓冲；防火墙只暴露 web
- [ ] 演示脚本跑通：登录 → 看板 → 问答（含引用/图表）→ 报告 → 审批 → 飞书通知
