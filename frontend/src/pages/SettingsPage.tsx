import { Link } from 'react-router-dom';
import { useState } from 'react';
import { PageHeader } from '../ui';
import { useI18n } from '../i18n';
import { useAuth } from '../auth/AuthContext';
import { OidcSettingsCard } from './settings/OidcSettingsCard';
import { SecurityKeyCard } from './settings/SecurityKeyCard';
import { OAuth2SettingsCard } from './settings/OAuth2SettingsCard';
import { RadiusSettingsCard } from './settings/RadiusSettingsCard';
import {
  GovernanceLabelPanels,
  GovernanceLeakPasswordCard,
  GovernancePreferenceCard,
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
import { AdminUserPanels } from './settings/AdminUserPanels';
import { UserGroupPanels } from './settings/UserGroupPanels';
import {
  canManageGovernance,
  canReadAccountTemplates,
  canReadAcls,
  canReadLabels,
  canReadNotifications,
  canReadTicketFlows,
  canReadUserGroups,
  canReadWebhooks,
  canWriteAccountTemplates,
  canWriteAcls,
  canWriteLabels,
  canWriteNotifications,
  canWriteTicketFlows,
  canWriteUserGroups,
  canWriteWebhooks,
  effectivePermissions
} from './settings/permissions';
import { DeploymentSummaryCard, RuntimeStatusCard, SecuritySummaryCard } from './settings/RuntimeSummaryCards';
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
  const showAdminUsers = Boolean(user?.is_superuser) || permissions.includes('admin');
  const showUserGroups = canReadUserGroups(Boolean(user?.is_superuser), permissions);
  const writeUserGroups = canWriteUserGroups(Boolean(user?.is_superuser), permissions);
  const showAccountTemplates = canReadAccountTemplates(Boolean(user?.is_superuser), permissions);
  const writeAccountTemplates = canWriteAccountTemplates(Boolean(user?.is_superuser), permissions);
  const showTicketFlows = canReadTicketFlows(Boolean(user?.is_superuser), permissions);
  const writeTicketFlows = canWriteTicketFlows(Boolean(user?.is_superuser), permissions);
  const showChannels = canReadWebhooks(Boolean(user?.is_superuser), permissions);
  const writeChannels = canWriteWebhooks(Boolean(user?.is_superuser), permissions);
  const showSubscriptions = canReadNotifications(Boolean(user?.is_superuser), permissions);
  const writeSubscriptions = canWriteNotifications(Boolean(user?.is_superuser), permissions);
  const showOidc = Boolean(user?.is_superuser) || permissions.includes('admin');
  const showLabels = canReadLabels(Boolean(user?.is_superuser), permissions);
  const writeLabels = canWriteLabels(Boolean(user?.is_superuser), permissions);
  const showGovernanceAdmin = canManageGovernance(Boolean(user?.is_superuser), permissions);

  // E-3b：分区导航只聚合既有卡片，不改变卡片渲染顺序与权限过滤；
  // 分区容器 display:contents（styles.css），卡片仍是网格直接布局项。
  const sections = [
    { id: 'settings-overview', label: t('console.settings.overview'), visible: true },
    { id: 'settings-sso', label: t('console.settings.sso'), visible: showOidc },
    { id: 'settings-governance', label: t('console.settings.governance'), visible: true },
    { id: 'settings-deployment', label: t('console.settings.deployment'), visible: true },
    { id: 'settings-templates', label: t('console.settings.templates'), visible: showAccountTemplates },
    { id: 'settings-tickets', label: t('console.settings.flows'), visible: showTicketFlows },
    { id: 'settings-notifications', label: t('console.settings.notifications'), visible: true },
    { id: 'settings-admins', label: t('console.settings.admins'), visible: showAdminUsers },
    { id: 'settings-groups', label: t('console.settings.groups'), visible: showUserGroups },
    { id: 'settings-acls', label: t('console.settings.acl'), visible: showOverlayAcls }
  ].filter((section) => section.visible);
  const [pickedSection, setPickedSection] = useState('');
  const activeSection = sections.some((section) => section.id === pickedSection)
    ? pickedSection
    : sections[0]?.id ?? '';

  const jumpToSection = (id: string) => {
    setPickedSection(id);
    // display:contents 容器无盒模型，滚动定位到分区内第一张卡片。
    const target = document.getElementById(id)?.firstElementChild;
    if (target && typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  };

  return (
    <section className="jg-page jg-form-page">
      <PageHeader title={t('nav.menu.settings')} subtitle={t('console.settings.subtitle')} />
      <nav aria-label={t('console.settings.sections')} className="jg-settings-nav">
        {sections.map((section) => (
          <button
            key={section.id}
            type="button"
            className="jg-settings-nav-item"
            aria-controls={section.id}
            aria-current={section.id === activeSection ? 'true' : undefined}
            onClick={() => jumpToSection(section.id)}
            onKeyDown={(event) => {
              if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') {
                return;
              }
              event.preventDefault();
              const buttons = Array.from(
                event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('button') ?? []
              );
              const index = buttons.indexOf(event.currentTarget);
              const offset = event.key === 'ArrowRight' ? 1 : -1;
              buttons[(index + offset + buttons.length) % buttons.length]?.focus();
            }}
          >
            {section.label}
          </button>
        ))}
      </nav>
      <div className="jg-card-grid">
        <div id="settings-overview" className="jg-settings-section">
          <RuntimeStatusCard />
          <SecurityKeyCard />
          <SecuritySummaryCard />
        </div>
        {showOidc ? (
          <div id="settings-sso" className="jg-settings-section">
            <OidcSettingsCard />
            <OAuth2SettingsCard />
            <RadiusSettingsCard />
          </div>
        ) : null}
        <div id="settings-governance" className="jg-settings-section">
          <GovernancePreferenceCard />
          {showLabels ? <GovernanceLabelPanels canWrite={writeLabels} /> : null}
          {showGovernanceAdmin ? <GovernanceSettingCard /> : null}
          {showGovernanceAdmin ? <GovernanceLeakPasswordCard /> : null}
          {showGovernanceAdmin ? <EndpointRoutingPanel /> : null}
        </div>
        <div id="settings-deployment" className="jg-settings-section">
          <DeploymentSummaryCard />
        </div>
        {showAccountTemplates ? (
          <div id="settings-templates" className="jg-settings-section">
            <AccountTemplatePanels canWrite={writeAccountTemplates} />
          </div>
        ) : null}
        {showTicketFlows ? (
          <div id="settings-tickets" className="jg-settings-section">
            <TicketFlowPanels canWrite={writeTicketFlows} />
          </div>
        ) : null}
        <div id="settings-notifications" className="jg-settings-section">
          {showChannels ? <NotificationChannelPanel canWrite={writeChannels} /> : null}
          {showSubscriptions ? <SystemMessageSubscriptionPanel canWrite={writeSubscriptions} /> : null}
          {showSubscriptions ? <NotificationTemplatePanel canWrite={writeSubscriptions} /> : null}
          {showSubscriptions ? <NotificationDeliveryReportPanel /> : null}
          <InAppMessagePanel />
        </div>
        {showAdminUsers ? (
          <div id="settings-admins" className="jg-settings-section">
            <Link to="/console/users">{t('console.users.open')}</Link>
            <AdminUserPanels />
          </div>
        ) : null}
        {showUserGroups ? (
          <div id="settings-groups" className="jg-settings-section">
            <UserGroupPanels canWrite={writeUserGroups} />
          </div>
        ) : null}
        {showOverlayAcls ? (
          <div id="settings-acls" className="jg-settings-section">
            <ZonePanels canWrite={writeOverlayAcls} />
            <OverlayAclPanels canWrite={writeOverlayAcls} />
          </div>
        ) : null}
      </div>
    </section>
  );
}
