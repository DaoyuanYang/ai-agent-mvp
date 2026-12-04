// AI Agent MVP —— 前端单页逻辑（从 agent_mvp.py 内嵌字符串拆出，见 P3）
// 结构：0 基础工具/配置 → 1 健康检查 → 2 渲染器 → 3 会话侧栏/回放 → 4 SSE 分发 → 5 发送/解析 → 6 事件绑定

// ---- 0. 基础工具与配置恢复（localStorage 只记 base_url/model/后端类型/主题/最后会话，key 不落存储）
const $ = s => document.querySelector(s);
const PRESET = "我的 IT 基础设施学习路线图里，W3 网络这周要做哪几个实验？";
const WELCOME = '<div class="msg final muted">点击右下「▶ 预设任务」跑一次最小验证：agent 会自己 <b>list_dir → read_file</b> 找到你的学习路线图并回答 W3 的 5 个实验。</div>';
let busy = false, apiKeyMem = "", abortCtrl = null, curSession = null;
let streamBubble = null, reasonNode = null, stopFallback = null;   // P6 流式渲染态

const cfg = JSON.parse(localStorage.getItem("mvp_cfg") || "{}");
if (cfg.type) document.querySelector('input[name=be][value=' + cfg.type + ']').checked = true;
if (cfg.base) $("#baseUrl").value = cfg.base;
if (cfg.model) $("#model").value = cfg.model;

function toggleApi() {
  $("#apiFields").style.display =
    document.querySelector('input[name=be]:checked').value === "api" ? "flex" : "none";
}
document.querySelectorAll('input[name=be]').forEach(r => r.onchange = () => { toggleApi(); saveCfg(); });
["baseUrl", "model"].forEach(id => $("#" + id).oninput = saveCfg);
function saveCfg() {
  localStorage.setItem("mvp_cfg", JSON.stringify({
    type: document.querySelector('input[name=be]:checked').value,
    base: $("#baseUrl").value, model: $("#model").value
  }));
}
toggleApi();
$("#apiKey").oninput = e => { apiKeyMem = e.target.value; };  // key 只进内存，不进 localStorage

// 主题：localStorage 显式选择优先，否则跟随系统（CSS prefers-color-scheme）
function applyTheme(t) {
  if (t) document.documentElement.dataset.theme = t;
  else delete document.documentElement.dataset.theme;
}
applyTheme(localStorage.getItem("mvp_theme"));
$("#themeBtn").onclick = () => {
  const cur = document.documentElement.dataset.theme
    || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark");
  const next = cur === "dark" ? "light" : "dark";
  localStorage.setItem("mvp_theme", next);
  applyTheme(next);
};

// ---- 1. 健康检查：Ollama 状态点亮顶栏圆点；local_config 用来预填自定义 API 表单
fetch("/api/health").then(r => r.json()).then(h => {
  $("#ollamaDot").className = "dot" + (h.ollama ? " ok" : "");
  $("#ollamaChip").lastChild.textContent = h.ollama ? ("Ollama 在线 " + h.ollama_version) : "Ollama 未启动";
  const lc = h.local_config;               // config.json 兜底：仅在本地无记录时预填
  if (lc && lc.loaded) {
    if (!cfg.base && lc.base_url) $("#baseUrl").value = lc.base_url;
    if (!cfg.model && lc.model) $("#model").value = lc.model;
    if (lc.api_key_env) $("#apiKey").placeholder = "留空则用服务端环境变量 " + lc.api_key_env;
  }
}).catch(() => {});

// ---- 2. 渲染：所有用户/模型内容都过 esc() 转义后再进 innerHTML（防注入）
function el(html) { const d = document.createElement("div"); d.innerHTML = html.trim(); return d.firstChild; }
function esc(s) { return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;"); }
function scroll() { const m = $("#timeline"); m.scrollTop = m.scrollHeight; }
function add(html) { $("#timeline").appendChild(el(html)); scroll(); }

function metrics(s) {
  $("#mTurns").textContent = s.turns; $("#mTools").textContent = s.tool_calls;
  $("#mTokens").textContent = (s.prompt_tokens || 0) + (s.completion_tokens || 0);
  $("#mTime").textContent = (s.elapsed || 0) + "s";
}
function resetMetrics() {
  $("#mTurns").textContent = $("#mTools").textContent =
    $("#mTokens").textContent = $("#mTime").textContent = "–";
}

function renderUser(text) { add('<div class="msg user">' + esc(text) + '</div>'); }

function renderStep(d) {
  if (d.type === "llm_call") {
    reasonNode = null;                 // 新一轮开始：上一轮的实时思考块已定格，本轮另起
    add('<div class="step">⚙ 第 <span class="t">' + d.turn +
      '</span> 轮 · 调用模型 <span class="t">' + esc(d.model) + '</span></div>');
  } else if (d.type === "reasoning") {
    if (reasonNode) return;            // 流式已实时渲染过本段思考，不重复堆一块
    const node = el('<div class="step">🧠 <details><summary>模型思考片段</summary>' +
      esc(d.text) + '</details></div>');
    // 流式答案气泡可能已存在：插到它前面，别把思考排到答案底下
    if (streamBubble) $("#timeline").insertBefore(node, streamBubble);
    else $("#timeline").appendChild(node);
    scroll();
  }
  else if (d.type === "tool_call") add('<div class="step tool">' +
    (d.turn === "…" ? "🔧 工具 " : "🔧 第 " + d.turn + " 轮 · 工具 ") +
    '<span class="t">' + esc(d.name) + '</span><pre>' + esc(JSON.stringify(d.args, null, 2)) + '</pre></div>');
  else if (d.type === "tool_result") add('<div class="step res">📤 ' + esc(d.name) + ' 返回<pre>' +
    esc(d.text) + '</pre></div>');
  else if (d.type === "note") add('<div class="step note">⚠ ' + esc(d.text) + '</div>');
}

// 渲染最终答案气泡并返回元素（P6 流式会复用：先建气泡再往里追加 token）
function renderFinal(text, stats) {
  const node = el('<div class="msg final"></div>');
  node.textContent = text;              // textContent 转义，防注入
  $("#timeline").appendChild(node); scroll();
  if (stats) metrics(stats);
  return node;
}
function renderError(message, stats) {
  const node = el('<div class="msg err"></div>');
  node.textContent = "✕ " + message;
  $("#timeline").appendChild(node); scroll();
  if (stats) metrics(stats);
}

// 从 OpenAI 形状消息派生时间线节点（会话历史回放用，见 §3 openSession）
function renderMessage(m) {
  if (m.role === "user") renderUser(m.content);
  else if (m.role === "assistant") {
    if (m.tool_calls) for (const tc of m.tool_calls) {
      const fn = tc.function || {};
      let args = fn.arguments;
      try { args = JSON.parse(args); } catch (e) { args = { _invalid_json: true, _raw: String(args) }; }
      renderStep({ type: "tool_call", turn: "…", name: fn.name || "?", args });
    }
    if (m.content) renderFinal(m.content, null);
  } else if (m.role === "tool") {
    renderStep({ type: "tool_result", turn: "…", name: m.name || "tool", text: m.content });
  }
}

// ---- 3. 会话侧栏与回放：GET /api/sessions 列表，点击整段回放，删除带 confirm
function relTime(iso) {
  const t = new Date(iso), diff = (Date.now() - t.getTime()) / 1000;
  if (!iso || isNaN(diff)) return "";
  if (diff < 60) return "刚刚";
  if (diff < 3600) return Math.floor(diff / 60) + " 分钟前";
  if (diff < 86400) return Math.floor(diff / 3600) + " 小时前";
  if (diff < 86400 * 30) return Math.floor(diff / 86400) + " 天前";
  return t.toLocaleDateString();
}

async function loadSessions() {
  try {
    const r = await fetch("/api/sessions");
    const items = (await r.json()).sessions || [];
    const box = $("#sessionItems");
    box.innerHTML = "";
    if (!items.length) {
      box.innerHTML = '<div class="sess muted" style="cursor:default">暂无会话</div>';
      return items;
    }
    for (const s of items) {
      const node = el('<div class="sess' + (s.id === curSession ? " active" : "") +
        '" data-id="' + esc(s.id) + '"><span class="title">' + esc(s.title) +
        '</span><span class="time muted">' + esc(relTime(s.updated_at)) +
        '</span><button class="del" title="删除会话">✕</button></div>');
      box.appendChild(node);
    }
    return items;
  } catch (e) { return []; }
}

async function openSession(id) {
  if (busy || !id) return;                     // 运行中禁切换
  try {
    const r = await fetch("/api/sessions/" + encodeURIComponent(id));
    if (!r.ok) { localStorage.removeItem("mvp_last_session"); return newSession(); }
    const s = await r.json();
    curSession = s.id;
    window.__mvpSessionId = s.id;
    localStorage.setItem("mvp_last_session", s.id);
    $("#timeline").innerHTML = "";
    (s.messages || []).forEach(renderMessage);
    const runs = s.runs || [];
    if (runs.length && runs[runs.length - 1].stats) metrics(runs[runs.length - 1].stats);
    else resetMetrics();
    scroll();
    loadSessions();                            // 刷新 active 高亮
  } catch (e) { renderError("会话回放失败：" + e); }
}

function newSession() {
  if (busy) return;                            // 运行中禁切换
  curSession = null;
  window.__mvpSessionId = null;
  localStorage.removeItem("mvp_last_session");
  $("#timeline").innerHTML = WELCOME;
  resetMetrics();
  loadSessions();
}

async function delSession(id, title) {
  if (busy) return;
  if (!confirm("删除会话「" + (title || id) + "」？消息记录不可恢复。")) return;
  try {
    await fetch("/api/sessions/" + encodeURIComponent(id), { method: "DELETE" });
    if (id === curSession) newSession();
    else loadSessions();
  } catch (e) { renderError("删除失败：" + e); }
}

$("#sessionItems").addEventListener("click", e => {
  const del = e.target.closest(".del");
  const row = e.target.closest(".sess[data-id]");
  if (del && row) {
    e.stopPropagation();
    delSession(row.dataset.id, row.querySelector(".title").textContent);
    return;
  }
  if (row) openSession(row.dataset.id);
});
$("#newSessionBtn").onclick = newSession;

// 启动：先列侧栏，再恢复上次会话（不存在则停在欢迎页）
loadSessions().then(items => {
  const last = localStorage.getItem("mvp_last_session");
  if (last && items.some(s => s.id === last)) openSession(last);
  else localStorage.removeItem("mvp_last_session");
});

// ---- 4. SSE 事件分发：step 上时间线，final/error 填顶栏指标，done 解锁按钮
function handle(ev, d) {
  if (ev === "session") {
    // 服务端首帧回传会话 id：记下供下一轮 POST 带上，并持久化到 localStorage
    curSession = d.id;
    window.__mvpSessionId = d.id;
    localStorage.setItem("mvp_last_session", d.id);
  } else if (ev === "token") {
    // token 级增量：只用 appendChild/textContent 长文字，绝不重建 innerHTML（防抖动+防注入）
    if (d.kind === "reasoning") {
      if (!reasonNode) {
        reasonNode = el('<div class="step">🧠 <details open><summary>模型思考中…</summary>' +
          '<span class="rtext"></span></details></div>');
        if (streamBubble) $("#timeline").insertBefore(reasonNode, streamBubble);
        else $("#timeline").appendChild(reasonNode);
        scroll();
      }
      reasonNode.querySelector(".rtext").textContent += d.text;
    } else {
      if (!streamBubble) streamBubble = renderFinal("", null);
      if (reasonNode) { const de = reasonNode.querySelector("details"); if (de) de.open = false; }
      streamBubble.textContent += d.text;
      scroll();
    }
  } else if (ev === "step") renderStep(d);
  else if (ev === "final") {
    if (streamBubble) {                    // 流式已长出气泡：用权威文本覆盖拼接结果（幂等）
      streamBubble.textContent = d.text;
      streamBubble = null;
      if (d.stats) metrics(d.stats);
    } else renderFinal(d.text, d.stats);
    reasonNode = null;
  } else if (ev === "error") {
    if (streamBubble) { streamBubble.classList.add("partial"); streamBubble = null; }
    reasonNode = null;
    renderError(d.message, d.stats);
  } else if (ev === "stopped") {
    // 用户点停止：半截气泡标「已停止」；工具阶段被停则补一条提示
    if (streamBubble) { streamBubble.classList.add("partial"); streamBubble = null; }
    else add('<div class="step note">⏹ 已停止</div>');
    reasonNode = null;
    if (d.stats) metrics(d.stats);
  } else if (ev === "done") { busy = false; setButtons(false); loadSessions(); }
}
function setButtons(run) {
  const send = $("#send"), preset = $("#preset");
  if (run) {
    send.textContent = "■ 停止"; send.classList.add("danger"); send.disabled = false;
    preset.disabled = true;
  } else {
    send.textContent = "发送"; send.classList.remove("danger"); send.disabled = false;
    preset.disabled = false;
  }
}
function stop() {
  clearTimeout(stopFallback); stopFallback = null;
  busy = false; setButtons(false);
}

// ---- 5. 发送与 SSE 解析：POST /api/chat，按 \n\n 切帧、data: 前缀取 JSON
//    content-type 是 application/json 说明进门前就失败（如缺 key），直接弹错误气泡
async function send(msg) {
  if (busy || !msg.trim()) return;
  busy = true; setButtons(true);
  clearTimeout(stopFallback); stopFallback = null;
  streamBubble = null; reasonNode = null;
  renderUser(msg);
  resetMetrics();
  const be = document.querySelector('input[name=be]:checked').value;
  if (be === "api" && !apiKeyMem) apiKeyMem = $("#apiKey").value;
  const body = {
    message: msg, session_id: curSession,        // null/空 → 服务端新建会话
    backend: be === "ollama" ? { type: "ollama" } : {
      type: "api", base_url: $("#baseUrl").value, api_key: apiKeyMem, model: $("#model").value
    }
  };
  abortCtrl = new AbortController();
  try {
    const resp = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      signal: abortCtrl.signal
    });
    const ct = resp.headers.get("content-type") || "";
    if (ct.includes("application/json")) {           // 建后端失败：400 JSON，不是 SSE 流
      const j = await resp.json().catch(() => ({}));
      renderError(j.error || ("HTTP " + resp.status));
      stop(); return;
    }
    const reader = resp.body.getReader(), dec = new TextDecoder(); let buf = "";
    while (true) {
      const { done, value } = await reader.read(); if (done) break;
      buf += dec.decode(value, { stream: true });
      let i; while ((i = buf.indexOf("\n\n")) >= 0) {
        const chunk = buf.slice(0, i); buf = buf.slice(i + 2);
        for (const line of chunk.split("\n"))
          if (line.startsWith("data: ")) {
            try { const m = JSON.parse(line.slice(6)); handle(m.event, m.data); }
            catch (e) { /* 半帧/脏帧忽略，等下一帧 */ }
          }
      }
    }
  } catch (e) {
    if (e.name !== "AbortError") renderError("请求失败：" + e);
  }
  stop();
}

// ---- 6. 事件绑定：发送/停止 / 预设任务 / 回车发送（Shift+Enter 换行）
$("#send").onclick = () => {
  if (busy) {                                 // 运行中按钮变「■ 停止」
    // 双保险：先优雅停止（服务端在检查点收尾，发 stopped/done，历史照常落盘）；
    // 4 秒没等到 done 再断开连接兜底
    fetch("/api/stop", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: curSession }) }).catch(() => {});
    clearTimeout(stopFallback);
    stopFallback = setTimeout(() => {
      if (streamBubble) { streamBubble.classList.add("partial"); streamBubble = null; }
      if (abortCtrl) { try { abortCtrl.abort(); } catch (e) {} }
      busy = false; setButtons(false);
    }, 4000);
    return;
  }
  const v = $("#q").value; $("#q").value = ""; send(v);
};
$("#preset").onclick = () => send(PRESET);
$("#q").addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#send").click(); }
});
