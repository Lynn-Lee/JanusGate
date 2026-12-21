import { CompassOutlined, LockOutlined } from '@ant-design/icons';
import { Button } from 'antd';
import { useLocation, useNavigate } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { OrganizationSwitcher } from '../components/OrganizationSwitcher';
import { useI18n } from '../i18n';
import { BrandLogo } from '../ui';

export function StatusPage({ code, consoleHome }: { code: '403' | '404' | 'empty'; consoleHome?: string }) {
  const { t } = useI18n();
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const { user, logout } = useAuth();
  const missing = code === '404';
  const empty = code === 'empty';
  const [before, after] = t('errors.page.notFoundDesc', { path: '{{path}}' }).split('{{path}}');
  return <section className="jg-status-page">
    {empty ? <BrandLogo variant="mark" size={36} /> : <>
      <span className="jg-status-icon" data-warning={!missing} aria-hidden>{missing ? <CompassOutlined /> : <LockOutlined />}</span>
      <strong className="jg-mono jg-status-code">{code}</strong>
    </>}
    <h1>{t(empty ? 'nav.space.empty' : missing ? 'errors.page.notFoundTitle' : 'errors.page.forbiddenTitle')}</h1>
    <p>{missing ? <>{before}<span className="jg-mono">{pathname}</span>{after}</>
      : t(empty ? 'nav.space.contact' : 'errors.page.forbiddenDesc')}</p>
    <div className="jg-row">
      {empty ? <Button onClick={() => void logout().finally(() => navigate('/login'))}>{t('nav.user.logout')}</Button>
        : <Button type="primary" onClick={() => navigate(missing && pathname.startsWith('/console/') && consoleHome || '/workspace/home')}>
          {t(missing ? 'errors.page.backHome' : 'errors.page.workspace')}</Button>}
      {missing && <Button onClick={() => navigate(-1)}>{t('errors.page.goBack')}</Button>}
      {code === '403' && (user?.organizations?.length ?? 0) > 1 && <OrganizationSwitcher />}
    </div>
  </section>;
}
