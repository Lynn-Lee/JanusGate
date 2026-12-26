import { StatusPage } from './pages/StatusPage';
import { lazy, Suspense, useEffect, useMemo, useRef, type ReactNode } from 'react';
import { ConfigProvider, App as AntApp, Spin } from 'antd';
import enUS from 'antd/locale/en_US';
import { PreferencesProvider, usePreferences } from './theme/Preferences';
import { buildAntdTheme } from './theme/antdTheme';
import { I18nProvider, useI18n } from './i18n';
import './theme/fonts.css';
import './theme/variables.css';
import zhCN from 'antd/locale/zh_CN';
import { Outlet, Navigate, useLocation, Route, BrowserRouter, Routes } from 'react-router-dom';
import { AuthProvider, useAuth } from './auth/AuthContext';
import { AppShell, RestoringSession } from './components/AppShell';
import { LiveRegion } from './components/LiveRegion';
// 登录页保留在入口 chunk：未认证首屏即登录页，避免再等一次动态加载；
// 其余页面按路由 React.lazy 拆独立 chunk（E-3a）。
import { LoginPage } from './pages/LoginPage';
import { stashShareToken } from './pages/connect/invitation';
import {BrandLogo} from './ui/BrandLogo';
import './styles.css';
import './ui/ui.css';
import './components/shell/shell.css';
import './pages/login.css';
import './styles/layout.css';
import './styles/assets.css';
import './styles/overview.css';
import './styles/operations.css';
import './styles/audits.css';
import './styles/settings.css';

const AssetsPage = lazy(() => import('./pages/AssetsPage').then((m) => ({ default: m.AssetsPage })));
const AccountsPage = lazy(() => import('./pages/AccountsPage').then((m) => ({ default: m.AccountsPage })));
const SessionsPage = lazy(() => import('./pages/SessionsPage').then((m) => ({ default: m.SessionsPage })));
const WorkflowPage = lazy(() => import('./pages/WorkflowPage').then((m) => ({ default: m.WorkflowPage })));
const TenancyPage = lazy(() => import('./pages/TenancyPage').then((m) => ({ default: m.TenancyPage })));
const SshCaPage = lazy(() => import('./pages/SshCaPage').then((m) => ({ default: m.SshCaPage })));
const AuditsPage = lazy(() => import('./pages/AuditsPage').then((m) => ({ default: m.AuditsPage })));
const JobsPage = lazy(() => import('./pages/JobsPage').then((m) => ({ default: m.JobsPage })));
const SettingsPage = lazy(() => import('./pages/SettingsPage').then((m) => ({ default: m.SettingsPage })));

const ConnectDispatcherPage = lazy(() => import('./pages/connect/ConnectDispatcherPage'));
const ReplayPage = lazy(() => import('./pages/replay/ReplayPage'));
const SessionDetailPage = lazy(() => import('./pages/sessions/SessionDetailPage'));
const AuditReportsPage = lazy(() => import('./pages/audits/AuditReportsPage'));

const ProfilePage = lazy(() => import('./pages/ProfilePage'));
const WorkspaceHomePage = lazy(() => import('./pages/workspace/WorkspaceHomePage'));
const ConsoleOverviewPage = lazy(() => import('./pages/console/ConsoleOverviewPage'));
const PlatformsPage = lazy(() => import('./pages/console/PlatformsPage'));
const UsersPage = lazy(() => import('./pages/console/UsersPage'));

function RouteLoading() {
  const { t } = useI18n();
  return (
    <div role="status" className="jg-route-loading">
      <Spin />
      <span>{t('nav.shell.loading')}</span>
    </div>
  );
}

// 每个路由独立 Suspense 边界：懒加载期间保留 AppShell 导航，不整页闪烁。
function LazyRoute({ children }: { children: ReactNode }) {
  return <Suspense fallback={<RouteLoading />}>{children}</Suspense>;
}

function ProtectedFullscreen() {
  const {user, restoring, isAuthenticated} = useAuth();
  const {pathname, search, hash} = useLocation();
  const {t}=useI18n();
  if (restoring || (isAuthenticated && !user)) return <div className="jg-restoring jg-restoring-full" role="status"><BrandLogo variant="mark" size={32}/><Spin/>{t('nav.shell.restoring')}</div>;
  if (!isAuthenticated) {
    // 存储不可用时保留 fragment，邀请链接仍可用。
    const next = pathname + search + (stashShareToken(search, hash) ? '' : hash);
    return <Navigate to={'/login?next=' + encodeURIComponent(next)} replace/>;
  }
  if (!user?.menu_permissions?.includes('sessions') && !(pathname.startsWith('/replay/') && user?.menu_permissions?.includes('audits'))) return <StatusPage code="403" />;
  return <Outlet key={pathname+search}/>;
}

function ProtectedShell() {
  const { isAuthenticated, restoring } = useAuth();
  // cookie 会话恢复期间不跳登录页，避免刷新后闪烁/误登出。
  const { pathname, search, hash, state } = useLocation();
  const hadSession = useRef(false);
  useEffect(() => {
    if (isAuthenticated) hadSession.current = true;
  }, [isAuthenticated]);
  if (restoring) return <RestoringSession />;
  if (!isAuthenticated) {
    const next = hadSession.current ? '/' : pathname + search + hash;
    return <Navigate to={next === '/' ? '/login' : '/login?next=' + encodeURIComponent(next)} state={state} replace />;
  }
  return <AppShell />;
}

export default function App() {
  return <I18nProvider><PreferencesProvider><Application /></PreferencesProvider></I18nProvider>;
}

function Application() {
  const { locale } = useI18n();
  const { mode, density } = usePreferences();
  const theme = useMemo(() => buildAntdTheme(mode, density), [mode, density]);
  return (
    <ConfigProvider theme={theme} locale={locale === 'zh-CN' ? zhCN : enUS} button={{ autoInsertSpace: false }}>
      <AntApp>
        <AuthProvider>
          <BrowserRouter>
            <LiveRegion />
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route element={<ProtectedFullscreen />}>
                <Route path="/connect/:sessionId" element={<LazyRoute><ConnectDispatcherPage /></LazyRoute>} />
                <Route path="/replay/:id" element={<LazyRoute><ReplayPage /></LazyRoute>} />
              </Route>
              <Route element={<ProtectedShell />}>
                <Route path="/sessions/:id" element={<LazyRoute><SessionDetailPage /></LazyRoute>} />
                <Route path="/console/audits/reports" element={<LazyRoute><AuditReportsPage /></LazyRoute>} />
                <Route path="/workspace/home" element={<LazyRoute><WorkspaceHomePage /></LazyRoute>} />
                <Route path="/console/overview" element={<LazyRoute><ConsoleOverviewPage /></LazyRoute>} />
                <Route path="/console/platforms" element={<LazyRoute><PlatformsPage /></LazyRoute>} />
                <Route path="/console/users" element={<LazyRoute><UsersPage /></LazyRoute>} />
                <Route path="/workspace/assets" element={<LazyRoute><AssetsPage /></LazyRoute>} />
                <Route path="/workspace/requests" element={<LazyRoute><WorkflowPage /></LazyRoute>} />
                <Route path="/workspace/sessions" element={<LazyRoute><SessionsPage /></LazyRoute>} />
                <Route path="/workspace/profile" element={<LazyRoute><ProfilePage /></LazyRoute>} />
                <Route path="/console/grants" element={<LazyRoute><AssetsPage manage /></LazyRoute>} />
                <Route path="/console/assets" element={<LazyRoute><AssetsPage manage /></LazyRoute>} />
                <Route path="/console/approvals" element={<LazyRoute><WorkflowPage /></LazyRoute>} />
                <Route path="/console/sessions" element={<LazyRoute><SessionsPage /></LazyRoute>} />
                <Route path="/console/accounts" element={<LazyRoute><AccountsPage /></LazyRoute>} />
                <Route path="/console/tenancy" element={<LazyRoute><TenancyPage /></LazyRoute>} />
                <Route path="/console/ssh-ca" element={<LazyRoute><SshCaPage /></LazyRoute>} />
                <Route path="/console/audits" element={<LazyRoute><AuditsPage /></LazyRoute>} />
                <Route path="/console/jobs" element={<LazyRoute><JobsPage /></LazyRoute>} />
                <Route path="/console/settings" element={<LazyRoute><SettingsPage /></LazyRoute>} />
                <Route path="*" element={<StatusPage code="404" consoleHome="/console/overview" />} />
              </Route>
            </Routes>
          </BrowserRouter>
        </AuthProvider>
      </AntApp>
    </ConfigProvider>
  );
}
