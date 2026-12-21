import { Button, Form, Input, InputNumber, Select, Tabs, Typography } from 'antd';
import { PlusOutlined } from '@ant-design/icons';
import { useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { fetchAllDirectoryUsers } from '../api/directory';
import { useI18n } from '../i18n';
import { useConfirm } from '../hooks/useConfirm';
import { useMedia } from '../theme/Preferences';
import { DataTable, EntityRef, FilterBar, Overlay, PageHeader, StatusBadge, TimeText } from '../ui';
import { duration } from '../ui/duration';
import { Editor } from './console/Editor';
import { useApiData, useApiMessage } from './pageUtils';
import { tableState, useAccess, useResource } from './queries';
import { useTab } from './useTab';
import type { Account, Asset, ListResponse, SshCertificate, SshCertificateAuthority, SshCertificateAuthorityTrustBundle } from './types';

const caPath = '/api/v1/ssh-certificate-authorities/';
const certPath = '/api/v1/ssh-certificates/';
const required = [{ required: true }];
type Draft = { name: string; public_key: string; private_key_secret_id: string; validity_seconds: number;
  ca_id: number; account_id: number; asset_id: number; principal: string };

export function SshCaPage() {
  const { t } = useI18n();
  const { api } = useAuth();
  const { can } = useAccess();
  const mobile = useMedia('(max-width: 767px)');
  const toast = useApiMessage();
  const [tab, change] = useTab(['authorities', 'trust-bundle', 'certificates']);
  const [editor, edit] = useState<'ca' | 'certificate'>();
  const [status, filter] = useState<string>();
  const [page, paginate] = useState({ current: 1, pageSize: 20 });
  const { current, pageSize } = page;
  const issuing = editor === 'certificate';
  const listing = tab === 'certificates';
  const authorities = useResource<ListResponse<SshCertificateAuthority>>(caPath);
  const trustBundle = useResource<SshCertificateAuthorityTrustBundle>((tab === 'trust-bundle' || issuing) && caPath + 'trust-bundle');
  const params = new URLSearchParams({ limit: String(pageSize), offset: String((current - 1) * pageSize) });
  if (status) params.set('status', status);
  const certificates = useResource<ListResponse<SshCertificate>>(listing && certPath + '?' + params);
  const accounts = useResource<ListResponse<Account>>((listing || issuing) && '/api/v1/accounts/');
  const assets = useResource<Asset[]>(issuing && '/api/v1/assets/');
  const directory = useApiData(() => listing ? fetchAllDirectoryUsers(api) : Promise.resolve(null), [listing]);
  const { confirm, confirmLocal } = useConfirm();
  const revokeCertificate = (certificate: SshCertificate) => confirm({
    title: t('console.ca.revoke'), description: t('console.ca.impact'),
    severity: 'danger', reasonMode: 'required', impacts: [String(certificate.serial), certificate.principal],
    okText: t('common.actions.revoke'),
    onConfirm: async ({ reason }) => {
      await api.post<SshCertificate>(`/api/v1/ssh-certificates/${certificate.id}/revoke`, { reason });
      toast.success(t('console.ca.revoked'));
      certificates.reload();
    }
  });


  const disable = (row: SshCertificateAuthority) => confirmLocal({
    title: t('console.ca.disableAuthority'), description: t('console.ca.disableImpact'),
    severity: 'critical', requireMatchText: row.name, impacts: [row.name],
    onConfirm: async () => {
      await api.post(caPath + row.id + '/disable', {});
      authorities.reload();
      trustBundle.reload();
    }
  });
  const trustKey = (key: string) => <Typography.Text className="jg-mono" copyable={{
    text: key, tooltips: [t('console.ca.copyTrustKey'), t('common.actions.copySuccess')]
  }}>{key.slice(0, 36)}{key.length > 36 ? '…' : ''}</Typography.Text>;
  const title = (ca: boolean) => t(ca ? 'console.ca.createAuthority' : 'console.ca.issueCert');
  const create = tab === 'authorities' && can('ssh-certificate-authorities:create');
  const issue = listing && can('ssh-certificates:issue');
  const add = (create || issue) && <Button type="primary" icon={<PlusOutlined aria-hidden />} onClick={() => edit(create ? 'ca' : 'certificate')}>
    {title(create)}</Button>;
  const cas = authorities.data?.items ?? [];
  return <section className="jg-page">
    <PageHeader title={t('nav.menu.ca')} actions={add} footer={<Tabs activeKey={tab} onChange={change} items={[
      { key: 'authorities', label: t('console.ca.title') }, { key: 'trust-bundle', label: t('console.ca.bundle') },
      { key: 'certificates', label: t('console.ca.certs') }
    ]} />} />
    {tab === 'authorities' && <DataTable rowKey="id" dataSource={cas} {...tableState(authorities)} columns={[
      { title: t('common.table.name'), render: (_, row) => <EntityRef kind="ca" name={row.name} id={row.id} /> },
      { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="ssh_ca" status={value} /> },
      { title: t('console.ca.validity'), dataIndex: 'validity_seconds', render: value => duration(value, t) },
      { title: t('console.ca.key'), dataIndex: 'public_key', render: trustKey },
      { title: t('common.table.action'), hidden: !can('ssh-certificate-authorities:disable'), render: (_, row) =>
        <Button danger type="link" disabled={row.status !== 'active'} onClick={() => disable(row)}>{t('console.ca.disableAuthority')}</Button> }
    ]} />}
    {tab === 'trust-bundle' && <DataTable rowKey="ca_id" dataSource={trustBundle.data?.items} {...tableState(trustBundle)} columns={[
      { title: 'CA', render: (_, row) => <EntityRef kind="ca" id={row.ca_id} name={cas.find(ca => ca.id === row.ca_id)?.name ?? row.name} /> },
      { title: t('console.ca.trusted'), render: (_, row) => t('console.ca.assets', { total: row.trusted_asset_ids.length }) },
      { title: 'TrustedUserCAKeys', dataIndex: 'public_key', render: trustKey }
    ]} />}
    {listing && <DataTable<SshCertificate> rowKey="id" dataSource={certificates.data?.items} {...tableState(certificates)}
      filters={<FilterBar label={t('console.ca.certs')}><Select allowClear className="jg-filter-field"
        aria-label={t('common.table.status')} placeholder={t('common.table.status')} value={status}
        options={(['issued', 'revoked'] as const).map(value => ({ value, label: t(`status.ssh_cert.${value}`) }))}
        onChange={value => { filter(value); paginate({ current: 1, pageSize }); }} /></FilterBar>}
      pagination={{ ...page, total: certificates.data?.total, onChange: (current, pageSize) => paginate({ current, pageSize }) }}
      columns={[
        { title: t('console.ca.serial'), dataIndex: 'serial', className: 'jg-mono' },
        { title: t('console.ca.principal'), dataIndex: 'principal', className: 'jg-mono' },
        { title: t('common.table.account'), render: (_, row) => <EntityRef kind="account" id={row.account_id}
          name={accounts.data?.items.find(a => a.id === row.account_id)?.username} /> },
        { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="ssh_cert" status={value} /> },
        { title: t('console.ca.issuer'), dataIndex: 'requested_by', render: id => <EntityRef kind="user" id={id}
          name={directory.data?.items.find(u => String(u.id) === String(id))?.username} /> },
        { title: t('console.ca.until'), dataIndex: 'valid_before', render: value => <TimeText value={value} /> },
        { title: t('common.table.action'), fixed: mobile ? false : 'right', hidden: !can('ssh-certificates:revoke'),
          render: (_, row) => <Button danger type="link" aria-label={t('console.ca.revokeSerial', { serial: row.serial })}
            disabled={row.status !== 'issued'} onClick={() => revokeCertificate(row)}>{t('common.actions.revoke')}</Button> }
      ]} />}
    <Overlay value={editor}>{kind => <Editor<Draft> title={title(kind === 'ca')} width={520} initial={{ validity_seconds: 900 }}
      onClose={() => edit(undefined)}
      onValuesChange={(fields, form) => {
        if ('ca_id' in fields) form.resetFields(['asset_id', 'account_id']);
        if ('asset_id' in fields) form.resetFields(['account_id']);
      }}
      onSave={async values => {
        await api.post(kind === 'ca' ? caPath : certPath, values);
        if (kind === 'ca') authorities.reload();
        else certificates.reload();
      }}>
      {kind === 'ca' ? <>
        <Form.Item label={t('common.table.name')} name="name" rules={required}><Input maxLength={120} /></Form.Item>
        <Form.Item label={t('console.ca.secretId')} name="private_key_secret_id" rules={required}><Input maxLength={120} /></Form.Item>
        <Form.Item label={t('console.ca.validSeconds')} name="validity_seconds" rules={required}><InputNumber min={60} max={86400} precision={0} /></Form.Item>
      </> : <>
        <Form.Item name="ca_id" label="CA" rules={required}>
          <Select options={cas.filter(c => c.status === 'active').map(c => ({ value: c.id, label: c.name }))} />
        </Form.Item>
        <Form.Item noStyle dependencies={['ca_id']}>{form => {
          const trusted = trustBundle.data?.items.find(c => c.ca_id === form.getFieldValue('ca_id'))?.trusted_asset_ids ?? [];
          return <Form.Item name="asset_id" label={t('common.table.asset')} rules={required}>
            <Select loading={assets.loading || trustBundle.loading} showSearch optionFilterProp="label"
              options={assets.data?.filter(a => trusted.includes(a.id)).map(a => ({ value: a.id, label: a.name }))} />
          </Form.Item>;
        }}</Form.Item>
        <Form.Item noStyle dependencies={['asset_id']}>{form =>
          <Form.Item name="account_id" label={t('common.table.account')} rules={required}>
            <Select loading={accounts.loading} options={accounts.data?.items.filter(a => a.asset_id === form.getFieldValue('asset_id') && a.protocol === 'ssh')
              .map(a => ({ value: a.id, label: a.username }))} />
          </Form.Item>}</Form.Item>
        <Form.Item name="principal" label={t('console.ca.principal')} rules={required}><Input maxLength={120} /></Form.Item>
      </>}
      <Form.Item label={t('console.ca.key')} name="public_key" rules={required}><Input.TextArea className="jg-mono" rows={4} /></Form.Item>
    </Editor>}</Overlay>
  </section>;
}
