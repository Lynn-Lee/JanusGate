import { App, Button, Drawer, Spin } from 'antd';
import { useEffect, useState } from 'react';
import { Navigate, Outlet, useLocation, useNavigate } from 'react-router-dom';
import { useAuth, type UserMe } from '../auth/AuthContext';
import { useI18n } from '../i18n';
import { tokenPermissions } from '../pages/settings/permissions';
import { useMedia } from '../theme/Preferences';
import { legacyRoutes, navigation } from './shell/navConfig';
import { Sidebar } from './shell/Sidebar';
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
  const { token, logout } = useAuth();
  const { message } = App.useApp();
  const { t } = useI18n();
  const navigate = useNavigate();
  const { pathname, search, hash, state } = useLocation();
  const mobile = useMedia('(max-width: 767px)');
  const tablet = useMedia('(max-width: 1279px)');
  const [drawer, setDrawer] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('jg.siderCollapsed') === 'true');
  const nav = navigation(user, user.permissions ?? tokenPermissions(token));
  const path = pathname.replace(/\/+$/, '') || '/';
  const detail = /^\/sessions\/[^/]+$/.test(path);
  const source = new URLSearchParams(search).get('space') ?? state?.fromSpace;
  const consoleDetail = (source === 'console' || !source) && nav.console.some(item => item[1] === 'monitor');
  const target = detail ? (consoleDetail ? '/console/sessions' : user.menu_permissions?.includes('sessions') ? '/workspace/sessions' : '/console/audits') : legacyRoutes[path] ?? path;
  const space = target === '/console' || target.startsWith('/console/') ? 'console' : 'workspace';
  const current = nav[space].find(item => item[2] === target);
  const denied = space === 'console' && !nav.consoleHome;
  const noBusinessMenu = !(user.menu_permissions ?? []).length && !user.permissions?.includes('users:manage');
  const workspaceHome = nav.workspaceHome;
  const remembered = localStorage.getItem('jg.lastSpace') === 'console' && nav.consoleHome;
  const home = space === 'console' ? nav.consoleHome ?? workspaceHome
    : target.startsWith('/workspace/') ? workspaceHome : remembered || workspaceHome;
  const showEmpty = noBusinessMenu && target === workspaceHome;
  const destination = detail && current ? path : current ? target : home;

  const activePath = current?.[2];
  useEffect(() => {
    setDrawer(false);
    if (denied) {
      void message.info({ key: 'console-denied', content: t('nav.space.denied') });
    } else if (activePath && nav.consoleHome) {
      localStorage.setItem('jg.lastSpace', space);
    }
  }, [denied, message, t, pathname, space, nav.consoleHome, activePath]);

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
      {mobile ? <Drawer destroyOnHidden open={drawer} placement="left" width={280} zIndex={900} closable={false}
        styles={{ body: { padding: 0 } }} onClose={() => setDrawer(false)} aria-label={t('nav.shell.primary')}>
        <Sidebar nav={nav} space={space} collapsed={false} onSelect={() => setDrawer(false)} />
      </Drawer> : <Sidebar nav={nav} space={space} collapsed={tablet ? !expanded : collapsed} onToggle={() => {
        if (tablet) setExpanded(!expanded);
        else {
          localStorage.setItem('jg.siderCollapsed', String(!collapsed));
          setCollapsed(!collapsed);
        }
      }} />}
      <div className="jg-frame">
        <Topbar space={space} user={user} current={current && `nav.menu.${current[1]}`}
          onOpen={mobile ? () => setDrawer(true) : undefined} />
        <main id="jg-main-content" className="jg-content" tabIndex={-1}>
          {showEmpty ? <div className="jg-empty">
            <h1>{t('nav.space.empty')}</h1>
            <p>{t('nav.space.contact')}</p>
            <Button onClick={() => void logout().finally(() => navigate('/login'))}>{t('nav.user.logout')}</Button>
          </div> : <Outlet key={user.active_organization_id ?? 'no-org'} />}
        </main>
      </div>
    </div>
  );
}
