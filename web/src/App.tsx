import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "./auth";
import Layout from "./components/Layout";
import ApprovalsPage from "./pages/Approvals";
import ChatPage from "./pages/Chat";
import ComparePage from "./pages/Compare";
import DashboardPage from "./pages/Dashboard";
import KnowledgePage from "./pages/Knowledge";
import OpsPage from "./pages/Ops";
import LoginPage from "./pages/Login";
import MyCustomersPage from "./pages/MyCustomers";

function Shell({ children }: { children: React.ReactNode }) {
  const { me, loading } = useAuth();
  const location = useLocation();
  if (loading) {
    return (
      <div className="flex h-full items-center justify-center text-sm text-slate-400">
        正在加载…
      </div>
    );
  }
  if (!me) {
    return <Navigate to="/login" state={{ from: location }} replace />;
  }
  return <Layout>{children}</Layout>;
}

export default function App() {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route
        path="/"
        element={
          <Shell>
            <DashboardPage />
          </Shell>
        }
      />
      <Route
        path="/customers"
        element={
          <Shell>
            <MyCustomersPage />
          </Shell>
        }
      />
      <Route
        path="/compare"
        element={
          <Shell>
            <ComparePage />
          </Shell>
        }
      />
      <Route
        path="/chat"
        element={
          <Shell>
            <ChatPage />
          </Shell>
        }
      />
      <Route
        path="/approvals"
        element={
          <Shell>
            <ApprovalsPage />
          </Shell>
        }
      />
      <Route
        path="/ops"
        element={
          <Shell>
            <OpsPage />
          </Shell>
        }
      />
      <Route
        path="/knowledge"
        element={
          <Shell>
            <KnowledgePage />
          </Shell>
        }
      />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}
