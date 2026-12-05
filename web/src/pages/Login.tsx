import { useState } from "react";
import { Navigate, useLocation, useNavigate } from "react-router-dom";
import { useAuth } from "../auth";
import { ApiError } from "../api/client";
import ThemeToggle from "../components/ThemeToggle";

const ROLES = [
  { value: "admin", label: "管理员 admin" },
  { value: "manager", label: "经理 manager" },
  { value: "member", label: "成员 member" },
];

export default function LoginPage() {
  const { me, loading, login } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const [name, setName] = useState("");
  const [role, setRole] = useState("admin");
  const [openId, setOpenId] = useState("");
  const [error, setError] = useState("");
  const [submitting, setSubmitting] = useState(false);

  const from = (location.state as { from?: { pathname: string } } | null)?.from?.pathname ?? "/";

  if (loading) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-fg-faint">
        正在检查登录状态…
      </div>
    );
  }
  if (me) return <Navigate to={from} replace />;

  const submit = async (event: React.FormEvent) => {
    event.preventDefault();
    if (!name.trim()) {
      setError("请输入姓名");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      await login(name.trim(), role, openId.trim() || undefined);
      navigate(from, { replace: true });
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setError("当前环境未开放开发登录，请使用飞书扫码登录。");
      } else {
        setError(err instanceof Error ? err.message : "登录失败");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="relative flex min-h-full items-center justify-center bg-canvas px-4">
      <div className="absolute right-3 top-3">
        <ThemeToggle />
      </div>
      <div className="w-full max-w-sm">
        <div className="mb-6 flex flex-col items-center gap-2">
          <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-indigo-600 text-lg font-semibold text-white shadow-lg shadow-indigo-500/25">
            鑫
          </div>
          <div className="text-lg font-semibold tracking-tight text-fg">
            鑫企点 AI 运营平台
          </div>
          <div className="text-xs text-fg-faint">客户用量看板 · 内部员工入口</div>
        </div>

        <div className="card p-6">
          <a
            href="/api/auth/feishu/login"
            className="btn-primary w-full py-2.5"
          >
            飞书扫码登录
          </a>

          <div className="my-5 flex items-center gap-3 text-[11px] text-fg-ghost">
            <span className="h-px flex-1 bg-surface-sunken" />
            本地开发登录
            <span className="h-px flex-1 bg-surface-sunken" />
          </div>

          <form className="space-y-3" onSubmit={submit}>
            <div>
              <label className="mb-1 block text-xs font-medium text-fg-subtle">姓名</label>
              <input
                className="input w-full"
                placeholder="例如：杨道远"
                value={name}
                onChange={(event) => setName(event.target.value)}
              />
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-fg-subtle">角色</label>
              <select
                className="input w-full"
                value={role}
                onChange={(event) => setRole(event.target.value)}
              >
                {ROLES.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label className="mb-1 block text-xs font-medium text-fg-subtle">
                飞书 open_id（可选，用于匹配名下客户）
              </label>
              <input
                className="input w-full"
                placeholder="ou_xxx，留空则按姓名匹配"
                value={openId}
                onChange={(event) => setOpenId(event.target.value)}
              />
            </div>
            {error && <div className="text-xs text-rose-600 dark:text-rose-400">{error}</div>}
            <button type="submit" className="btn-ghost w-full" disabled={submitting}>
              {submitting ? "登录中…" : "进入平台"}
            </button>
          </form>

          <p className="mt-4 text-center text-[11px] leading-relaxed text-fg-faint">
            生产环境已关闭开发登录；请使用飞书 OAuth（需配置回调地址）。
          </p>
        </div>
      </div>
    </div>
  );
}
