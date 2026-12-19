import { lazy, Suspense, type ReactNode } from 'react';
import { ConfigProvider, App as AntApp, Spin } from 'antd';
import zhCN from 'antd/locale/zh_CN';
import { Navigate, Route, BrowserRouter, Routes } from 'react-router-dom';
import { AuthProvider, useAuth } from './auth/AuthContext';
import { AppShell } from './components/AppShell';
import { LiveRegion } from './components/LiveRegion';
// 登录页保留在入口 chunk：未认证首屏即登录页，避免再等一次动态加载；
// 其余页面按路由 React.lazy 拆独立 chunk（E-3a）。
import { LoginPage } from './pages/LoginPage';
import './styles.css';

const AssetsPage = lazy(() => import('./pages/AssetsPage').then((m) => ({ default: m.AssetsPage })));
const AccountsPage = lazy(() => import('./pages/AccountsPage').then((m) => ({ default: m.AccountsPage })));
const SessionsPage = lazy(() => import('./pages/SessionsPage').then((m) => ({ default: m.SessionsPage })));
const WorkflowPage = lazy(() => import('./pages/WorkflowPage').then((m) => ({ default: m.WorkflowPage })));
const TenancyPage = lazy(() => import('./pages/TenancyPage').then((m) => ({ default: m.TenancyPage })));
const SshCaPage = lazy(() => import('./pages/SshCaPage').then((m) => ({ default: m.SshCaPage })));
const AuditsPage = lazy(() => import('./pages/AuditsPage').then((m) => ({ default: m.AuditsPage })));
const JobsPage = lazy(() => import('./pages/JobsPage').then((m) => ({ default: m.JobsPage })));
const SettingsPage = lazy(() => import('./pages/SettingsPage').then((m) => ({ default: m.SettingsPage })));

function RouteLoading() {
  return (
    <div role="status" style={{ display: 'flex', justifyContent: 'center', alignItems: 'center', gap: 12, padding: 96 }}>
      <Spin />
      <span>页面加载中…</span>
    </div>
  );
}

// 每个路由独立 Suspense 边界：懒加载期间保留 AppShell 导航，不整页闪烁。
function LazyRoute({ children }: { children: ReactNode }) {
  return <Suspense fallback={<RouteLoading />}>{children}</Suspense>;
}

function ProtectedShell() {
  const { isAuthenticated, restoring } = useAuth();
  // cookie 会话恢复期间不跳登录页，避免刷新后闪烁/误登出。
  if (restoring) {
    return (
      <div className="jg-restoring" aria-live="polite" style={{ display: 'flex', justifyContent: 'center', padding: 96 }}>
        <Spin size="large" />
        <span className="jg-visually-hidden">正在恢复登录状态…</span>
      </div>
    );
  }
  if (!isAuthenticated) {
    return <Navigate to="/login" replace />;
  }
  return <AppShell />;
}

export default function App() {
  return (
    <ConfigProvider locale={zhCN} theme={{ token: { colorPrimary: '#2563eb', borderRadius: 10 } }}>
      <AntApp>
        <AuthProvider>
          <BrowserRouter>
            <LiveRegion />
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route element={<ProtectedShell />}>
                <Route path="/assets" element={<LazyRoute><AssetsPage /></LazyRoute>} />
                <Route path="/accounts" element={<LazyRoute><AccountsPage /></LazyRoute>} />
                <Route path="/sessions" element={<LazyRoute><SessionsPage /></LazyRoute>} />
                <Route path="/workflow" element={<LazyRoute><WorkflowPage /></LazyRoute>} />
                <Route path="/tenancy" element={<LazyRoute><TenancyPage /></LazyRoute>} />
                <Route path="/ssh-ca" element={<LazyRoute><SshCaPage /></LazyRoute>} />
                <Route path="/audits" element={<LazyRoute><AuditsPage /></LazyRoute>} />
                <Route path="/jobs" element={<LazyRoute><JobsPage /></LazyRoute>} />
                <Route path="/settings" element={<LazyRoute><SettingsPage /></LazyRoute>} />
              </Route>
              <Route path="*" element={<Navigate to="/assets" replace />} />
            </Routes>
          </BrowserRouter>
        </AuthProvider>
      </AntApp>
    </ConfigProvider>
  );
}