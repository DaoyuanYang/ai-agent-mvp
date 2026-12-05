# RAG 检索链路

知识库是本地 Markdown 语料 → 标题感知切块 → bge-m3 向量 → PostgreSQL（pgvector + 全文 + trigram）三路召回 → RRF 融合 → 可选 rerank → 权限过滤 → 引用。

## 1. 语料与加载

根目录 `KB_ROOT`（默认 `~/Desktop/feishuCLI_claude/xinqidian`），只读以下位置（`app/rag/loader.py`）：

| 路径 | doc_type | 可见性 | 客户 |
|---|---|---|---|
| `01_clients/<客户>/outputs/客户全景文档.md` | `customer_overview` | `customer` | 目录名 |
| `03_topics/**/*.md` | `topic` | `team` | — |
| `reports/**/*.md` | `report` | `team` | — |

- 单文件上限 800 KB，超限或读取失败静默跳过。
- `source_key` = 相对根目录的路径（同时是唯一键，`(source_type, source_key)` 唯一）。
- `title` 取第一个一级标题，缺省用文件名；`content_hash` = 文件内容 SHA-256。
- 客户归属：先按标准名/别名精确匹配 `biz.customers`，再按归一化名匹配，仍失败则用 `pg_trgm similarity > 0.35` 取最相似客户；都对不上则 `customer_id=null`（只有 team/public 可见性才会对 member 可见）。

语料当前规模：240 文档 / 4,781 切块（客户全景 79 份 + 专题/报告）。

## 2. 切块（`app/rag/chunker.py`）

1. 文本 NFKC 归一，去除零宽字符。
2. 按 Markdown 标题切节，维护标题栈，`section_path` 形如 `一、客户概况 / 1.2 业务模式`。
3. 单节估算 token ≤800 直接成一叶；超过则按句切（`。！？!?；;` 与换行），保留约 80 token 重叠；单句仍超 800 字符时按字符硬切（步长 800−80）。
4. 相邻且标题路径相同的小碎片（<24 token）尽量并入前一块。
5. token 估算：CJK 字符按 1，其他按 4 字符 ≈ 1。

每块存 `content`（原文）、`section_path`、`token_count`、`seq`。

## 3. 向量化（`app/rag/embedder.py`）

- OpenAI 兼容 `POST {EMBEDDING_BASE_URL}/embeddings`，默认本地 Ollama bge-m3，`EMBEDDING_DIM=1024`。
- 批大小 16；每批失败重试 2 次（0.5s / 1.0s 退避）；返回条数或维度不符即报错。
- 嵌入文本 = `客户 · 文档标题 · 章节\n` + 切块正文，让同一段话在不同客户语境下可区分。
- `EMBEDDING_PROVIDER=fake` 时为确定性哈希向量，只用于测试。
- 失败策略：整篇文档的向量调用失败时，切块仍落库但 `embedding=NULL`（关键词/trigram 仍可召回），文档状态 `embedded_partial`；`scripts.index_knowledge` 与管理员 `POST /api/knowledge/reindex` 可补向量。

## 4. 索引与增量

写库逻辑见 `app/rag/indexer.py`：

- 现有文档 `status=active` 且 `content_hash` 相同且已有切块 → 跳过（`docsSkipped`）。
- 否则更新文档元数据，删除旧切块后重写；每篇文档一个 savepoint，单文件失败不影响整批。
- 关键词文本：`content_tokens` = 客户名 + 标题 + 章节 + 正文的 jieba 搜索模式分词（小写、去重、去标点）；`ts_tokens` 是生成列 `to_tsvector('simple', content_tokens)`。
- 索引：`chunks.embedding` HNSW（cosine）、`chunks.ts_tokens` GIN、`chunks.content` pg_trgm GIN。
- 清理（prune）：本次加载的 `local_md` 文档集合之外、仍为 `active` 的文档置为 `archived`（语料删除/改名即下线，不物理删除）。

触发：

| 方式 | 命令/任务 | 说明 |
|---|---|---|
| 手工全量 | `uv run python -m scripts.index_knowledge --root <KB_ROOT>` | 支持 `--clients-only` / `--topics-only` / `--no-embed` / `--no-prune` |
| 夜间增量 | arq `index_knowledge`（cron 02:17，`app/workers/settings.py`） | 依赖 Redis；hash 未变即跳过 |
| 补向量 | `POST /api/knowledge/reindex?limit=200` | 为 `embedding IS NULL` 的切块补算 |

## 5. 检索（`app/rag/retriever.py`）

三路各取 Top30（`CANDIDATES=30`），只检索 `status=active` 且通过可见性过滤的文档：

| 路 | 查询 | 排序 |
|---|---|---|
| vector | 问题向量与 `embedding` 余弦距离 | 距离升序；embedding 服务不可用时跳过本路 |
| keyword | jieba 分词前 40 个以 `\|` 组成 `to_tsquery('simple', …)` | `ts_rank_cd` 降序 |
| trigram | `content ILIKE '%问题%'` | `word_similarity` 降序；异常时静默返回空（best-effort） |

融合：RRF，`score = Σ 1/(60 + rank + 1)`（rank 从 0 起），取前 30。

rerank（默认关闭）：`RERANK_BASE_URL` 非空时把融合结果的前 30 块（每块截 4000 字）POST 到 `{base}/rerank`（`model=RERANK_MODEL`，`top_n=limit`），按返回的 `relevance_score`/`score` 排序并打 `rerank` 路由标记；HTTP 失败或返回非法索引时回退 RRF 顺序。

默认返回 8 条（`DEFAULT_LIMIT=8`）。对话工具的 `rag_search` 用 6 条且关闭 rerank（延迟优先）；知识库接口默认 8 条且启用 rerank。

可见性过滤（`_visible`）：admin/manager（scope=None）不过滤；member 只能看到 `visibility in ('team','public')` **或** `customer_id` 在其 scope 内的文档。因此客户级文档若客户名未能归一，`customer_id=null`，member 不可见。

`Hit.citation()` 输出 `{documentId, chunkId, title, section, customer, sourceKey, docType, url}`，对话中以 `citation` 事件下发，前端渲染为可点击引用。

## 6. 引用与答案纪律

- 合成 prompt 要求每个来自文档的事实标 `[n]`，`n` 对应本轮 citations 顺序。
- 没有工具或引用支撑的数字与断言不允许出现（见 [AGENT.md §5](AGENT.md#5-合成prompt-与-token-预算)）。
- 引用只带文档 id 与章节，不内联全文；前端点击可查看来源信息（`url` 为源文档链接，本地语料通常为空）。

## 7. 调参入口

| 变量 | 默认 | 影响 |
|---|---|---|
| `KB_ROOT` | `~/Desktop/feishuCLI_claude/xinqidian` | 语料根目录（容器内挂载到 `/data/xinqidian`） |
| `EMBEDDING_BASE_URL` / `EMBEDDING_MODEL` / `EMBEDDING_DIM` | Ollama / `bge-m3` / 1024 | 换 embedding 模型必须同步改维度并重建向量 |
| `RERANK_BASE_URL` / `RERANK_MODEL` | 空（关闭） | 开启后检索延迟增加，评测/对话默认不用 |
| `RRF_K` / `CANDIDATES` / `DEFAULT_LIMIT` | 60 / 30 / 8 | 代码常量，调整需回归评测 |

改切块参数（800/80/24）或 embedding 后必须重建索引：`index_knowledge --no-prune` 不会因 hash 未变而重切，需要先清空 `agent.chunks` 或换 `source_key` 前缀；重建后重跑评测。

## 8. 已知局限

- 语料是本地文件，不与飞书在线文档同步；更新靠重新跑索引。
- 中文全文检索依赖应用层 jieba（无 zhparser），同义词与长句改写主要靠向量路兜底。
- trigram 路由对整个问题串做 ILIKE，长问句命中率低，实际贡献主要来自短查询。
- 文档权限只到「客户级 / 团队级 / 公开」三档，没有按人/部门授权。
