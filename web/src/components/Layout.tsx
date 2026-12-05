import { NavLink, useNavigate } from "react-router-dom";
import { useAuth } from "../auth";
import { ROLE_LABEL } from "../lib/format";
import ThemeToggle from "./ThemeToggle";

const NAV: { to: string; label: string; icon: string; roles?: string[] }[] = [
  { to: "/chat", label: "AI 助手", icon: "chat" },
  { to: "/", label: "运营看板", icon: "grid" },
  { to: "/customers", label: "我的客户", icon: "users" },
  { to: "/compare", label: "客户对比", icon: "compare" },
  { to: "/approvals", label: "审批", icon: "check" },
  { to: "/knowledge", label: "知识库", icon: "book" },
  { to: "/ops", label: "运营指标", icon: "pulse", roles: ["admin", "manager"] },
];

function Icon({ name, className }: { name: string; className?: string }) {
  const paths: Record<string, React.ReactNode> = {
    grid: (
      <>
        <rect x="3" y="3" width="7" height="7" rx="1.5" />
        <rect x="14" y="3" width="7" height="7" rx="1.5" />
        <rect x="3" y="14" width="7" height="7" rx="1.5" />
        <rect x="14" y="14" width="7" height="7" rx="1.5" />
      </>
    ),
    users: (
      <>
        <circle cx="9" cy="8" r="3.2" />
        <path d="M3.5 20c0-3 2.5-5.2 5.5-5.2s5.5 2.2 5.5 5.2" />
        <circle cx="17" cy="9" r="2.4" />
        <path d="M16 14.8c2.4 0 4.5 1.8 4.5 4.4" />
      </>
    ),
    compare: (
      <>
        <path d="M4 19V9" />
        <path d="M10 19V5" />
        <path d="M16 19v-7" />
        <path d="M22 19H2" />
      </>
    ),
    book: (
      <>
        <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20" />
        <path d="M6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15A2.5 2.5 0 0 1 6.5 2z" />
      </>
    ),
    logout: (
      <>
        <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4" />
        <path d="M16 17l5-5-5-5" />
        <path d="M21 12H9" />
      </>
    ),
    chat: (
      <>
        <path d="M21 11.5a8.4 8.4 0 0 1-9 8.4 9.6 9.6 0 0 1-3.8-.9L3 21l1.9-4.4a8.2 8.2 0 0 1-1-3.9A8.4 8.4 0 0 1 12 4.3a8.4 8.4 0 0 1 9 7.2z" />
        <path d="M8.5 11.5h.01M12 11.5h.01M15.5 11.5h.01" />
      </>
    ),
    check: (
      <>
        <circle cx="12" cy="12" r="9" />
        <path d="M8.5 12.2l2.4 2.4 4.6-5" />
      </>
    ),
    pulse: (
      <>
        <path d="M3 12h4l2.5-6 4 12 2.5-6h5" />
      </>
    ),
  };
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      className={className}
    >
      {paths[name]}
    </svg>
  );
}

export default function Layout({ children }: { children: React.ReactNode }) {
  const { me, logout } = useAuth();
  const navigate = useNavigate();
  const nav = NAV.filter(
    (item) => !item.roles || item.roles.includes(me?.user.role ?? ""),
  );

  const handleLogout = async () => {
    await logout();
    navigate("/login", { replace: true });
  };

  return (
    <div className="min-h-full">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-60 flex-col border-r border-line bg-surface md:flex">
        <div className="flex items-center gap-2.5 px-5 py-5">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-600 text-sm font-semibold text-white">
            鑫
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold text-fg">鑫企点</div>
            <div className="text-[11px] text-fg-faint">AI 运营平台</div>
          </div>
        </div>
        <nav className="flex-1 space-y-1 px-3 py-2">
          {nav.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.to === "/"}
              className={({ isActive }) =>
                `flex items-center gap-2.5 rounded-lg px-3 py-2 text-sm transition-colors ${
                  isActive
                    ? "bg-accent-soft font-medium text-accent-fg"
                    : "text-fg-muted hover:bg-surface-muted hover:text-fg"
                }`
              }
            >
              <Icon name={item.icon} className="h-4.5 w-4.5" />
              {item.label}
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-line-subtle p-3">
          <div className="flex items-center gap-2.5 rounded-lg px-2 py-2">
            <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-surface-sunken text-xs font-medium text-fg-muted">
              {me?.user.name.slice(0, 1)}
            </div>
            <div className="min-w-0 flex-1 leading-tight">
              <div className="truncate text-sm font-medium text-fg">
                {me?.user.name}
              </div>
              <div className="text-[11px] text-fg-faint">
                {ROLE_LABEL[me?.user.role ?? ""] ?? me?.user.role}
                {me ? ` · ${me.scope.all ? "全量" : `${me.scope.customer_count} 家`}` : ""}
              </div>
            </div>
            <button
              onClick={handleLogout}
              title="退出登录"
              className="rounded-md p-1.5 text-fg-faint transition hover:bg-surface-sunken hover:text-fg-muted"
            >
              <Icon name="logout" className="h-4 w-4" />
            </button>
          </div>
        </div>
      </aside>

      <div className="md:pl-60">
        <header className="sticky top-0 z-20 flex h-14 items-center justify-between border-b border-line bg-surface/85 px-4 backdrop-blur md:justify-end md:px-6">
          <div className="flex items-center gap-3 md:hidden">
            <div className="flex h-7 w-7 items-center justify-center rounded-md bg-indigo-600 text-xs font-semibold text-white">
              鑫
            </div>
            <nav className="flex gap-1">
              {nav.map((item) => (
                <NavLink
                  key={item.to}
                  to={item.to}
                  end={item.to === "/"}
                  className={({ isActive }) =>
                    `rounded-md px-2 py-1 text-xs ${
                      isActive
                        ? "bg-accent-soft font-medium text-accent-fg"
                        : "text-fg-subtle"
                    }`
                  }
                >
                  {item.label}
                </NavLink>
              ))}
            </nav>
          </div>
          <div className="hidden items-center gap-3 text-xs text-fg-faint md:flex">
            <ThemeToggle />
            <span className="chip chip-neutral">
              {me?.scope.all ? `全量客户 · ${me.scope.customer_count}` : `名下客户 · ${me?.scope.customer_count ?? 0}`}
            </span>
            <span>{me?.user.name}</span>
          </div>
          <div className="flex items-center gap-2 md:hidden">
            <ThemeToggle />
            <button
              onClick={handleLogout}
              className="text-xs text-fg-faint hover:text-fg-muted"
            >
              退出
            </button>
          </div>
        </header>
        <main className="mx-auto w-full max-w-[1440px] px-4 py-5 md:px-6 md:py-6">
          {children}
        </main>
      </div>
    </div>
  );
}
