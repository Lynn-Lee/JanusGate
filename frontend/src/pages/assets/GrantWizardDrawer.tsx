import { useConfirm } from '../../hooks/useConfirm';
import { AssetSelect } from './AssetSelect';
import { useAssetsById } from './assetQueries';
import { DetailDrawer, Overlay } from '../../ui/Overlay';
import { useState } from 'react';
import { Alert, Button, DatePicker, Descriptions, Form, Input, Radio, Select, Steps, TreeSelect } from 'antd';
import dayjs, { type Dayjs } from 'dayjs';
import { DirectoryUserSelect } from '../../components/UserSelect';
import { fetchAllDirectoryUsers } from '../../api/directory';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { DataState, TimeText } from '../../ui';
import { useApiData, useApiMessage } from '../pageUtils';
import { useAccess, useResource } from '../queries';
import type { ListResponse, AssetNode, TreeAsset, Account, UserGroup } from '../types';
import { buildTree } from './treeUtils';
import { errorText } from '../../i18n/errors';
import type { ApiError } from '../../api/client';

type Props = { open: boolean; nodeId: string; assetId: number | null; onClose: () => void; onDone: () => void };
type Rules = ListResponse<{ enabled: boolean }>;
export function GrantWizardDrawer(props: Props) {
  return <Overlay value={props.open ? props : undefined}>{data => <Wizard {...data} />}</Overlay>;
}

function Wizard({ nodeId, assetId, onClose, onDone }: Props) {
  const { api } = useAuth(),
    { t, locale } = useI18n(),
    { can } = useAccess(),
    msg = useApiMessage();
  const { confirmAudited } = useConfirm();
  const mobile = useMedia('(max-width: 767px)');
  const [step, setStep] = useState(0),
    [group, setGroup] = useState(false),
    [subjects, setSubjects] = useState<string[]>([]);
  const [node, setNode] = useState(nodeId),
    [byNode, setByNode] = useState(assetId == null),
    [assets, setAssets] = useState<number[]>(assetId ? [assetId] : []);
  const [account, setAccount] = useState(''),
    [protocols, setProtocols] = useState<string[]>([]);
  const [days, setDays] = useState(0),
    [expires, setExpires] = useState<Dayjs | null>(null),
    [ticket, setTicket] = useState('');
  const [busy, setBusy] = useState(false),
    [error, setError] = useState<ApiError>();
  const users = useApiData(() => fetchAllDirectoryUsers(api));
  const groups = useResource<ListResponse<UserGroup>>(group && '/api/v1/user-groups/');
  const nodes = useResource<ListResponse<AssetNode>>('/api/v1/asset-nodes/');
  const inventory = useAssetsById<TreeAsset>(assets, true);
  const accounts = useResource<ListResponse<Account>>(
    !byNode && assets.length === 1 && can('accounts:read') && '/api/v1/accounts/'
  );
  const acl = step >= 2 && can('acl:read');
  const methods = useResource<Rules>(acl && '/api/v1/connect-method-acls/');
  const logins = useResource<Rules>(acl && '/api/v1/login-asset-acls/');
  const enabled = groups.data?.items.filter((g) => g.enabled) ?? [];
  const tree = nodes.data?.items ?? [];
  const targets = byNode ? [node] : assets.map(String);
  const count = subjects.length * targets.length * Math.max(1, protocols.length);
  const available = accounts.data?.items.filter((a) => a.asset_id === assets[0] && a.status === 'active') ?? [];
  const valid = [
    subjects.length > 0,
    byNode ? tree.some((n) => !n.is_root && n.id === node) : assets.length > 0,
    days !== -1 || !!expires?.isAfter(dayjs()),
    count > 0 && count <= 200 && (!expires || expires.isAfter(dayjs()))
  ];
  const titles = [
    t('console.grants.stepSubject'),
    t('console.grants.stepScope'),
    t('console.grants.stepPolicy'),
    t('console.grants.stepReview')
  ];
  const chooseDays = (n: number) => {
    setDays(n);
    setExpires(n > 0 ? dayjs().add(n, 'days') : null);
  };
  const scope = byNode
    ? tree.find((n) => n.id === node)?.name
    : assets.map((id) => inventory.data?.find((a) => a.id === id)?.name ?? id).join(', ');
  const subtree = useResource<{ total: number }>(byNode && !!node &&
    '/api/v1/admin/assets/?limit=1&subtree=' + encodeURIComponent(node));
  const submit = async ({ reason }: { reason: string }) => {
    if (!valid.every(Boolean) || busy) return;
    const items = subjects.flatMap((subject_id) =>
      targets.flatMap((resource_id) =>
        (protocols.length ? protocols : ['']).map((protocol) => ({
          subject_id,
          subject_type: group ? 'user_group' : 'user',
          resource_type: byNode ? 'node' : 'asset',
          resource_id,
          account_id: account,
          action: 'connect',
          protocol,
          expires_at: expires?.toISOString() ?? null,
          from_ticket: ticket.trim() || null
        }))
      )
    );
    setBusy(true);
    setError(undefined);
    try {
      const result = await api.post<{ created: number; skipped: number }>('/api/v1/asset-permissions/batch', { items }, reason);
      msg.success(t('console.grants.result', result));
      onDone();
    } catch (e) {
      setError(e as ApiError);
    } finally {
      setBusy(false);
    }
  };
  const query = step === 0 ? (group ? groups : users) : step === 1 ? (byNode ? nodes : inventory) : undefined;
  return (
    <DetailDrawer
      rootClassName="jg-drawer"
      title={t('console.grants.wizardTitle')}
      width={mobile ? '100%' : 680}
      onClose={onClose}
      closable={!busy}
      keyboard={!busy}
      maskClosable={!busy}
      footer={
        <div className="jg-row">
          <Button disabled={busy} onClick={onClose}>
            {t('common.actions.cancel')}
          </Button>
          {step > 0 && (
            <Button
              disabled={busy}
              onClick={() => {
                setStep(step - 1);
                setError(undefined);
              }}
            >
              {t('console.grants.back')}
            </Button>
          )}
          <Button
            type="primary"
            disabled={!valid[step]}
            loading={busy}
            onClick={() => (step < 3 ? setStep(step + 1) : void confirmAudited({ title: t('console.grants.submit'), description: scope, onConfirm: submit }))}
          >
            {t(step === 3 ? 'console.grants.submit' : 'console.grants.next')}
          </Button>
        </div>
      }
    >
      <div className="jg-stack-md">
        <Steps
          size="small"
          className="jg-grant-steps"
          labelPlacement={mobile ? 'horizontal' : 'vertical'}
          responsive={false}
          current={step}
          items={titles.map((title, i) => ({ title: mobile && step !== i ? '' : title }))}
        />
        {error && <DataState variant="error" message={errorText(error, locale)} requestId={error.requestId} />}
        {query?.error && (
          <DataState variant="error" message={query.error} onRetry={query.reload} requestId={query.requestId} />
        )}
        <Form layout="vertical" disabled={busy}>
          {step === 0 && (
            <>
              <Form.Item label={t('console.audit.subject')}>
                <Radio.Group
                  optionType="button"
                  value={group}
                  onChange={(e) => {
                    setGroup(e.target.value);
                    setSubjects([]);
                  }}
                  options={[
                    { value: false, label: t('common.table.user') },
                    { value: true, label: t('console.assets.group') }
                  ]}
                />
              </Form.Item>
              <Form.Item
                htmlFor={group ? 'grant-group' : 'grant-user'}
                label={t(group ? 'console.assets.group' : 'common.table.user')}
                required
              >
                {group ? (
                  <Select
                    id="grant-group"
                    mode="multiple"
                    showSearch
                    optionFilterProp="label"
                    value={subjects}
                    onChange={setSubjects}
                    options={enabled.map((g) => ({ value: g.id, label: g.name + ' (' + g.member_count + ')' }))}
                  />
                ) : (
                  <DirectoryUserSelect
                    id="grant-user"
                    mode="multiple"
                    value={subjects}
                    users={users.data?.items ?? []}
                    loading={users.loading}
                    onChange={(v) => setSubjects([v].flat())}
                  />
                )}
              </Form.Item>
            </>
          )}
          {step === 1 && (
            <>
              <Form.Item label={t('console.grants.stepScope')}>
                <Radio.Group
                  optionType="button"
                  value={byNode}
                  onChange={(e) => {
                    setByNode(e.target.value);
                    setAccount('');
                  }}
                  options={[
                    { value: true, label: t('console.grants.node') },
                    { value: false, label: t('common.table.asset') }
                  ]}
                />
              </Form.Item>
              <Form.Item
                required
                label={t(byNode ? 'console.grants.node' : 'common.table.asset')}
                extra={byNode && t('console.grants.inherit')}
              >
                {byNode ? (
                  <TreeSelect
                    value={node}
                    onChange={setNode}
                    treeDefaultExpandAll
                    fieldNames={{ value: 'key' }}
                    treeData={buildTree(tree).map((n) => ({ ...n, disabled: true }))}
                  />
                ) : (
                  <AssetSelect<number[]> directory mode="multiple"
                    value={assets}
                    onChange={(ids) => {
                      setAssets(ids);
                      setAccount('');
                    }}
                  />
                )}
              </Form.Item>
              <Form.Item label={t('common.table.account')}>
                <Select
                  value={account}
                  onChange={(v) => {
                    setAccount(v);
                    setProtocols([]);
                  }}
                  disabled={byNode || assets.length !== 1}
                  options={[
                    { value: '', label: t('console.grants.all') },
                    ...available.map((a) => ({ label: a.username + ' · ' + a.protocol, value: String(a.id) }))
                  ]}
                />
              </Form.Item>
            </>
          )}
          {step === 2 && (
            <>
              <Form.Item label={t('common.table.protocol')}>
                <Select
                  mode="multiple"
                  placeholder={t('console.grants.allProtocols')}
                  value={protocols}
                  onChange={setProtocols}
                  options={['ssh', 'k8s', 'sftp', 'rdp', 'vnc']
                    .filter((p) => !account || available.some((a) => String(a.id) === account && a.protocol === p))
                    .map((value) => ({ value, label: value.toUpperCase() }))}
                />
              </Form.Item>
              <Form.Item label={t('console.audit.action')}>
                <Select value="connect" options={[{ value: 'connect', label: t('console.grants.action') }]} />
              </Form.Item>
              <Form.Item label={t('console.assets.expires')}>
                <Select
                  value={days}
                  onChange={chooseDays}
                  options={[0, 7, 30, 90, -1].map((value) => ({
                    value,
                    label:
                      value === 0
                        ? t('console.assets.permanent')
                        : value === -1
                          ? t('workflow.drawer.custom')
                          : t('console.grants.days', { count: value })
                  }))}
                />
                {days === -1 && <DatePicker showTime value={expires} onChange={setExpires} />}
              </Form.Item>
              <Form.Item label={t('console.assets.ticket')}>
                <Input maxLength={128} value={ticket} onChange={(e) => setTicket(e.target.value)} />
              </Form.Item>
              {acl && (
                <Alert
                  showIcon
                  message={t('console.grants.acl', {
                    method: methods.data?.items?.filter((m) => m.enabled).length ?? '—',
                    login: logins.data?.items?.filter((m) => m.enabled).length ?? '—'
                  })}
                />
              )}
            </>
          )}
          {step === 3 && (
            <>
              <Descriptions column={1} bordered size="small">
                <Descriptions.Item label={titles[0]}>
                  {subjects
                    .map(
                      (id) =>
                        (group
                          ? enabled.find((g) => g.id === id)?.name
                          : users.data?.items.find((u) => String(u.id) === id)?.username) || id
                    )
                    .join(', ')}
                </Descriptions.Item>
                <Descriptions.Item label={titles[1]}>
                  {scope}{' '}
                  {byNode &&
                    '(' +
                      (subtree.data?.total ?? '—') +
                      ')'}{' '}
                  · {available.find((a) => String(a.id) === account)?.username || t('console.grants.all')}
                </Descriptions.Item>
                <Descriptions.Item label={titles[2]}>
                  {protocols.join(', ') || t('console.grants.allProtocols')} · {t('console.grants.action')} ·{' '}
                  <TimeText value={expires?.toISOString()} emptyText={t('console.assets.permanent')} />
                </Descriptions.Item>
                <Descriptions.Item label={t('console.assets.ticket')}>{ticket || '—'}</Descriptions.Item>
              </Descriptions>
              <Alert
                type={count > 200 ? 'error' : 'info'}
                message={t('console.grants.impactSummary', { count })}
                description={count > 200 && t('console.grants.limit')}
              />
            </>
          )}
        </Form>
      </div>
    </DetailDrawer>
  );
}
