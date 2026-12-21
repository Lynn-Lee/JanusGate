import { Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { TimeText, StatusBadge } from '../../ui';
import type { Translate, TranslationKey } from '../../i18n';
import type { AuditEvent } from '../types';
export const auditMetadataRedactedKeys = [
  'password',
  'passwd',
  'secret',
  'token',
  'access_token',
  'refresh_token',
  'api_key',
  'private_key',
  'authorization',
  'cookie',
  'credential',
  'credentials',
  'ssh_key',
  'connection_string',
  'dsn'
];

export const typedLogTabs = ['operate', 'activity', 'file', 'password', 'job'] as const;

export const AUDIT_PAGE_SIZE = 50;

export function safeMetadata(metadata: Record<string, unknown>) {
  return JSON.stringify(
    metadata,
    (key, value) => (auditMetadataRedactedKeys.some((item) => key.toLowerCase().includes(item)) ? '******' : value),
    2
  );
}

const operateActionLabels = new Map<string, TranslationKey>([
  ['asset.create', 'console.audit.create'],
  ['account.create', 'console.audit.create'],
  ['asset.update', 'console.audit.update'],
  ['account.update', 'console.audit.update'],
  ['asset.delete', 'common.actions.delete'],
  ['account.rotation.schedule', 'console.audit.rotateRequest']
]);

const resourceKindLabels = new Map<string, TranslationKey>([
  ['asset', 'common.table.asset'],
  ['account', 'common.table.account']
]);

const passwordModeLabels = new Map<string, TranslationKey>([
  ['password.change', 'console.audit.change'],
  ['credential.rotate', 'console.audit.rotate']
]);

function unmapped(record: AuditEvent): string {
  return record.event_type || '—';
}

function displayActor(record: AuditEvent, t: Translate): string {
  if (record.actor_id === 'system' || record.actor_username === 'system') {
    return t('console.audit.system');
  }
  return record.actor_username || record.actor_id;
}

function operateAction(record: AuditEvent, t: Translate): string {
  const key = operateActionLabels.get(record.action);
  return key ? t(key) : unmapped(record);
}

function operateResource(record: AuditEvent, t: Translate): string {
  const kind = resourceKindLabels.get(record.resource_type);
  const name = record.metadata?.resource_name;
  if (kind && typeof name === 'string' && name) return `${t(kind)} · ${name}`;
  return unmapped(record);
}

function operateSummary(record: AuditEvent, t: Translate): string {
  if (record.action !== 'asset.update' && record.action !== 'account.update') return '—';
  const fields = record.metadata?.changed_fields;
  if (!Array.isArray(fields)) return '—';
  const names = fields.filter((item): item is string => typeof item === 'string' && item.length > 0);
  if (!names.length) return '—';
  return t('console.audit.changed', { fields: names.join(t('common.table.separator')) });
}

function passwordAccount(record: AuditEvent, t: Translate): string {
  if (record.action === 'password.change') return t('console.audit.loginPassword');
  const username = record.metadata?.account_username;
  const assetName = record.metadata?.asset_name;
  if (typeof username === 'string' && username && typeof assetName === 'string' && assetName) {
    return `${username} @ ${assetName}`;
  }
  return unmapped(record);
}

function passwordMode(record: AuditEvent, t: Translate): string {
  const key = passwordModeLabels.get(record.action);
  return key ? t(key) : unmapped(record);
}

export function resultCode(record: AuditEvent) {
  const status = record.metadata?.status;
  if (record.event_type === 'auth.login.rate_limited') return 'rate_limited';
  if (record.event_type?.endsWith('.failed') || status === 'failed') return 'failed';
  if (['auth.login.succeeded', 'auth.logout', 'auth.session.revoked'].includes(record.event_type)) return 'completed';
  return typeof status === 'string' ? status : '';
}

export function resultLabel(record: AuditEvent) {
  const status = resultCode(record);
  return ['completed', 'success', 'delivered', 'failed', 'pending', 'rate_limited'].includes(status) ? (
    <StatusBadge domain="audit_result" status={status} />
  ) : (
    unmapped(record)
  );
}

function jobTypeLabel(record: AuditEvent, t: Translate): string {
  const jobType = record.metadata?.job_type;
  if (jobType === 'ansible.playbook') {
    const name = typeof record.metadata?.playbook_name === 'string' ? record.metadata?.playbook_name : '';
    const label = t('console.audit.playbook', { name });
    return record.metadata?.check_mode === true ? t('console.audit.dry', { label }) : label;
  }
  if (jobType === 'job.adhoc') return t('console.jobs.adhoc');
  return unmapped(record);
}

export function newestFirst(items: AuditEvent[]): AuditEvent[] {
  return [...items].sort((left, right) => {
    if (left.sequence_number !== right.sequence_number) return right.sequence_number - left.sequence_number;
    return (right.created_at || '').localeCompare(left.created_at || '');
  });
}

const operateColumns = (t: Translate): ColumnsType<AuditEvent> => [
  { title: t('console.audit.time'), dataIndex: 'created_at', render: (value) => <TimeText value={value} /> },
  { title: t('console.audit.actor'), render: (_value, record) => displayActor(record, t) },
  { title: t('console.audit.action'), render: (_value, record) => operateAction(record, t) },
  { title: t('console.audit.resource'), render: (_value, record) => operateResource(record, t) },
  { title: t('common.table.summary'), render: (_value, record) => operateSummary(record, t) }
];

const passwordColumns = (t: Translate): ColumnsType<AuditEvent> => [
  { title: t('console.audit.time'), dataIndex: 'created_at', render: (value) => <TimeText value={value} /> },
  { title: t('console.audit.actor'), render: (_value, record) => displayActor(record, t) },
  { title: t('common.table.account'), render: (_value, record) => passwordAccount(record, t) },
  { title: t('common.table.method'), render: (_value, record) => passwordMode(record, t) },
  { title: t('console.audit.result'), render: (_value, record) => resultLabel(record) }
];

const jobColumns = (t: Translate): ColumnsType<AuditEvent> => [
  { title: t('console.audit.time'), dataIndex: 'created_at', render: (value) => <TimeText value={value} /> },
  { title: t('console.audit.initiator'), render: (_value, record) => displayActor(record, t) },
  { title: t('console.audit.jobType'), render: (_value, record) => jobTypeLabel(record, t) },
  {
    title: t('console.audit.targetCount'),
    render: (_value, record) =>
      typeof record.metadata?.target_count === 'number' ? String(record.metadata?.target_count) : '-'
  },
  { title: t('console.audit.result'), render: (_value, record) => resultLabel(record) }
];

const activityMethodLabels = new Map<string, TranslationKey>([
  ['password', 'console.audit.passwordMethod'],
  ['totp', 'console.audit.totp'],
  ['sms', 'console.audit.sms'],
  ['email', 'console.audit.email'],
  ['security_key', 'console.audit.key'],
  ['passkey', 'console.audit.passkey'],
  ['oidc', 'console.audit.oidc'],
  ['oauth2', 'console.audit.oauth2'],
  ['cas', 'console.audit.cas'],
  ['saml', 'console.audit.saml'],
  ['2fa', 'console.audit.secondFactor']
]);

function activityEvent(record: AuditEvent, t: Translate): string {
  if (
    record.event_type === 'auth.login.succeeded' ||
    record.event_type === 'auth.login.failed' ||
    record.event_type === 'auth.login.rate_limited'
  ) {
    return t('console.audit.signIn');
  }
  if (record.event_type === 'auth.logout') return t('console.audit.signOut');
  if (record.event_type === 'auth.session.revoked') {
    const operator = record.metadata?.operator_username;
    const name = typeof operator === 'string' && operator ? operator : displayActor(record, t);
    return t('console.audit.forced', { name });
  }
  return unmapped(record);
}

function activityMethod(record: AuditEvent, t: Translate): string {
  const method = record.metadata?.method;
  if (typeof method !== 'string' || !method) return '—';
  return loginSessionMethod(method, t);
}

function activityIp(record: AuditEvent): string {
  const ip = record.metadata?.ip;
  return typeof ip === 'string' && ip ? ip : '—';
}

function activityUser(record: AuditEvent, t: Translate) {
  if (record.event_type === 'auth.login.rate_limited') {
    const attempted = record.metadata?.attempted_username;
    if (typeof attempted !== 'string' || !attempted) return '—';
    return (
      <span>
        {attempted}
        <Typography.Text type="secondary">{t('console.audit.attempt')}</Typography.Text>
      </span>
    );
  }
  if (record.event_type !== 'auth.login.failed') return displayActor(record, t);
  const attempted = record.metadata?.attempted_username;
  const name = typeof attempted === 'string' && attempted ? attempted : displayActor(record, t);
  return (
    <span>
      {name}
      <Typography.Text type="secondary">{t('console.audit.attempt')}</Typography.Text>
    </span>
  );
}

const activityColumns = (t: Translate): ColumnsType<AuditEvent> => [
  { title: t('console.audit.time'), dataIndex: 'created_at', render: (value) => <TimeText value={value} /> },
  { title: t('common.table.user'), render: (_value, record) => activityUser(record, t) },
  { title: t('console.audit.event'), render: (_value, record) => activityEvent(record, t) },
  { title: t('common.table.method'), render: (_value, record) => activityMethod(record, t) },
  { title: 'IP', render: (_value, record) => activityIp(record) },
  { title: t('console.audit.result'), render: (_value, record) => resultLabel(record) }
];

export const typedColumns: Partial<Record<(typeof typedLogTabs)[number], (t: Translate) => ColumnsType<AuditEvent>>> = {
  operate: operateColumns,
  activity: activityColumns,
  password: passwordColumns,
  job: jobColumns
};

export function isAuditAdmin(user: { is_superuser?: boolean; permissions?: string[] } | null): boolean {
  return Boolean(
    user?.is_superuser || user?.permissions?.includes('admin') || user?.permissions?.includes('sessions:revoke')
  );
}

export function loginSessionMethod(method: string, t: Translate): string {
  const key = activityMethodLabels.get(method);
  return key ? t(key) : method || '—';
}
