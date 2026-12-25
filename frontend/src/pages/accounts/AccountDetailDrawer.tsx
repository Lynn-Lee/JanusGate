import { DetailDrawer } from '../../ui/Overlay';
import { useEffect, useState } from 'react';
import { Button, Descriptions, Tabs, Tooltip } from 'antd';
import { EyeOutlined, EyeInvisibleOutlined, CopyOutlined } from '@ant-design/icons';
import { useMedia } from '../../theme/Preferences';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { DataTable, EntityRef, TimeText, StatusBadge } from '../../ui';
import { useApiMessage } from '../pageUtils';
import { useResource, useAccess, tableState } from '../queries';
import type { Account, AccountBackup, AutomationJobRun, CredentialRotation, ListResponse, TreeAsset } from '../types';
import { policy, credential } from './labels';

export function AccountDetailDrawer({
  account: a,
  asset,
  jobs,
  operations,
  revision,
  reload,
  close
}: {
  account: Account;
  asset?: TreeAsset;
  jobs: string[];
  operations: Array<{ label: string; danger?: boolean; onClick: () => void }>;
  revision: number;
  reload: () => void;
  close: () => void;
}) {
  const { api } = useAuth(),
    { t } = useI18n(),
    { can } = useAccess(),
    msg = useApiMessage(),
    { confirmAudited } = useConfirm();
  const mobile = useMedia('(max-width: 767px)');
  const [tab, setTab] = useState('overview'),
    [reveal, setReveal] = useState(false);
  const path = '/api/v1/accounts/' + a.id;
  const rotations = useResource<ListResponse<CredentialRotation>>(tab === 'rotations' && path + '/rotations', revision);
  const backups = useResource<ListResponse<AccountBackup>>(tab === 'backups' && path + '/backups', revision);
  const runs = useResource<ListResponse<AutomationJobRun>>(tab === 'tasks' && '/api/v1/automation/jobs/runs', revision);
  useEffect(() => {
    if (!reveal) return;
    const timer = setTimeout(() => setReveal(false), 30000);
    return () => clearTimeout(timer);
  }, [reveal]);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(a.secret_id);
      msg.success(t('console.accounts.clipWarning'));
      setTimeout(async () => {
        try {
          if ((await navigator.clipboard.readText()) === a.secret_id) await navigator.clipboard.writeText('');
        } catch {
          /* Browser policy may deny background clipboard access. */
        }
      }, 30000);
    } catch {
      msg.error(t('common.actions.copyFailed'));
    }
  };
  const allowed = [...jobs, a.last_verify_message_id, a.last_gateway_verify_message_id];
  return (
    <DetailDrawer
      rootClassName="jg-drawer"
      title={a.username}
      width={mobile ? '100%' : 600}
      onClose={close}
      footer={
        <div className="jg-row">
          {operations.map((op) => (
            <Button key={op.label} onClick={op.onClick} danger={op.danger}>
              {op.label}
            </Button>
          ))}
        </div>
      }
    >
      <Tabs
        activeKey={tab}
        onChange={(v) => {
          setTab(v);
          setReveal(false);
        }}
        items={(['overview', 'rotations', 'backups', 'tasks'] as const)
          .filter((k) => k !== 'tasks' || can('automation:read'))
          .map((key) => ({ key, label: t(`console.accounts.${key}`) }))}
      />
      {tab === 'overview' && (
        <div className="jg-stack-md">
          <Descriptions size="small" column={mobile ? 1 : 2}>
            <Descriptions.Item label={t('common.table.asset')}>
              <EntityRef kind="asset" name={asset?.name} id={a.asset_id} />
            </Descriptions.Item>
            <Descriptions.Item label={t('common.table.protocol')}>
              {a.protocol?.toUpperCase() || '—'} · {credential(a, t)}
            </Descriptions.Item>
            <Descriptions.Item label={t('console.accounts.policy')}>{policy(a.rotation_policy, t)}</Descriptions.Item>
            <Descriptions.Item label={t('console.accounts.template')}>{a.template_id || '—'}</Descriptions.Item>
            <Descriptions.Item label={t('common.table.status')}>
              <StatusBadge domain="account" status={a.status} />
            </Descriptions.Item>
            <Descriptions.Item label={t('console.accounts.gateway')}>
              <StatusBadge domain="verify" status={a.gateway_verify_status || 'unverified'} />
            </Descriptions.Item>
            <Descriptions.Item label={t('common.table.tenant')}>
              {[a.organization_id, a.team_id, a.project_id].filter(Boolean).join(' / ') || '—'}
            </Descriptions.Item>
            {a.use_token_request && (
              <Descriptions.Item label={t('console.accounts.lifetime')}>{a.token_ttl_seconds}</Descriptions.Item>
            )}
          </Descriptions>
          <strong>{t('console.accounts.secret')}</strong>
          <div className="jg-row jg-preview">
            <code>{!a.secret_id ? '—' : reveal ? a.secret_id : 'vault://••••••••••••'}</code>
            <Tooltip title={t('console.accounts.secretMasked')}>
              <Button
                aria-label={t(reveal ? 'console.accounts.hide' : 'console.accounts.reveal')}
                disabled={!a.secret_id}
                icon={reveal ? <EyeInvisibleOutlined /> : <EyeOutlined />}
                onClick={() => setReveal(!reveal)}
              />
            </Tooltip>
            <Button icon={<CopyOutlined />} disabled={!a.secret_id} onClick={() => void copy()}>
              {t('console.accounts.copy')}
            </Button>
          </div>
        </div>
      )}
      {tab === 'rotations' && (
        <DataTable
          {...tableState(rotations)}
          rowKey="id"
          dataSource={rotations.data?.items ?? []}
          columns={[
            { title: t('common.table.status'), render: (_, r) => <StatusBadge domain="account" status={r.status} /> },
            { title: t('console.accounts.reason'), dataIndex: 'reason' },
            { title: t('console.accounts.requester'), dataIndex: 'requested_by' },
            {
              title: t('console.accounts.scheduledAt'),
              render: (_, r) => <TimeText value={r.scheduled_at} emptyText={t('console.accounts.now')} />
            }
          ]}
        />
      )}
      {tab === 'backups' && (
        <DataTable
          {...tableState(backups)}
          rowKey="id"
          dataSource={backups.data?.items ?? []}
          columns={[
            { title: t('console.accounts.job'), dataIndex: 'message_id' },
            { title: t('console.audit.time'), render: (_, r) => <TimeText value={r.created_at} /> },
            {
              title: t('common.table.action'),
              hidden: !can('accounts:write'),
              render: (_, r) => (
                <Button
                  danger
                  onClick={() =>
                    void confirmAudited({
                      title: t('console.accounts.restoreTitle'),
                      description: t('console.accounts.restoreImpact'),
                      impacts: [r.message_id],
                      onConfirm: async ({ reason }) => {
                        await api.post(path + '/backups/' + r.id + '/restore', undefined, reason);
                        setReveal(false);
                        reload();
                        msg.success(t('console.accounts.restored'));
                      }
                    })
                  }
                >
                  {t('console.accounts.restore')}
                </Button>
              )
            }
          ]}
        />
      )}
      {tab === 'tasks' && <p>{t('console.accounts.taskHint')}</p>}
      {tab === 'tasks' && (
        <DataTable
          {...tableState(runs)}
          rowKey="message_id"
          dataSource={
            runs.data?.items?.filter(
              (r) =>
                allowed.includes(r.message_id) &&
                ['account.push', 'account.verify', 'account.verify_gateway'].includes(r.job_type)
            ) ?? []
          }
          columns={[
            { title: t('console.accounts.job'), dataIndex: 'message_id' },
            { title: t('common.table.type'), dataIndex: 'job_type' },
            { title: t('common.table.status'), render: (_, r) => <StatusBadge domain="job" status={r.status} /> },
            { title: t('console.accounts.reason'), dataIndex: 'error_code' }
          ]}
        />
      )}
    </DetailDrawer>
  );
}
