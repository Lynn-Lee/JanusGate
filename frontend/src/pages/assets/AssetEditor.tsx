import { SectionTitle } from '../../ui';
import { Alert, Form, Input, InputNumber, Segmented, Select, Switch } from 'antd';
import { useConfirm } from '../../hooks/useConfirm';
import { HostKeyPanel } from './HostKeyPanel';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { Editor } from '../console/Editor';
import { useAssetTypes, type Protocol } from '../console/assetTypes';
import { useApiMessage } from '../pageUtils';
import { useResource } from '../queries';
import type { Asset, AssetNode, ListResponse, Platform, Zone } from '../types';
import { connectProtocolsForPlatform, isK8sProtocol } from './connectProtocols';

type Draft = Pick<Asset, 'name' | 'address' | 'port' | 'asset_type' | 'username' | 'description' | 'namespace'
  | 'zone_id' | 'platform_id' | 'is_active' | 'clipboard_policy' | 'rdp_tls_mode' | 'rdp_cert_fingerprint'>
  & { assign?: boolean; reason?: string; server_ca?: string };

// 改动这些字段会放宽或收紧连接安全，后端要求审计理由。
const audited = ['clipboard_policy', 'rdp_tls_mode', 'rdp_cert_fingerprint'];
const fingerprintFormat = /^SHA256:([0-9a-f]{2}:?){31}[0-9a-f]{2}$/i;

const tlsLabels = {
  strict: 'console.assets.rdpTlsStrict',
  pinned: 'console.assets.rdpTlsPinned',
  insecure: 'console.assets.rdpTlsInsecure'
} as const;
const clipboardLabels = {
  bidirectional: 'console.policy.clipboardBidirectional',
  copy_only: 'console.policy.clipboardCopyOnly',
  paste_only: 'console.policy.clipboardPasteOnly',
  disabled: 'console.policy.clipboardDisabled'
} as const;

function Fields({ edit, assign }: { edit?: Asset; assign: boolean }) {
  const { t } = useI18n();
  const form = Form.useFormInstance();
  const type = Form.useWatch('asset_type', form);
  const selected = Form.useWatch('platform_id', form);
  const assigning = Form.useWatch('assign', form);
  const catalog = useAssetTypes();
  const zones = useResource<ListResponse<Zone>>('/api/v1/zones/');
  const platforms = useResource<Platform[]>('/api/v1/assets/platforms');
  const protocols = useResource<ListResponse<Protocol>>(!!type && !edit && '/api/v1/protocols/by-asset-type/' + type);
  const choices = platforms.data?.filter(p => (p.asset_type ?? p.category) === type && (p.is_active || p.id === edit?.platform_id));
  const current = choices?.find(p => p.id === selected);
  const required = [{ required: true, whitespace: true }];
  const offered = connectProtocolsForPlatform(current);
  const tlsMode = Form.useWatch('rdp_tls_mode', form);
  return <>
    <SectionTitle>{t('console.assets.basic')}</SectionTitle>
    <Form.Item name="name" label={t('workspace.assets.name')} rules={required}><Input maxLength={100} /></Form.Item>
    <Form.Item name="address" label={t('workspace.assets.address')} rules={required}><Input maxLength={200} /></Form.Item>
    <Form.Item name="asset_type" label={t('console.assets.fieldType')} rules={[{ required: true }]}>
      <Select disabled={!!edit} options={catalog} onChange={() => form.setFieldValue('platform_id', undefined)} /></Form.Item>
    <Form.Item name="platform_id" label={t('workspace.assets.platform')} rules={[{ required: true }]}
      extra={edit ? t('console.assets.typeImmutable') : platforms.error || protocols.error}>
      <Select disabled={!!edit || protocols.loading} options={choices?.map(p => ({ value: p.id, label: p.name }))}
        onChange={id => {
          const first = connectProtocolsForPlatform(choices?.find(p => p.id === id))[0];
          form.setFieldValue('port', protocols.data?.items.find(p => p.id === first)?.default_port ?? 22);
        }} /></Form.Item>
    <Form.Item name="port" label={t('workspace.assets.port')} rules={[{ required: true, type: 'number', min: 1, max: 65535 }]}>
      <InputNumber className="jg-mono" min={1} max={65535} precision={0} /></Form.Item>
    <Form.Item name="username" label={t('common.table.username')}><Input maxLength={100} /></Form.Item>
    <SectionTitle>{t('console.assets.network')}</SectionTitle>
    <Form.Item name="zone_id" label={t('console.assets.fieldZone')} extra={zones.error}>
      <Select allowClear placeholder={t('console.assets.zoneDirect')} options={zones.data?.items.map(z => ({ value: z.id, label: z.name }))} />
    </Form.Item>
    {assign && <Form.Item name="assign" valuePropName="checked" label={t('console.assets.auto')}><Switch /></Form.Item>}
    {assign && assigning && <Form.Item name="reason" label={t('common.confirm.reason')} rules={required} preserve={false}>
      <Input.TextArea maxLength={200} rows={2} />
    </Form.Item>}
    {(type === 'cloud' || connectProtocolsForPlatform(current).some(isK8sProtocol)) && <>
      <SectionTitle>{t('console.assets.advanced')}</SectionTitle>
      <Form.Item name="namespace" preserve={false} label={t('workspace.assets.namespace')}><Input maxLength={253} /></Form.Item>
      <Form.Item name="server_ca" preserve={false} label={t('console.assets.fieldServerCa')}
        extra={edit?.has_server_ca && t('console.assets.caConfigured')}><Input.TextArea rows={4} /></Form.Item>
    </>}
    {edit && <>
      <SectionTitle>{t('console.assets.securityTitle')}</SectionTitle>
      {offered.includes('ssh') && <HostKeyPanel assetId={edit.id} />}
      {offered.includes('rdp') && <>
        <Form.Item name="rdp_tls_mode" label={t('console.assets.rdpTlsMode')}>
          <Segmented data-testid="rdp-tls-segmented" options={(['strict', 'pinned', 'insecure'] as const)
            .map(value => ({ value, label: t(tlsLabels[value]) }))} />
        </Form.Item>
        {tlsMode === 'pinned' && <Form.Item name="rdp_cert_fingerprint" label={t('console.assets.rdpCertFingerprint')}
          rules={[{ required: true, pattern: fingerprintFormat, message: t('console.assets.rdpCertFormat') }]}>
          <Input className="jg-mono" maxLength={120} placeholder="SHA256:…" /></Form.Item>}
        {tlsMode === 'insecure' && <Alert type="warning" showIcon message={t('console.assets.rdpTlsInsecureWarning')} />}
      </>}
      {offered.some(p => ['rdp', 'vnc', 'ssh'].includes(p)) && <Form.Item name="clipboard_policy" label={t('console.policy.clipboard')}>
        <Segmented className="jg-wrap-segmented" data-testid="clipboard-policy-segmented"
          options={(Object.keys(clipboardLabels) as (keyof typeof clipboardLabels)[])
            .map(value => ({ value, label: t(clipboardLabels[value]) }))} />
      </Form.Item>}
    </>}
    {edit && <Form.Item name="is_active" valuePropName="checked" label={t('common.table.status')}><Switch /></Form.Item>}
    <Form.Item name="description" label={t('common.table.description')}><Input.TextArea rows={3} showCount maxLength={500} /></Form.Item>
  </>;
}

export function AssetEditor({ asset, node, close, reload }: {
  asset?: Asset; node?: AssetNode; close: () => void; reload: () => void
}) {
  const { t } = useI18n();
  const { api } = useAuth();
  const message = useApiMessage();
  const { confirmAudited } = useConfirm();
  return <Editor<Draft> title={t(asset ? 'console.assets.edit' : 'console.assets.create')} onClose={close} width={560}
    initial={asset ?? { asset_type: 'host', port: 22 }} onSave={async ({ asset_type, platform_id, assign, reason, server_ca, ...rest }) => {
      const data = { ...rest, zone_id: rest.zone_id ?? null, server_ca: server_ca?.trim() || undefined };
      if (asset) {
        const changes = Object.fromEntries(Object.entries(data).filter(([k, v]) => v !== asset[k as keyof Asset]));
        const path = '/api/v1/assets/' + asset.id;
        if (Object.keys(changes).some(k => audited.includes(k))) {
          let saved = false;
          await confirmAudited({
            title: t('console.assets.securityConfirm'),
            description: asset.name,
            onConfirm: async ({ reason: why }) => { await api.patch(path, changes, why); saved = true; }
          });
          if (!saved) return false;
        } else await api.patch(path, changes);
      } else {
        const created = await api.post<Asset>('/api/v1/assets/', { ...data, asset_type, platform_id });
        if (assign && node) {
          try { await api.post('/api/v1/asset-nodes/' + node.id + '/assets', { asset_id: created.id }, reason); }
          catch { message.error(t('console.assets.partial')); }
        }
      }
      reload();
    }}>
    {asset && !asset.is_active && <Alert type="warning" message={t('workspace.assets.inactive')} />}
    <Fields edit={asset} assign={!asset && !!node && !node.is_root} />
  </Editor>;
}
