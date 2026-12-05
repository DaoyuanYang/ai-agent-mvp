# RAG 评测

评测回答一个问题：**改检索相关代码或语料后，召回有没有退化**。当前只评检索层（recall / MRR），不评答案忠实度。

## 1. 评测集

`scripts/seed_eval_cases.py` 从已索引语料确定性地生成 100 题，写入 `agent.eval_cases`：

| 类别 | 题数 | 生成方式 | 金标 |
|---|---|---|---|
| `customer` | 80 | 在全部客户全景文档中均匀抽 40 篇，每篇 2 种问法（8 个模板轮换） | 该文档的 `source_key` |
| `topic` | 20 | 在专题/报告文档中均匀抽 10 篇，每篇 2 种问法 | 该文档的 `source_key` |

- 客户题模板覆盖：全景情况、使用现状与机会、关键人/风险/续约、业务模式与历史、最大风险与跟进、已落地场景与需求、用量与额度、下季度重点。
- 专题题模板：核心结论/方法/数据、主要结论与依据。
- 幂等：按 `id` upsert（`cust-01…cust-80`、`topic-01…topic-20`），重跑覆盖问题与金标。
- 每题只有一个相关文档，因此 recall 的定义是「金标文档是否出现在前 K 条」。

## 2. 运行

```bash
# 前置：语料已索引
uv run python -m scripts.index_knowledge --root ~/Desktop/feishuCLI_claude/xinqidian

# 生成/刷新题目
uv run python -m scripts.seed_eval_cases

# 跑评测（写入 agent.eval_runs / eval_results）
uv run python -m scripts.eval_rag

# 只跑前 10 题、不落库
uv run python -m scripts.eval_rag --no-store --limit-cases 10
```

`--limit` 控制每题检索条数（默认 10，指标仍按 5/10 切）。脚本用 `hybrid_search(scope=None, use_rerank=False)`，即管理员视角、纯 RRF。

## 3. 指标

对第 i 题：

- `first_rank` = 检索结果中第一个金标 `source_key` 的名次（1 起）。
- `recall@5` = `first_rank ≤ 5`；`recall@10` = `first_rank ≤ 10`；`MRR` = `1/first_rank`（未命中为 0）。

按 `customer` / `topic` / `overall` 三类聚合求均值，写入 `eval_runs.metrics`：

```json
{
  "customer": {"cases": 80, "recall@5": 1.0, "recall@10": 1.0, "mrr": 0.99},
  "topic":    {"cases": 20, "recall@5": 1.0, "recall@10": 1.0, "mrr": 0.95},
  "overall":  {"cases": 100, "recall@5": 1.0, "recall@10": 1.0, "mrr": 0.983}
}
```

`eval_runs` 记录 `git_sha`、`status`、`finished_at`；`eval_results` 每题一行（`retrieved`、recall、MRR），便于定位退化题目。`/api/ops/quality` 展示最新一次 `done` 的指标。

## 4. 门禁

- 阈值：`overall.recall@10 ≥ 0.85`。
- 未达标时 `scripts.eval_rag` 退出码 `2`；其余成功为 `0`，无题目/依赖缺失为 `1`。
- 可作为 CI 步骤，但需要真实 PostgreSQL + 已索引语料 + embedding 服务（或用 `EMBEDDING_PROVIDER=fake` 跑纯关键词基线）。

## 5. 当前基线

2026-12-04 本地（240 文档 / 4,781 切块，bge-m3）：

| 指标 | overall | customer | topic |
|---|---|---|---|
| recall@5 | 1.000 | 1.000 | 1.000 |
| recall@10 | 1.000 | 1.000 | 1.000 |
| MRR | ≈0.983 | ≈0.988 | ≈0.950 |

**这是乐观基线，不能当作线上质量**：

- 问法模板化，同一客户 8 个模板几乎都含客户名，向量与关键词都容易命中；
- 专题题直接引用文档标题，标题又参与嵌入文本（`_embedding_text` 注入标题），相当于给了答案线索；
- 每题单一相关文档，不评「多来源综合」与「答案是否忠实于原文」；
- 不覆盖数据类问题（是否调对工具、SQL 结果是否正确），这部分目前靠人工抽查与 `run_steps` 复算；
- 评测不过权限过滤（scope=None），不验证越权可见性；越权由接口层测试覆盖。

## 6. 提升方向

1. 增加更难的改写问法：不含客户全名（只写简称/行业/产品），引入近义客户名干扰。
2. 多金标题：一题允许 2–3 个相关 `source_key`，改用 MAP/nDCG。
3. 增加答案级指标：引用覆盖率、无引用断言比例、LLM judge faithfulness（需固定 judge prompt 与抽样规则）。
4. 数据类问题单独一套用例：断言路由意图、工具名与关键数字（可与 SQL 复算对比）。
5. 评测纳入 CI 后固定 embedding 后端与语料快照，否则指标不可比。
