# 前端

`web/`：React 19 + TypeScript 5.7 + Vite 6 + Tailwind CSS v4 + ECharts 5 + React Router 7。无 UI 组件库，样式由 Tailwind 工具类与 `index.css` 里的语义类（`card`、`btn`、`btn-primary`、`chip`、`alert-*`）构成；中性色与主色通过语义 token（`surface` / `fg` / `line` / `accent`）解析，自动跟随浅色或深色主题。

## 1. 路由

| 路径 | 页面 | 说明 |
|---|---|---|
| `/login` | `pages/Login` | 飞书登录跳转 + 本地 dev-login 表单 |
| `/` | `pages/Dashboard` | 运营看板：全量/单客户、时间范围、堆叠面积图、KPI、产品结构、额度卡、CSV 导出 |
| `/customers` | `pages/MyCustomers` | 我的客户：角色 chips、额度严重度、只看风险、跳看板 |
| `/compare` | `pages/Compare` | 最多 5 家客户日用量折线 + KPI 表 |
| `/chat` | `pages/Chat` | AI 助手：会话侧栏、步骤胶囊、思考过程、图表、引用、审批卡、反馈 |
| `/approvals` | `pages/Approvals` | 审批收件箱：待办/全部、草稿全文、引用、通过/拒绝 |
| `/knowledge` | `pages/Knowledge` | 知识库：混合检索、文档列表、统计、reindex/删除（admin） |
| `/ops` | `pages/Ops` | 运营指标，仅 admin/manager（导航项按角色隐藏） |
| `*` | — | 重定向 `/` |

除 `/login` 外都包在 `Shell` 里：`useAuth()` 加载 `/api/me`，未登录重定向 `/login`。侧栏导航 `components/Layout.tsx` 按 `me.user.role` 过滤，`/ops` 只对 admin/manager 显示。

## 2. 认证与 API 客户端

- `auth.tsx`：`AuthProvider` 启动时 `GET /api/me`；监听 `window` 的 `xq:unauthorized` 事件（任何接口 401 时由 client 抛出）→ 清空 `me` → Shell 自动跳登录页。
- `api/client.ts`：`request<T>()` 统一 `credentials: "same-origin"`、`Content-Type: application/json`，非 2xx 解析 `detail` 抛 `ApiError(status, code)`；`query()` 支持数组参数重复拼接。
- `api/chat.ts`：会话 CRUD、停止、反馈，以及手写 SSE 读取器 `streamChat()`。
- `api/knowledge.ts`：检索、文档、统计、reindex、删除。
- 开发时 Vite `server.proxy` 把 `/api` 转发到 `http://localhost:8000`，因此前端代码里始终用相对路径 `/api`。
- **客户名称**：前端拿到的 `customer.name` / `customerName` 已经是服务端生成的拟真假名（如 `深圳星海科技有限公司`），可直接用于展示、URL 查询参数与 CSV 导出；不要尝试还原真实名称。假名在服务端可逆，`/api/dashboard/customers/{ name }`、`compare?names=`、知识库筛选都接受假名。

## 3. SSE 客户端

`streamChat()` 用 `fetch` + `ReadableStream`（不是 EventSource，因为需要 POST）：

1. 读字节流，`TextDecoder` 流式解码，按 `\n\n` 切帧；
2. 每帧解析 `event:` 与 `data:` 行，JSON.parse 后回调 `onEvent(event, data)`；
3. 传 `AbortSignal`，组件卸载或点「停止」时 `abort()`。

`Chat.tsx` 对事件的处理：

| 事件 | 前端行为 |
|---|---|
| `session` | 记录 `sessionId`（新会话立刻出现在侧栏）、`runId` |
| `step` | 按 `tool` 合并 start → done；错误摘要显示为红色胶囊 |
| `token` | `kind=reasoning` 进「思考过程」折叠区，否则追加正文 |
| `citation` | 按 `(documentId, section)` 去重追加 |
| `chart` | ECharts option 直接入列表渲染 |
| `approval_required` | 显示「去审批」卡片，链接 `/approvals?id=…` |
| `error` | 显示红色错误条 |
| `final` | 写入状态、延迟、token/成本、补齐 citations 与 approvalId |

没有 `stopped` 事件：点「停止」时前端先 `POST /api/chat/{runId}/stop`，再 abort 流，并**本地**把消息标为 `stopped`（显示「已停止」）。服务端以 `final.status=stopped` 落库；断连场景同理。

## 4. 正文渲染

`RichText` 是轻量渲染器，不引入 Markdown 库，支持：

- `#`–`####` 标题、`-`/`*` 无序列表、`1.`/`1、` 有序列表、空行；
- `**加粗**`；
- 以 `|` 开头的表格块（首行表头，跳过 `|---|` 分隔行）；
- `[n]` 角标引用：取第 n 条 citation 渲染为可点击角标（有 `url` 时新窗口打开），悬浮显示标题与章节。

不支持斜体、代码块、链接语法；模型输出被提示约束在纯文本 + 上述结构内。

## 5. 看板页要点

- 时间预设：全量 / 近 90 天 / 近 30 天 / 近 7 天 / 自定义。区间以接口返回的 `dataMaxDate` 为锚点计算，不用浏览器当前日期。
- 先 `GET /api/dashboard/customers` 取客户列表与行业字典；选中「全部客户」走 `/dashboard/overview`，否则走 `/dashboard/customers/{name}`。
- 图表：ECharts 堆叠面积图（`stack: "total"`），12 个产品按 total 倒序配色；`components/EChart.tsx` 封装 init/resize/dispose。
- KPI：总量、日均、覆盖天数、产品数、峰值日；产品结构显示 Top 产品占比。
- 额度卡：`quota-summary` 的 `forecastProgress` / `burnRate` 映射 4 档颜色。
- CSV 由前端把已加载的 `dates/series` 拼成表格下载，不额外请求。

## 6. 开发与构建

```bash
cd web
npm install
npm run dev        # http://localhost:5173
npm run build      # tsc --noEmit && vite build → web/dist
```

生产由 `Dockerfile.web` 构建后交给 nginx：SPA 回退 `index.html`，静态资源 7 天 immutable 缓存，`/api` 反代到 api 容器。

## 7. 主题与深色模式

- 偏好：`theme.tsx` 的 `ThemeProvider` 维护 `light | dark | system`，默认跟随系统；写入 `localStorage["xq-theme"]`。
- 应用：切换时在 `<html>` 上加/移除 `.dark` 并同步 `color-scheme`；`index.html` 的内联脚本在首屏前应用已保存的主题，避免闪烁。
- 入口：`components/ThemeToggle.tsx`（太阳/月亮）位于顶栏右侧和登录页右上角。
- 样式：`index.css` 用 `@custom-variant dark` 定义 class 策略，`@theme inline` 暴露语义 token；`:root` 为浅色值，`.dark` 为深色值。页面只使用 `bg-surface` / `text-fg` / `border-line` 等语义类，不写死 slate/white。
- 图表：ECharts 无法读取 CSS 变量，`lib/chartTheme.ts` 在渲染前为坐标轴、图例、tooltip、标题注入当前主题颜色；`EChart` 订阅主题变化并重新 `setOption`。
- 状态色（rose / amber / sky / emerald）保留 Tailwind 色阶，通过 `dark:` 变体或 `chip-*` / `alert-*` 语义类切换明暗两套底色。

## 8. 已知局限

- 不支持 Markdown 代码块/表格以外的复杂排版；超长表格横向滚动。
- 会话侧栏在 `md` 以下隐藏（移动端只能连续对话，不能切换历史会话）。
- 图表高度固定（260px），没有放大/导出。
- 审批页不能编辑草稿，只能通过/拒绝并附意见；拒绝后需重新发起报告请求。
- 没有全局状态库；各页面自行拉取数据，跨页仅通过路由参数传递客户名。
