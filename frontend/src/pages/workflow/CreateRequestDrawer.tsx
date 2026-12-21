import { DetailDrawer } from '../../ui/Overlay';
import { useState } from 'react';
import { Button, Form, Input, InputNumber, Radio, Select } from 'antd';
import { useMedia } from '../../theme/Preferences';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { DataState } from '../../ui';
import { useResource } from '../queries';
import type { Asset } from '../types';
import type { ApiError } from '../../api/client';
import { errorText } from '../../i18n/errors';
import { isWiredConnectProtocol } from '../assets/connectProtocols';

type Seed = {
  assetId?: string;
  accountId?: string;
  protocol?: string;
  pod?: string;
  container?: string;
  k8sStreamMode?: string;
};
export function CreateRequestDrawer({
  assets,
  seed,
  close,
  done
}: {
  assets: Asset[];
  seed?: Seed;
  close: () => void;
  done: () => void;
}) {
  const { t, locale } = useI18n(),
    { api } = useAuth(),
    mobile = useMedia('(max-width: 767px)');
  const [assetId, pick] = useState(seed?.assetId && String(seed.assetId));
  const [protocol, setProto] = useState(seed?.protocol),
    [account, setAccount] = useState(seed?.accountId);
  const [preset, setPreset] = useState(30),
    [minutes, setMinutes] = useState<number | null>(30),
    [reason, setReason] = useState('');
  const [draft, setDraft] = useState(''),
    [busy, setBusy] = useState(false),
    [failure, setFailure] = useState<ApiError>();
  const target = assets.find((a) => String(a.id) === assetId);
  const candidates = useResource<{
    items: { username: string; account_id: string; protocol: string; verify_status: string }[];
  }>(!!assetId && '/api/v1/assets/' + assetId + '/connectable-accounts');
  const methods = (target?.connect_protocols ?? [seed?.protocol || 'ssh']).filter(isWiredConnectProtocol);
  const method = protocol || methods[0];
  const accounts = candidates.loading ? [] : (candidates.data?.items?.filter((a) => a.protocol === method) ?? []);
  const login = account ?? accounts[0]?.account_id ?? (target?.username || 'default');
  const ttl = preset || minutes;
  async function submit() {
    if (!ttl || !assetId) return;
    setBusy(true);
    setFailure(undefined);
    try {
      const path = '/api/v1/workflows/requests';
      const metadata =
        assetId === String(seed?.assetId) && method === seed?.protocol
          ? { pod: seed?.pod, container: seed?.container, k8s_stream_mode: seed?.k8sStreamMode }
          : {};
      const id =
        draft ||
        (
          await api.post<{ id: string }>(path, {
            asset_id: assetId,
            account_id: login.trim(),
            protocol: method,
            action: 'session.connect',
            requested_ttl_seconds: ttl * 60,
            reason: reason.trim(),
            metadata
          })
        ).id;
      setDraft(id);
      await api.post(path + '/' + id + '/submit');
      done();
    } catch (e) {
      setFailure(e as ApiError);
    } finally {
      setBusy(false);
    }
  }
  return (
    <DetailDrawer
      rootClassName="jg-drawer"
      width={mobile ? '100%' : 520}
      title={t('workflow.drawer.createTitle')}
      onClose={close}
      keyboard={!busy}
      closable={!busy}
      maskClosable={!busy}
      footer={
        <div className="jg-row">
          <Button disabled={busy} onClick={close}>
            {t('common.actions.cancel')}
          </Button>
          <Button
            type="primary"
            loading={busy}
            disabled={
              !draft &&
              (!assetId || !login.trim() || !method || !reason.trim() || !ttl || ttl < 1 || ttl > 1440 || candidates.loading)
            }
            onClick={() => void submit()}
          >
            {t(draft ? 'common.actions.retry' : 'workspace.requests.submit')}
          </Button>
        </div>
      }
    >
      {failure && <DataState variant="error" message={errorText(failure, locale)} requestId={failure.requestId} />}
      <Form layout="vertical" disabled={busy || !!draft}>
        <Form.Item required label={t('common.table.asset')}>
          <Select
            aria-label={t('common.table.asset')}
            showSearch
            optionFilterProp="label"
            value={assetId}
            onChange={(id) => {
              pick(id);
              setProto(undefined);
              setAccount(undefined);
            }}
            options={assets.map((a) => ({ label: a.name + ' · ' + a.address + ':' + a.port, value: String(a.id) }))}
          />
        </Form.Item>
        <Form.Item label={t('common.table.protocol')} required>
          <Radio.Group
            optionType="button"
            value={method}
            options={methods.map((value) => ({ value, label: value.toUpperCase() }))}
            onChange={(e) => {
              setProto(e.target.value);
              setAccount(undefined);
            }}
          />
        </Form.Item>
        <Form.Item required htmlFor="request-account" label={t('common.table.account')}>
          {accounts.length ? (
            <Select
              id="request-account"
              value={login}
              onChange={setAccount}
              options={accounts.map((a) => ({
                value: a.account_id,
                label: a.username + ' · ' + a.protocol + ' · ' + a.verify_status
              }))}
            />
          ) : (
            <Input id="request-account" value={login} onChange={(e) => setAccount(e.target.value)} />
          )}
        </Form.Item>
        <Form.Item label={t('workflow.drawer.duration')}>
          <Radio.Group
            optionType="button"
            value={preset}
            onChange={(e) => setPreset(e.target.value)}
            options={[30, 120, 480, 0].map((value, i) => ({
              value,
              label: t(
                (
                  [
                    'workspace.connect.ttl30m',
                    'workspace.connect.ttl2h',
                    'workspace.connect.ttl8h',
                    'workflow.drawer.custom'
                  ] as const
                )[i]
              )
            }))}
          />
          {!preset && (
            <InputNumber
              aria-label={t('workflow.drawer.ttl')}
              min={1}
              max={1440}
              precision={0}
              value={minutes}
              onChange={setMinutes}
            />
          )}
        </Form.Item>
        <Form.Item required label={t('workspace.requests.accessReason')}>
          <Input.TextArea
            rows={4}
            maxLength={500}
            showCount
            placeholder={t('workflow.drawer.reason')}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
          />
        </Form.Item>
      </Form>
    </DetailDrawer>
  );
}
