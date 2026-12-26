import { useUrlFilters } from '../hooks/useUrlFilters';
import { useAssetsById } from './assets/assetQueries';
import { Overlay } from '../ui/Overlay';
import { useState } from 'react';
import { Button, Select, Tag } from 'antd';
import { PlusOutlined } from '@ant-design/icons';
import { useI18n } from '../i18n';
import { useMedia } from '../theme/Preferences';
import { useConfirm } from '../hooks/useConfirm';
import { useAuth } from '../auth/AuthContext';
import { DataTable, EntityRef, PageHeader, RowActions, StatusBadge } from '../ui';
import { useApiMessage } from './pageUtils';
import { tableState, useAccess, useResource } from './queries';
import type { Account, ListResponse, TreeAsset } from './types';
import { AccountDetailDrawer } from './accounts/AccountDetailDrawer';
import { AccountFormDrawer } from './accounts/AccountFormDrawer';
import { policy, protocols, credential } from './accounts/labels';

export function AccountsPage() {
  const { api } = useAuth(),
    { t } = useI18n(),
    { can } = useAccess(),
    { confirm } = useConfirm(),
    msg = useApiMessage();
  const mobile = useMedia('(max-width: 767px)');
  const { params, q, filter, update, pagination } = useUrlFilters({ status: ['active', 'inactive'], verify: ['success','failed','unverified','verifying'] });
  const status = params.get('status') || undefined, verify = params.get('verify') || undefined;
  const protocol = params.get('protocol') || undefined;
  const detail = Number(params.get('accountId')) || undefined;
  const setDetail = (accountId?: number) => update({ accountId });
  const [edit, setEdit] = useState<Account | null>(),
    [revision, refresh] = useState(0);
  const [tasks, setTasks] = useState<Record<number, string[]>>({});
  const source = useResource<ListResponse<Account>>('/api/v1/accounts/', revision);
  const inventory = useAssetsById<TreeAsset>(can('assets:read') ? source.data?.items.map(a => a.asset_id) ?? [] : [], true);
  const assets = inventory.data ?? [];
  const asset = (a: Account) => assets.find((v) => v.id === a.asset_id);
  const rows = (source.data?.items ?? []).filter(
    (a) =>
      (!status || status === a.status) &&
      (!verify || verify === (a.verify_status || 'unverified')) &&
      (!protocol || protocol === a.protocol) &&
      [a.username, a.secret_id, asset(a)?.name].join(' ').toLowerCase().includes(q.toLowerCase())
  );
  const selected = source.data?.items?.find((a) => a.id === detail);
  const write = can('accounts:write');
  const create = write && params.get('action') === 'create';
  const closeEditor = () => {
    setEdit(undefined);
    if (create) update({ action: null });
  };
  function operations(a: Account) {
    const submit = async (path: string, reason?: string) => {
      const result = await api.post<{ job_id?: string }>('/api/v1/accounts/' + a.id + '/' + path, reason ? { reason } : {});
      if (result.job_id) setTasks((prev) => ({ ...prev, [a.id]: [...(prev[a.id] ?? []), result.job_id!] }));
      msg.success(
        t(
          path === 'rotations'
            ? 'console.accounts.scheduled'
            : path === 'push'
              ? 'console.accounts.pushed'
              : path === 'backups'
                ? 'console.accounts.backupStarted'
                : path === 'verify-gateway'
                  ? 'console.accounts.gatewayStarted'
                  : 'console.accounts.verifying'
        )
      );
      refresh((v) => v + 1);
    };
    return [
      ...(write && a.protocol === 'ssh'
        ? [
            { label: t('console.accounts.verify'), onClick: () => void submit('verify').catch(msg.error) },
            ...(a.credential_type === 'password'
              ? []
              : [
                  {
                    label: t('console.accounts.push'),
                    onClick: () =>
                      void confirm({
                        title: t('console.accounts.pushKey'),
                        description: t('console.accounts.pushImpact'),
                        impacts: [a.username],
                        okText: t('console.accounts.push'),
                        onConfirm: () => submit('push')
                      })
                  }
                ]),
            {
              label: t('console.accounts.gateway'),
              onClick: () =>
                void confirm({
                  title: t('console.accounts.gatewayAccount'),
                  description: t('console.accounts.gatewayImpact'),
                  impacts: [a.username],
                  okText: t('console.accounts.gateway'),
                  onConfirm: () => submit('verify-gateway')
                })
            }
          ]
        : []),
      ...(can('accounts:rotate')
        ? [
            {
              label: t('console.accounts.rotate'),
              danger: true,
              onClick: () =>
                void confirm({
                  title: t('console.accounts.rotate'),
                  description: t('console.accounts.rotateImpact', { name: a.username }),
                  severity: 'danger',
                  reasonMode: 'required',
                  onConfirm: ({ reason }) => submit('rotations', reason)
                })
            }
          ]
        : []),
      ...(write
        ? [
            {
              label: t('console.accounts.backup'),
              onClick: () =>
                void confirm({
                  title: t('console.accounts.backupAccount'),
                  description: t('console.accounts.backupImpact'),
                  impacts: [a.username],
                  okText: t('console.accounts.backup'),
                  onConfirm: () => submit('backups')
                })
            }
          ]
        : [])
    ];
  }
  return (
    <div className="jg-page jg-w2b">
      <PageHeader
        title={t('nav.menu.accounts')}
        subtitle={t('console.accounts.subtitle')}
        actions={
          write && (
            <Button type="primary" icon={<PlusOutlined aria-hidden />} onClick={() => setEdit(null)}>
              {t('console.accounts.create')}
            </Button>
          )
        }
      />
      <DataTable
        rowKey="id"
        {...tableState(source)}
        dataSource={rows}
        scroll={{ x: 1120 }}
        pagination={pagination}
        search={{ value: q, onChange: filter('q') }}
        filters={
          <>
            <Select placeholder={t('common.table.protocol')} allowClear value={protocol} onChange={filter('protocol')} options={protocols} />
            <Select
              placeholder={t('common.table.status')}
              allowClear
              value={status} onChange={filter('status')}
              options={['active', 'inactive'].map((value) => ({
                value,
                label: <StatusBadge domain="account" status={value} />
              }))}
            />
            <Select
              placeholder={t('console.accounts.verifyStatus')}
              allowClear
              value={verify} onChange={filter('verify')}
              options={['success', 'failed', 'unverified', 'verifying'].map((value) => ({
                value,
                label: <StatusBadge domain="verify" status={value} />
              }))}
            />
          </>
        }
        columns={[
          {
            priority: 'essential', title: t('common.table.username'),
            width: 175,
            render: (_, a) => (
              <>
                <EntityRef kind="account" id={a.id} name={a.username} onClick={() => setDetail(a.id)} />
                {a.template_id && <Tag>#{a.template_id}</Tag>}
              </>
            )
          },
          {
            priority: 'essential', title: t('common.table.asset'),
            width: 200,
            render: (_, a) => <EntityRef kind="asset" id={a.asset_id} name={asset(a)?.name} meta={asset(a)?.address} />
          },
          { title: t('common.table.protocol'), render: (_, a) => (a.protocol?.toUpperCase() || '—') + ' · ' + credential(a, t) },
          { priority: 'essential', title: t('common.table.status'), render: (_, a) => <StatusBadge domain="account" status={a.status} /> },
          {
            title: t('console.accounts.verifyStatus'),
            render: (_, a) => <StatusBadge domain="verify" status={a.verify_status || 'unverified'} />
          },
          { priority: 'optional', title: t('console.accounts.policy'), render: (_, a) => policy(a.rotation_policy, t) },
          {
            priority: 'essential', title: t('common.table.action'),
            fixed: mobile ? false : 'right',
            width: 210,
            render: (_, a) => (
              <RowActions
                actions={[
                  { label: t('common.actions.details'), onClick: () => setDetail(a.id) },
                  ...(write ? [{ label: t('common.actions.edit'), onClick: () => setEdit(a) }] : []),
                  ...operations(a)
                ]}
              />
            )
          }
        ]}
      />
      <Overlay value={selected}>{selected => (
        <AccountDetailDrawer
          key={selected.id}
          account={selected}
          asset={asset(selected)}
          revision={revision}
          jobs={tasks[selected.id] ?? []}
          operations={operations(selected)}
          close={() => setDetail(undefined)}
          reload={() => refresh((v) => v + 1)}
        />
      )}</Overlay>
      <Overlay value={create ? null : edit}>{edit => (
        <AccountFormDrawer
          account={edit}
          close={closeEditor}
          saved={() => {
            closeEditor();
            refresh((v) => v + 1);
          }}
        />
      )}</Overlay>
    </div>
  );
}
