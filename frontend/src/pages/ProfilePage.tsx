import { Menu, Tabs } from 'antd';
import { useI18n } from '../i18n';
import { useMedia } from '../theme/Preferences';
import { PageHeader } from '../ui';
import { PreferencesCard } from './profile/PreferencesCard';
import { SecurityKeyCard } from './settings/SecurityKeyCard';
import { LoginSessions, PersonalKeys } from './profile/Credentials';
import { MultiFactor, Password } from './profile/Security';
import { useTab } from './useTab';

export default function ProfilePage() {
  const { t } = useI18n();
  const mobile = useMedia('(max-width: 767px)');
  const [tab, change] = useTab(['preferences', 'password', 'mfa', 'keys', 'apikeys', 'sessions']);
  const items = [
    { key: 'preferences', label: t('workspace.profile.navPreferences'), content: <PreferencesCard /> },
    { key: 'password', label: t('workspace.profile.navPassword'), content: <Password /> },
    { key: 'mfa', label: t('workspace.profile.navMfa'), content: <MultiFactor /> },
    { key: 'keys', label: t('workspace.profile.navKeys'), content: <><SecurityKeyCard /><PersonalKeys passkeys /></> },
    { key: 'apikeys', label: t('workspace.profile.navApiKeys'), content: <PersonalKeys /> },
    { key: 'sessions', label: t('workspace.profile.navSessions'), content: <LoginSessions /> }
  ];
  const entries = items.map(({ key, label }) => ({ key, label }));
  return <section className="jg-page">
    <PageHeader title={t('nav.menu.profile')} subtitle={t('workspace.profile.subtitle')} />
    <div className="jg-settings-layout">
      {mobile ? <Tabs activeKey={tab} items={entries} onChange={change} />
        : <nav className="jg-settings-sider" aria-label={t('nav.menu.profile')}>
          <Menu mode="inline" selectedKeys={[tab]} items={entries} onClick={({ key }) => change(key)} />
        </nav>}
      <div key={tab} className="jg-stack-md jg-profile-content">{items.find(item => item.key === tab)?.content}</div>
    </div>
  </section>;
}
