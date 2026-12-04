# RUNBOOK — 内网 Docker Compose 部署与运维

## 1. 前置

- Linux 服务器：Docker Engine 24+、Compose v2、至少 4C/8G/50G。
- 内网对象存储或本地目录放置知识库语料（`KB_ROOT` 指向容器内 `/data/xinqidian`）。
- LLM / embedding 服务 OpenAI 兼容端点可达（本地 Ollama：`http://host.docker.internal:11434/v1`，Linux 用宿主机 IP）。
- 飞书自建应用：`app_id/app_secret`、回调 `https://<域名>/api/auth/feishu/callback`、scope `contact:user.base:readonly`。

## 2. 首次部署

```bash
git clone <repo> /opt/xinqidian && cd /opt/xinqidian
cp deploy/.env.example deploy/.env
# 编辑 deploy/.env：DATABASE_URL / DATABASE_READONLY_URL 的密码与
# POSTGRES_PASSWORD / APP_DB_PASSWORD / RO_DB_PASSWORD 保持一致；
# JWT_SECRET 用 `openssl rand -hex 32`；填飞书与 LLM 配置。
chmod +x deploy/*.sh deploy/postgres/*.sh
docker compose up -d --build
docker compose ps          # 关注 api 的 healthy 状态
curl -s http://127.0.0.1/api/health
```

- `postgres` 首次初始化（空卷）执行 `deploy/postgres/init-roles.sh`：装 vector/pg_trgm/pgcrypto，建 `app_rw`、`agent_readonly` 两个角色。**已有数据卷不会重跑**，角色需手工补建后再执行 `python -m scripts.grant_readonly`。
- `api` 容器 entrypoint：`alembic upgrade head` → `scripts.grant_readonly`（幂等授 `biz` 只读）→ `uvicorn --workers 2`。
- `worker` 跑 `arq app.workers.settings.WorkerSettings`，每日 02:17 增量索引知识库。
- `web` nginx 监听 `${WEB_PORT:-80}`，`/api/chat` 已关闭缓冲（SSE 必须）。

### 导入业务数据

```bash
docker compose exec api python -m scripts.import_dashboard --source /data/snapshots/2026-07-17/customer_ai_dashboard_20260717
docker compose exec api python -m scripts.index_knowledge
docker compose exec api python -m scripts.seed_eval_cases
docker compose exec api python -m scripts.eval_rag      # recall@10 < 0.85 退出码 2
```

### 首个管理员

```bash
docker compose exec api python -m scripts.set_user_role --name 张三 --role admin
```

## 3. 日常运维

| 操作 | 命令 |
|---|---|
| 查看日志 | `docker compose logs -f api worker` |
| 重启 API | `docker compose restart api` |
| 升级 | `git pull && docker compose up -d --build`（入口自动迁移） |
| 健康 | `curl -sf https://<域名>/api/health`（DB/Redis/LLM/embedding 逐项） |
| 手动索引 | `docker compose exec worker arq --watch app.workers.settings.WorkerSettings` 或 exec api 跑 `scripts.index_knowledge` |
| 评测 | `docker compose exec api python -m scripts.eval_rag`（结果写 `agent.eval_runs`，`/ops` 页可见） |

### 备份与恢复

- `backup` 服务每 24h `pg_dump --format=custom` 到 `backups` 卷，保留 14 天（`BACKUP_KEEP_DAYS`）。
- 恢复演练（每季度）：

```bash
docker compose exec backup sh -c 'pg_restore --clean --if-exists -d xinqidian /backups/xinqidian-<stamp>.dump'
```

恢复前先停 `api worker`，恢复后重启并跑 `curl /api/health` 与一次看板查询对账。

## 4. 故障排查

**LLM 超时 / 空回答**
- 现象：run 状态 `failed`，`error_code=empty_completion`，回答提示「模型只返回了思考过程」。
- 处理：确认 Ollama/模型服务负载；调大 `LLM_MAX_TOKENS`（报告用 `LLM_MAX_TOKENS_REPORT`）；让用户重试或拆小问题。

**SSE 无输出或一次性吐出**
- 检查 nginx `location /api/chat` 是否仍有 `proxy_buffering off`、`proxy_read_timeout 600s`；反向代理链路（公司网关）是否也关闭了缓冲。

**停止不生效**
- 停止依赖调用进程内的 `asyncio.Event`，必须保证 `--workers` 与 sticky 同一实例；多实例需前置会话粘滞或改 Redis 取消键（v2）。

**run 卡在 running**
- 前端断连由 `_mark_stopped` 落库 `stopped/client_disconnected`；若服务进程被强杀，手工修正：
  `UPDATE agent.runs SET status='stopped', finished_at=now() WHERE status='running' AND created_at < now() - interval '10 minutes';`

**`run_sql` 报权限错误**
- 确认 `.env` 的 `DATABASE_READONLY_URL` 指向 `agent_readonly`，且执行过 `scripts.grant_readonly`；未配置时回退主库（仍走只读事务，但不隔离权限）。

**审批收不到飞书通知**
- `FEISHU_WEBHOOK_URL` 为空时 `sendStatus=disabled` 属预期；填写后重试发送失败会记 `failed`，检查 webhook 与出口网络。

**迁移失败**
- `docker compose logs api | grep -i alembic`；修复后 `docker compose exec api alembic upgrade head` 单独重跑。

## 5. 上线检查清单

- [ ] `deploy/.env` 未入库；所有 `CHANGE_ME` 已替换；`COOKIE_SECURE=true`
- [ ] 飞书回调域名与 scope 已配置；HTTPS 证书有效
- [ ] `api_rw`/`agent_readonly` 角色存在，`biz` 只读授权生效
- [ ] 仅暴露 `web` 端口；`postgres`/`redis` 不对公网开放
- [ ] 备份已成功运行一次，恢复演练通过
- [ ] `scripts/eval_rag` PASS（recall@10 ≥ 0.85）
- [ ] 50 并发 SSE 压测（k6/locust）通过，停止 <1s
