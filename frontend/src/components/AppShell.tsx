import { StatusPage } from '../pages/StatusPage';
import { Drawer, Spin } from 'antd';
import { useEffect, useState } from 'react';
import { Navigate, Outlet, useLocation } from 'react-router-dom';
import { useAuth, type UserMe } from '../auth/AuthContext';
import { useI18n } from '../i18n';
import { tokenPermissions } from '../pages/settings/permissions';
import { useMedia } from '../theme/Preferences';
import { legacyRoutes, navigation } from './shell/navConfig';
import { rememberRoute } from './shell/spaceMemory';
import { Sidebar } from './shell/Sidebar';
import { CommandPalette } from './shell/CommandPalette';
import { useCommandPalette } from './shell/useCommandPalette';
import { Topbar } from './shell/Topbar';

export function RestoringSession() {
  const { t } = useI18n();
  return <div className="jg-session-loading" aria-live="polite">
    <Spin size="large" /><span className="jg-visually-hidden">{t('nav.shell.restoring')}</span>
  </div>;
}

export function AppShell() {
  const { user } = useAuth();
  return user ? <Shell user={user} /> : <RestoringSession />;
}

function Shell({ user }: { user: UserMe }) {
  const { token } = useAuth();
  const { t } = useI18n();
  const { pathname, search, hash, state } = useLocation();
  const mobile = useMedia('(max-width: 767px)');
  const tablet = useMedia('(max-width: 1279px)');
  const [drawer, setDrawer] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('jg.siderCollapsed') === 'true');
  const palette = useCommandPalette();
  const nav = navigation(user, user.permissions ?? tokenPermissions(token));
  const path = pathname.replace(/\/+$/, '') || '/';
  const detail = /^\/sessions\/[^/]+$/.test(path);
  const source = new URLSearchParams(search).get('space') ?? state?.fromSpace;
  const consoleDetail = (source === 'console' || !source) && nav.console.some(item => item[1] === 'monitor');
  const target = detail ? (consoleDetail ? '/console/sessions' : user.menu_permissions?.includes('sessions') ? '/workspace/sessions' : '/console/audits') : legacyRoutes[path] ?? path;
  const space = target === '/console' || target.startsWith('/console/') ? 'console' : 'workspace';
  const current = nav[space].find(item => item[2] === target);
  const denied = !current && (detail || nav.paths.has(target));
  const noBusinessMenu = !(user.menu_permissions ?? []).length && !user.permissions?.includes('users:manage');
  const workspaceHome = nav.workspaceHome;
  const remembered = localStorage.getItem('jg.lastSpace') === 'console' && nav.consoleHome;
  const home = space === 'console' ? nav.consoleHome ?? workspaceHome
    : target.startsWith('/workspace/') ? workspaceHome : remembered || workspaceHome;
  const showEmpty = noBusinessMenu && target === workspaceHome;
  const destination = path === '/' || path === '/dashboard' || path === '/console' || path === '/workspace'
    ? home : legacyRoutes[path] ? (current ? target : home) : pathname;

  const activePath = current?.[2];
  useEffect(() => {
    setDrawer(false);
    if (activePath && nav.consoleHome) {
      if (pathname === activePath) rememberRoute(space, pathname + search);
      localStorage.setItem('jg.lastSpace', space);
    }
  }, [pathname, search, space, nav.consoleHome, activePath]);

  if (pathname !== destination) {
    return <Navigate to={{ pathname: destination, search, hash }} state={state} replace />;
  }

  return (
    <div className="jg-shell">
      <a className="jg-skip-link" href="#jg-main-content" onClick={event => {
        event.preventDefault();
        const main = document.getElementById('jg-main-content');
        main?.focus();
        main?.scrollIntoView?.();
      }}>{t('nav.shell.skip')}</a>
      <Drawer destroyOnHidden open={mobile && drawer} placement="left" width={280} zIndex={900} closable={false}
        rootClassName="jg-navigation-drawer" onClose={() => setDrawer(false)} aria-label={t('nav.shell.primary')}>
        <Sidebar nav={nav} space={nav.consoleHome ? space : 'workspace'} collapsed={false} onSelect={() => setDrawer(false)} />
      </Drawer>
      {!mobile && <Sidebar nav={nav} space={nav.consoleHome ? space : 'workspace'} collapsed={tablet ? !expanded : collapsed} onToggle={() => {
        if (tablet) setExpanded(!expanded);
        else {
          localStorage.setItem('jg.siderCollapsed', String(!collapsed));
          setCollapsed(!collapsed);
        }
      }} />}
      <div className="jg-frame">
        <CommandPalette key={[user.tenant_id, user.id, user.active_organization_id].join(':')}
          nav={nav} open={palette.open} onClose={palette.close} />
        <Topbar onCommand={palette.show} space={nav.consoleHome ? space : 'workspace'} user={user} current={current && `nav.menu.${current[1]}`}
          onOpen={mobile ? () => setDrawer(true) : undefined} />
        <main id="jg-main-content" className="jg-content" tabIndex={-1}>
          {showEmpty ? <StatusPage code="empty" /> : denied ? <StatusPage code="403" /> : <Outlet key={user.active_organization_id ?? 'no-org'} />}
        </main>
      </div>
    </div>
  );
}
