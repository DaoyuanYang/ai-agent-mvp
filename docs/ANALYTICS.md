# 分析与预测

所有分析都在 SQL 里取数、在 Python 里做确定性的计算；LLM 不参与任何数字。本文给出每个模型的口径、公式、阈值与可复算输入，便于人工核对。

## 1. 数据边界

- 锚点 `anchor = MAX(biz.customer_ai_quota.record_date)`，不是系统时间。截至 2026-12-05 本地数据锚点为 2026-07-14（快照 2026-07-17 导入了截止 07-14 的日明细）。
- 「近 90 天」= `anchor-89 … anchor`；「近 30 天」= `anchor-29 … anchor`；「上期 30 天」= `anchor-59 … anchor-30`。
- 用量合计一律用 12 个图表产品列（`SERIES`）之和；`feishu_project_ai` 只入库、不参与合计与图表，保证与旧妙搭看板可比。
- 没有数据的日期按 0 处理（预测会补日期；对比与趋势只在实际行上聚合）。

## 2. 用量分析（`query_usage`）

输入：客户集合（或全量）、起止日期、可选产品。

- 合计 `total = Σ value`，`value` 为所选产品列或 12 列合计。
- 日均 `avgDaily = round(total / days)`，`days` 为区间内**有数据的天数**（不是日历天数）。
- 环比 `changePct = (total − previousTotal) / previousTotal × 100`，上期长度为 `days`、紧邻区间之前。上期为 0 时输出 `null`，不编造百分比。
- 产品结构：12 列分别求和，只保留 >0 的产品并按降序。
- 全量模式：额外给 Top10 客户（按期间合计倒序）。
- 序列：≤45 个点原样返回；超过则按 ISO 周（周一为界）求和降采样，喂给 LLM 的上下文因此有上界。
- 图表：ECharts line（smooth、面积透明度 0.12），x 为日期或周，y 为 value。

## 3. 用量预测（`app/analytics/forecast.py`）

方法 `weekday_adjusted_linear`：

1. 取 `anchor−27 … anchor` 共 28 天，缺失日期补 0。
2. 非零天数 ≥7 时：
   - 线性斜率 `slope`（最小二乘），并夹在 `±5% × level` 内，防止单个尖峰外推成荒谬值。
   - 星期因子 `factor[w] = clamp(该星期均值 / level, 0.4, 1.8)`。
   - 预测日 `fitted = max(0, (level + slope × offset) × factor[weekday])`。
   - 置信度：非零天数 ≥18 → `high`，否则 `medium`。
3. 非零天数 <7（稀疏）：退化为**近 14 天移动平均**，星期因子全为 1，`confidence=low`。
4. 80% 区间：残差标准差 `σ = sqrt(mean(residual²))`；`offset ≤7` 时带宽 `1.28σ`，之后 `1.28σ × sqrt(offset/7)`。
5. horizon 夹在 1–180 天；输出含 `method`、`confidence`、`basis{windowDays,anchor,level,dailySlope,nonZeroDays,residualStd}`，界面上任何预测值都能据此复算。

工具入口 `forecast_usage` 用近 56 天数据喂同一算法（算法内部仍取最近 28 天窗口），默认 horizon 30 天；问题里写了「未来 N 天/月」则用解析出的 N（月按 30 天）。

预测不是承诺值，工具输出 `disclaimer` 明确提示；低置信度时合成答案必须标注。

## 4. 额度预警（`get_quota_alerts`）

数据源：每客户最新一条 `biz.customer_ai_quota_summary`（按 `scrape_time` 取最新）。

对 `ai_general` 与 `aily_special` 两组指标分别计算：

- `burn = forecastProgress / timeProgress`（时间进度为 0 或空时视为不可用）。
- 取两组中「预测进度更高」的一组作为该客户的代表指标。

严重度：

| 级别 | 条件 |
|---|---|
| `critical` | 预测进度 ≥100% 或 burn ≥1.5 |
| `warning` | 预测进度 ≥80% 或 burn ≥1.2 |
| `watch` | 预测进度 ≥50% |
| `ok` | 其余（不输出） |

排序：critical → warning → watch，同级按预测进度、再按 burn 倒序，默认截断 10 条。

前端「我的客户」额度卡使用另一套展示级 4 档（`_quota_lite`）：`destructive` / `warning` / `info` / `success`，供颜色渲染，不参与告警排序。

## 5. 商机测算（`app/analytics/opportunity.py`）

移植自 `01_clients/_batch_opportunity_2026Q3/商机测算.md`，三档加总：

```
保守 = L1
中性 = L1 + L2
激进 = L1 + L2 + L3（当前 L3 恒为 0）
```

### L1 存量保盘

- 输入：该客户全部服务单的 `service_product_arr_cny` 求和。
- 状态：任一服务单状态含「交接」→ `交接中`，否则 `服务中`。
- `value = serviceArr × 系数`，服务中 0.9，交接中 0.5。

### L2 配额扩容

- 输入：`package_arr`（当前用客户画像 `effective_arr_cny` 作为 AI 通包 ARR 的代理字段）、`forecastProgress`、`timeProgress`、`quotaRemainingDays`。
- 缺输入或 `timeProgress ≤ 0` → 0，附 reason。
- `ratio = forecast / time`；`ratio ≤ 1` → 0（未超时间进度，无缺口）。
- 紧迫度：剩余额度天数 `<30 → 1.5`，`<60 → 1.2`，`<90 → 1.0`，否则 `0.8`。
- `raw = packageArr × (ratio − 1) × 紧迫度`；`value = min(raw, packageArr × 30%)`。
- 输出保留 `rawValue` 与 `cap`，便于看出是否触顶。

### L3 行业 cross-sell

行业 SKU 矩阵与渗透率（30/50/70%）尚未接入，`value=0` 且带 `reason`，**不给虚构数字**。接入时只需替换 `score()` 里的 l3 计算。

每个 tier 输出 `formula` 与全部输入，`notes` 说明三档关系与代理字段。

## 6. 客户组合分级（`app/analytics/portfolio.py`）

阈值沿用 `portfolio-2026-08-20` 口径。初始为绿，任一条件命中则升级（红 > 黄），原因逐条返回：

| 维度 | 红 | 黄 |
|---|---|---|
| burn（预测进度/时间进度） | ≥1.5 | ≥1.2 |
| 预测进度 | ≥100% | ≥80% |
| 30 天用量趋势 | ≤−50% | ≤−30% |
| 产品集中度 HHI（90 天） | — | ≥0.6（单产品依赖） |
| 主协议到期（相对 anchor） | ≤90 天 | ≤180 天 |

- 30 天趋势 `trend = (recent − prior) / prior`，上期为 0 时 `null`（不判）。
- HHI：`Σ(产品占比²)`，无用量返回 `null`。
- 90 天无任何用量且未命中其他风险 → `unknown`（「无数据」不等于「健康」）。
- 排序：红 → 黄 → 未知 → 绿，同级按 90 天用量倒序。

## 7. 自由 SQL 守卫

`run_sql` 仅 admin/manager。入口是 chat 的 `sql` 意图：用户明确要求直连数据库（或直接贴 `select ...`）时，LLM 依据 `app/agent/sql.py` 的表/列目录生成一条查询，数字由数据库计算；生成的 SQL 与用户手写 SQL 走同一套守卫。四层防护（`app/analytics/sql_guard.py` + 只读连接）：

1. **语句形态**：只允许单条 `SELECT` / `WITH`；结尾分号会被去掉，中间出现分号直接拒绝。
2. **关键字黑名单**：insert/update/delete/drop/alter/create/truncate/grant/revoke/copy/call/do/vacuum/analyze/refresh/reindex/listen/notify/set/reset/prepare/execute，以及 `pg_sleep`、`pg_read_file`、`pg_ls_dir`、`lo_import`、`dblink`、`current_setting`；字符串字面量先剥离再检查，避免数据里的词误伤。禁止 `information_schema` / `pg_catalog`。
3. **表白名单**：只能引用 8 张 `biz` 表（customers、customer_ai_quota、customer_ai_quota_summary、customer_profile、customer_assignments、customer_quota_entitlement、customer_contact、customer_service_ticket）。必须写 schema 全名；CTE 名不算表；禁双引号标识符（否则可绕过白名单）。
4. **运行时**：`SET TRANSACTION READ ONLY`、`statement_timeout=5000ms`、无 LIMIT 时自动追加 `LIMIT 200`，连接使用 `DATABASE_READONLY_URL`（`agent_readonly` 角色，只有 `biz` 的 SELECT 权限）。

拒绝时抛 `SQLGuardError`，由工具层转成可读错误，不重试、不改写 SQL。

## 8. 复算与对账

- 每个工具输出都带输入快照（时间范围、anchor、产品、上期值、公式），可直接用 SQL 复算。
- 看板合计与 `biz.customer_ai_quota` 对账：快照导入后 344 客户、107,745 行、合计 32,667,955，与旧妙搭看板一致。
- 源 CSV 中 3 行非法日期（`2026-05/06/07`）被导入管道拒绝，均为 0 值，不影响合计。
