import { Link, useSearchParams } from 'react-router-dom';
import { Menu, Select, Tabs } from 'antd';
import { useMedia } from '../theme/Preferences';
import { IdentitySettingsCard } from './settings/IdentitySettingsCard';
import { SqlReportPanel } from './settings/SqlReportPanel';
import { PageHeader } from '../ui';
import { useI18n } from '../i18n';
import { useAuth } from '../auth/AuthContext';
import { OidcSettingsCard } from './settings/OidcSettingsCard';
import { OAuth2SettingsCard } from './settings/OAuth2SettingsCard';
import { RadiusSettingsCard } from './settings/RadiusSettingsCard';
import {
  GovernanceLabelPanels,
  GovernanceLeakPasswordCard,
  GovernanceSettingCard
} from './settings/GovernancePanels';
import {
  InAppMessagePanel,
  NotificationChannelPanel,
  SystemMessageSubscriptionPanel
} from './settings/NotificationChannelPanels';
import { NotificationTemplatePanel } from './settings/NotificationTemplatePanel';
import { NotificationDeliveryReportPanel } from './settings/NotificationDeliveryReportPanel';
import { TicketFlowPanels } from './settings/TicketFlowPanels';
import {
  canManageGovernance,
  canReadAccountTemplates,
  canReadAcls,
  canReadLabels,
  canReadNotifications,
  canReadTicketFlows,
  canReadWebhooks,
  canWriteAccountTemplates,
  canWriteAcls,
  canWriteLabels,
  canWriteNotifications,
  canWriteTicketFlows,
  canWriteWebhooks,
  effectivePermissions
} from './settings/permissions';
import { RuntimeStatusCard } from './settings/RuntimeSummaryCards';
import { EndpointRoutingPanel } from './settings/EndpointRoutingPanel';
import { AccountTemplatePanels } from './settings/AccountTemplatePanels';
import { ZonePanels } from './settings/ZonePanels';
import { OverlayAclPanels } from './settings/OverlayAclPanels';

export function SettingsPage() {
  const { t } = useI18n();
  const { user, token } = useAuth();
  const permissions = effectivePermissions(user?.permissions, token);
  const showOverlayAcls = canReadAcls(Boolean(user?.is_superuser), permissions);
  const writeOverlayAcls = canWriteAcls(Boolean(user?.is_superuser), permissions);
  const showAccountTemplates = canReadAccountTemplates(Boolean(user?.is_superuser), permissions);
  const writeAccountTemplates = canWriteAccountTemplates(Boolean(user?.is_superuser), permissions);
  const showTicketFlows = canReadTicketFlows(Boolean(user?.is_superuser), permissions);
  const writeTicketFlows = canWriteTicketFlows(Boolean(user?.is_superuser), permissions);
  const showChannels = canReadWebhooks(Boolean(user?.is_superuser), permissions);
  const writeChannels = canWriteWebhooks(Boolean(user?.is_superuser), permissions);
  const showSubscriptions = canReadNotifications(Boolean(user?.is_superuser), permissions);
  const writeSubscriptions = canWriteNotifications(Boolean(user?.is_superuser), permissions);
  const admin = Boolean(user?.is_superuser) || permissions.includes('admin');
  const showSso = admin || permissions.includes('auth-providers:manage');
  const showLabels = canReadLabels(Boolean(user?.is_superuser), permissions);
  const writeLabels = canWriteLabels(Boolean(user?.is_superuser), permissions);
  const showGovernanceAdmin = canManageGovernance(Boolean(user?.is_superuser), permissions);

  const mobile = useMedia('(max-width: 767px)');
  const [params, setParams] = useSearchParams();
  const routing = admin || permissions.includes('endpoints:read');
  const notifications = [
    { key: 'channels', label: t('console.channels.title'), children: showChannels ? <NotificationChannelPanel canWrite={writeChannels} /> : null },
    { key: 'subscriptions', label: t('console.channels.subscriptions'), children: showSubscriptions ? <SystemMessageSubscriptionPanel canWrite={writeSubscriptions} /> : null },
    { key: 'templates', label: t('console.templates.title'), children: showSubscriptions ? <NotificationTemplatePanel canWrite={writeSubscriptions} /> : null },
    { key: 'delivery', label: t('console.delivery.title'), children: showSubscriptions ? <NotificationDeliveryReportPanel /> : null },
    { key: 'inbox', label: t('console.channels.inbox'), children: <InAppMessagePanel /> }
  ].filter(item => item.children);
  const groups = [
    { label: t('console.settings.groupSecurity'), items: [
      { key: 'general', label: t('console.settings.navGeneral'), visible: true, content: <>
        {showGovernanceAdmin && <><GovernanceSettingCard /><GovernanceLeakPasswordCard /></>}
        <RuntimeStatusCard />
      </> },
      { key: 'sso', label: t('console.settings.navSso'), visible: showSso, content: <Tabs destroyOnHidden items={[
        { key: 'oidc', label: 'OIDC', children: <OidcSettingsCard /> },
        { key: 'oauth2', label: 'OAuth2', children: <OAuth2SettingsCard /> },
        { key: 'saml', label: 'SAML 2.0', children: <IdentitySettingsCard provider="saml" /> },
        { key: 'cas', label: 'CAS', children: <IdentitySettingsCard provider="cas" /> },
        { key: 'radius', label: 'RADIUS', children: <RadiusSettingsCard /> }
      ]} /> }
    ] },
    { label: t('console.settings.groupAccess'), items: [
      { key: 'zones', label: t('console.settings.navZones'), visible: showOverlayAcls || routing, content: <>
        {showOverlayAcls && <ZonePanels canWrite={writeOverlayAcls} />}
        {routing && <EndpointRoutingPanel canWrite={admin || permissions.includes('endpoints:write')} />}
      </> },
      { key: 'acl', label: t('console.settings.navAcl'), visible: showOverlayAcls, content: <OverlayAclPanels canWrite={writeOverlayAcls} /> }
    ] },
    { label: t('console.settings.groupWorkflow'), items: [
      { key: 'flows', label: t('console.settings.navFlows'), visible: showTicketFlows, content: <TicketFlowPanels canWrite={writeTicketFlows} /> },
      { key: 'templates', label: t('console.settings.navTemplates'), visible: showAccountTemplates, content: <AccountTemplatePanels canWrite={writeAccountTemplates} /> },
      { key: 'labels', label: t('console.settings.navLabels'), visible: showLabels, content: <GovernanceLabelPanels canWrite={writeLabels} /> }
    ] },
    { label: t('console.settings.groupComms'), items: [
      { key: 'notifications', label: t('console.settings.navNotifications'), visible: showChannels || showSubscriptions,
        content: <Tabs destroyOnHidden items={notifications} /> },
      { key: 'sql-reports', label: t('console.settings.navSqlReports'), visible: showGovernanceAdmin && (admin || permissions.includes('audit:read') || permissions.includes('audit:write')), content: <>
        <Link to="/console/audits/reports">{t('nav.menu.auditReports')}</Link>
        <SqlReportPanel canWrite={admin || permissions.includes('audit:write')} />
      </> }
    ] }
  ].map(group => ({ ...group, items: group.items.filter(section => section.visible) })).filter(group => group.items.length);
  const sections = groups.flatMap(group => group.items);
  const current = sections.find(section => section.key === params.get('section')) ?? sections[0];
  const change = (section: string) => setParams({ section });
  return <section className="jg-page">
    <PageHeader title={t('nav.menu.settings')} subtitle={t('console.settings.subtitle')}
      actions={(admin || permissions.includes('users:manage') || permissions.includes('rbac:read')) && <Link to="/console/users">{t('console.users.open')}</Link>} />
    <div className="jg-settings-layout">
      <nav aria-label={t('console.settings.sections')} className={mobile ? undefined : 'jg-settings-sider'}>
        {mobile ? <Select className="jg-wide" aria-label={t('console.settings.sections')} value={current.key} onChange={change}
          options={groups.map(({ label, items }) => ({ label, options: items.map(item => ({ label: item.label, value: item.key })) }))} />
          : <Menu mode="inline" selectedKeys={[current.key]} onClick={({ key }) => change(key)}
            items={groups.map(({ label, items }) => ({ label, type: 'group', children: items.map(({ key, label }) => ({
              key, label, 'aria-controls': 'settings-panel', 'aria-current': key === current.key ? 'page' : undefined
            })) }))} />}
      </nav>
      <div id="settings-panel" key={current.key} className="jg-settings-content jg-stack-md">{current.content}</div>
    </div>
  </section>;
}
