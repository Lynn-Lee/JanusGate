import { useState } from 'react';
import { Typography } from 'antd';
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
import { LicenseSummaryCard } from './settings/LicenseSummaryCard';
import { EndpointRoutingPanel } from './settings/EndpointRoutingPanel';
import { AccountTemplatePanels } from './settings/AccountTemplatePanels';
import { ZonePanels } from './settings/ZonePanels';
import { OverlayAclPanels } from './settings/OverlayAclPanels';

export function SettingsPage() {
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
    { id: 'settings-overview', label: '运行摘要', visible: true },
    { id: 'settings-sso', label: '单点登录', visible: showOidc },
    { id: 'settings-governance', label: '治理策略', visible: true },
    { id: 'settings-deployment', label: '部署摘要', visible: true },
    { id: 'settings-templates', label: '账号模板管理', visible: showAccountTemplates },
    { id: 'settings-tickets', label: '审批流管理', visible: showTicketFlows },
    { id: 'settings-notifications', label: '通知订阅', visible: true },
    { id: 'settings-admins', label: '管理员维护', visible: showAdminUsers },
    { id: 'settings-groups', label: '用户组管理', visible: showUserGroups },
    { id: 'settings-acls', label: '网域与 ACL', visible: showOverlayAcls }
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
    <section className="jg-page">
      <div className="jg-page-header">
        <div>
          <Typography.Title level={2}>系统设置</Typography.Title>
          <Typography.Text type="secondary">展示运行时和安全配置摘要；当前不提供密钥在线编辑。</Typography.Text>
        </div>
      </div>
      <nav aria-label="设置分区导航" className="jg-settings-nav">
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
          <LicenseSummaryCard />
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