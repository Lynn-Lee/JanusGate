import { DetailDrawer, Overlay } from '../../ui/Overlay';
import { PlusOutlined } from '@ant-design/icons';
import { Button, Card, Checkbox, Form, Input, Select, Switch, Tag } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { DataTable, EntityRef, PageHeader, RowActions, StatusBadge } from '../../ui';
import { connectProtocolsForPlatform, isWiredConnectProtocol } from '../assets/connectProtocols';
import { QueryBlock } from '../QueryBlock';
import { tableState, useResource } from '../queries';
import type { ListResponse, Platform } from '../types';
import { Editor } from './Editor';
import { useAssetTypes, type Protocol } from './assetTypes';

type PlatformProtocol = Protocol & { protocol_id: string; port: number; is_primary: boolean };
type Draft = { name: string; category: string; asset_type: string; protocols: string[]; is_active: boolean };
const path = '/api/v1/assets/platforms';

function Wired({ value }: { value: boolean }) {
  const { t } = useI18n();
  return <StatusBadge status={value} domain="account" label={t(value ? 'console.platforms.wired' : 'console.platforms.unwired')} />;
}

function PlatformDetail({ row, close }: { row: Platform; close: () => void }) {
  const { t } = useI18n();
  const types = useAssetTypes();
  const mobile = useMedia('(max-width: 767px)');
  const protocols = useResource<ListResponse<PlatformProtocol>>(path + '/' + row.id + '/protocols');
  return <DetailDrawer width={mobile ? '100%' : 560} onClose={close} title={t('console.platforms.protocolsTitle')}>
    <div className="jg-stack-md">
      <div className="jg-row"><EntityRef kind="platform" id={row.id} name={row.name}
        meta={types.find(o => o.value === row.category)?.label ?? row.category} />
        <StatusBadge domain="account" status={row.is_active} /></div>
      <QueryBlock query={protocols}>
        <DataTable rowKey="protocol_id" dataSource={protocols.data?.items} pagination={false} showDensityToggle={false} columns={[
          { title: t('common.table.protocol'), render: (_, p) => <>{p.name} {p.is_primary && <Tag>{t('console.platforms.primary')}</Tag>}</> },
          { title: t('workspace.assets.port'), dataIndex: 'port', className: 'jg-mono' },
          { title: t('console.platforms.credentials'), render: (_, p) => p.credential_types.join(', ') },
          { title: t('console.platforms.channel'), render: (_, p) => <Wired value={p.channel_wired} /> }
        ]} />
      </QueryBlock>
    </div>
  </DetailDrawer>;
}

function PlatformFields({ editing }: { editing: boolean }) {
  const { t } = useI18n();
  const types = useAssetTypes();
  const form = Form.useFormInstance();
  const type = Form.useWatch('asset_type', form);
  const protocols = useResource<ListResponse<Protocol>>(!!type && '/api/v1/protocols/by-asset-type/' + type);
  return <>
    <Form.Item name="name" label={t('common.table.name')} rules={[{ required: true, whitespace: true }]}>
      <Input maxLength={50} /></Form.Item>
    <Form.Item name="asset_type" label={t('console.assets.fieldType')} rules={[{ required: true }]}>
      <Select disabled={editing} options={types} onChange={category => form.setFieldsValue({ category, protocols: [] })} />
    </Form.Item>
    <Form.Item name="category" label={t('console.platforms.category')} rules={[{ required: true }]}><Input maxLength={20} /></Form.Item>
    <Form.Item name="protocols" label={t('common.table.protocol')}
        rules={[{ type: 'array', required: true, min: 1, message: t('console.platforms.choose') }]}>
        <Checkbox.Group className="jg-stack-sm" disabled={protocols.loading || !!protocols.error} options={protocols.data?.items.map(p => ({ value: p.id,
          label: <span>{p.name} · <span className="jg-mono">{p.default_port}</span> <Wired value={p.channel_wired} /></span> }))} />
    </Form.Item>
    <QueryBlock query={protocols}>{null}</QueryBlock>
    <Form.Item name="is_active" valuePropName="checked" label={t('common.table.status')}><Switch /></Form.Item>
  </>;
}

export default function PlatformsPage() {
  const { t } = useI18n();
  const { api, user } = useAuth();
  const write = !!user?.is_superuser;
  const { confirmAudited } = useConfirm();
  const types = useAssetTypes();
  const query = useResource<Platform[]>(path);
  const [search, setSearch] = useState('');
  const [type, setType] = useState<string>();
  const [detail, setDetail] = useState<Platform>();
  const [edit, setEdit] = useState<Platform | null>();
  const create = write && <Button type="primary" icon={<PlusOutlined />} onClick={() => setEdit(null)}>{t('console.platforms.create')}</Button>;
  const label = (value: string) => types.find(o => o.value === value)?.label ?? value;
  const rows = query.data?.filter(p => (!type || (p.asset_type || p.category) === type) && p.name.toLowerCase().includes(search.trim().toLowerCase()));
  return <section className="jg-page">
    <PageHeader title={t('nav.menu.platforms')} subtitle={t('console.platforms.subtitle')} actions={create} />
    <Card><DataTable rowKey="id" dataSource={rows} {...tableState(query)} search={{ value: search, onChange: setSearch }}
      filters={<Select allowClear placeholder={t('console.assets.fieldType')} options={types} value={type} onChange={setType} />}
      empty={{ title: t('common.state.empty'), action: create }} columns={[
        { title: t('workspace.assets.platform'), render: (_, p) => <EntityRef kind="platform" id={p.id} name={p.name} onClick={() => setDetail(p)} /> },
        { title: t('console.assets.fieldType'), render: (_, p) => <Tag>{label(p.asset_type || p.category)}</Tag> },
        { title: t('console.platforms.category'), render: (_, p) => label(p.category) },
        { title: t('common.table.protocol'), render: (_, p) => connectProtocolsForPlatform(p).map(id =>
          <Tag key={id} className={isWiredConnectProtocol(id) ? '' : 'jg-unwired'}>{id.toUpperCase()}</Tag>) },
        { title: t('common.table.status'), render: (_, p) => <StatusBadge domain="account" status={p.is_active} /> },
        { title: t('common.table.action'), fixed: 'right', render: (_, p) => <RowActions actions={[
          { label: t('console.platforms.viewProtocols'), onClick: () => setDetail(p) },
          ...(write ? [{ label: t('common.actions.edit'), onClick: () => setEdit(p) },
          { label: t('common.actions.delete'), danger: true, onClick: () => void confirmAudited({
            title: t('console.platforms.delete'), description: p.name, requireMatchText: p.name, severity: 'critical',
            onConfirm: async ({ reason }) => { await api.delete(path + '/' + p.id, reason); query.reload(); }
          }) }] : [])
        ]} /> }
      ]} /></Card>
    <Overlay value={detail}>{detail => <PlatformDetail row={detail} close={() => setDetail(undefined)} />}</Overlay>
    <Overlay value={write ? edit : undefined}>{edit => <Editor<Draft> title={t(edit ? 'console.platforms.edit' : 'console.platforms.create')}
      initial={edit ? { ...edit, protocols: connectProtocolsForPlatform(edit) } : { asset_type: 'host', category: 'host', is_active: true }}
      onClose={() => setEdit(undefined)} onSave={async ({ asset_type, protocols, ...rest }) => {
        if (!protocols?.length) throw new Error(t('console.platforms.choose'));
        const body = { ...rest, name: rest.name.trim(), protocols: JSON.stringify(protocols) };
        if (edit) await api.patch(path + '/' + edit.id, body);
        else await api.post(path, { ...body, asset_type });
        query.reload();
      }}>
      <PlatformFields editing={!!edit} />
    </Editor>}</Overlay>
  </section>;
}
