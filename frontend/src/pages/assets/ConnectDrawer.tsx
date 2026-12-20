import { CodeOutlined } from '@ant-design/icons';
import { Alert, Button, Drawer, Form, Input, Radio, Segmented, Select, Tooltip } from 'antd';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import type { ApiError } from '../../api/client';
import { createSessionWithConnectionToken } from '../../api/sessionTokens';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { errorText } from '../../i18n/errors';
import { useMedia } from '../../theme/Preferences';
import { DataState, EntityRef, StatusBadge, TimeText } from '../../ui';
import { CopyId } from '../../ui/CopyId';
import { useResource } from '../queries';
import type { Asset, JitGrant, ListResponse } from '../types';
import { isWiredConnectProtocol, isK8sProtocol, k8sConnectBlockedCopy } from './connectProtocols';

type Candidate = { username: string; account_id: string; protocol: string; verify_status: string };
type Pod = { name: string; containers: string[] };
type Ready = { id: string; expires: string; url?: string };
type Props = { asset: Asset; grant?: JitGrant; onClose: () => void; onRequested?: () => void };

function reviewRequired(e?: Partial<ApiError>) {
  const detail = e?.detail as { code?: string } | undefined;
  return [e?.code, detail?.code, e?.detail].includes('ASSET_LOGIN_REVIEW_REQUIRED');
}

export function ConnectDrawer({ asset, grant: initial, onClose, onRequested }: Props) {
  const { t, locale } = useI18n();
  const { api, user } = useAuth();
  const navigate = useNavigate();
  const mobile = useMedia('(max-width: 767px)');
  const accounts = useResource<{ items: Candidate[] }>('/api/v1/assets/' + asset.id + '/connectable-accounts');
  const grants = useResource<ListResponse<JitGrant>>('/api/v1/workflows/grants/active');
  const protocols = [...new Set([...(asset.connect_protocols ?? []), ...(accounts.data?.items ?? []).map(a => a.protocol)])];
  const [selected, setSelected] = useState(initial?.protocol);
  const protocol = selected ?? protocols.find(isWiredConnectProtocol) ?? protocols[0] ?? '';
  const candidates = accounts.data?.items?.filter(a => a.protocol === protocol) ?? [];
  const [account, setAccount] = useState(initial?.account_id);
  const matching = candidates.find(a => a.username === asset.username) ?? candidates[0];
  const accountId = (account ?? matching?.account_id ?? asset.username).trim() || 'default';
  const [mode, setMode] = useState<'pty' | 'attach'>('pty');
  const [pod, setPod] = useState<string>();
  const [container, setContainer] = useState<string>();
  const [ttl, setTtl] = useState(1800);
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError>();
  const [ready, setReady] = useState<Ready>();
  const [submitted, setSubmitted] = useState<'review' | 'access'>();
  const [draft, setDraft] = useState<string>();
  const k8s = isK8sProtocol(protocol);
  const blocked = k8s && k8sConnectBlockedCopy(asset, t);
  const pods = useResource<{ items: Pod[] }>(k8s && !blocked && !accounts.loading &&
    '/api/v1/assets/' + asset.id + '/k8s/pods?account_id=' + encodeURIComponent(accountId));
  const eligible = grants.data?.items.filter(g => g.status === 'active' && g.subject_id === String(user?.id) && g.asset_id === String(asset.id)
    && g.account_id === accountId && g.protocol === protocol && g.action === 'session.connect'
    && Date.parse(g.expires_at) > Date.now()) ?? [];
  const grant = eligible.find(g => g.id === initial?.id) ?? eligible[0];
  const review = reviewRequired(error) || (k8s && reviewRequired(pods.failure));
  const pending = submitted === 'review' || (submitted === 'access' && !grant);
  const reset = () => {
    setPod(undefined);
    setContainer(undefined);
    setDraft(undefined);
    setSubmitted(undefined);
    setError(undefined);
  };
  const submit = async () => {
    setBusy(true);
    setError(undefined);
    const target = { asset_id: String(asset.id), account_id: accountId, protocol };
    const extras = k8s ? { pod, container, k8s_stream_mode: mode } : {};
    try {
      if (review || !grant) {
        const body = { ...target, reason: reason.trim(), requested_ttl_seconds: ttl, metadata: extras };
        if (review) {
          await api.post('/api/v1/workflows/asset-login-reviews', { ...body, action: 'asset_login.review' });
        } else {
          const id = draft ?? (await api.post<{ id: string }>('/api/v1/workflows/requests',
            { ...body, action: 'session.connect' })).id;
          setDraft(id);
          await api.post('/api/v1/workflows/requests/' + id + '/submit');
        }
        setSubmitted(review ? 'review' : 'access');
        setDraft(undefined);
        if (!review) grants.reload();
        onRequested?.();
      } else if (['rdp', 'vnc'].includes(protocol)) {
        const lease = await api.post<{ lease_id: string; expires_at: string }>('/api/v1/sessions/graphical-token',
          { ...target, jit_grant_id: grant.id });
        setReady({ id: lease.lease_id, expires: lease.expires_at });
      } else {
        const session = await createSessionWithConnectionToken(api, grant, extras);
        setReady({ id: session.id, url: session.connection_url, expires: grant.expires_at });
      }
    } catch (e) { setError(e as ApiError); }
    finally { setBusy(false); }
  };
  const disabled = !asset.is_active || !isWiredConnectProtocol(protocol) || accounts.loading || grants.loading ||
    !!grants.error || !!blocked || (!review && k8s && (!pod || pods.loading || !!pods.error)) ||
    ((review || !grant) && !reason.trim());
  return <Drawer open destroyOnHidden width={mobile ? '100%' : 480} title={t('workspace.connect.title')}
    keyboard={!busy} maskClosable={!busy} closable={!busy} onClose={onClose}
    footer={<div className="jg-w2-footer">
      <Button onClick={onClose} disabled={busy}>{t(ready || pending ? 'common.actions.dismiss' : 'common.actions.cancel')}</Button>
      {ready ? user?.menu_permissions?.includes('sessions') && <Button type="primary" onClick={() => navigate('/workspace/sessions')}>
        {t('workspace.connect.goSessions')}</Button> : pending ?
        user?.menu_permissions?.includes('workflows') && <Button type="primary" onClick={() => navigate('/workspace/requests')}>{t('nav.menu.requests')}</Button> :
        <Button loading={busy} type="primary" disabled={disabled} onClick={() => void submit()}>
          {t(review ? 'workspace.assets.review' : grant ? 'workspace.connect.startSession' : 'workspace.connect.submitRequest')}</Button>}
    </div>}>
    <div className="jg-stack-md">
      <div className="jg-row"><EntityRef kind="asset" id={asset.id} name={asset.name} meta={asset.address + ':' + asset.port} />
        <StatusBadge domain="account" status={asset.is_active} /></div>
      {error && !review && <DataState variant="error" message={errorText(error, locale)} requestId={error.requestId} />}
      {!protocol && !accounts.loading && <Alert type="warning" message={t('workspace.assets.blocked')} />}
      {ready ? <>
        <Alert showIcon type="success" message={t('workspace.connect.sessionReady')}
          description={<>{t('workspace.connect.expires')} <TimeText value={ready.expires} /></>} />
        <section className="jg-w2-result jg-mono">
          <strong>{t(ready.url ? 'common.table.sessionId' : 'workspace.connect.lease')}</strong>
          <div>{ready.id}<CopyId id={ready.id} /></div>
          {ready.url && <><strong>{t('workspace.connect.url')}</strong><div>{ready.url}<CopyId id={ready.url} /></div></>}
        </section>
        <Tooltip title={t('workspace.connect.webTerminalComing')}><span tabIndex={0}>
          <Button disabled icon={<CodeOutlined aria-hidden />}>{t('workspace.connect.openWebTerminal')}</Button>
        </span></Tooltip>
      </> : pending ? <>
        <Alert type="success" message={t('workspace.requests.submitted')} />
        {grants.error && <DataState variant="error" message={grants.error} requestId={grants.requestId} />}
        {submitted === 'access' && <Button loading={grants.loading} onClick={grants.reload}>{t('common.actions.refresh')}</Button>}
      </> :
        <Form layout="vertical" disabled={busy || !!draft}>
          <Form.Item label={t('workspace.connect.protocol')}>
            <Radio.Group optionType="button" value={protocol} onChange={e => {
              setSelected(e.target.value); setAccount(undefined); reset();
            }}>
              {protocols.map(p => <Tooltip key={p} title={!isWiredConnectProtocol(p) && t('workspace.assets.unsupported')}>
                <Radio.Button disabled={!isWiredConnectProtocol(p)} value={p}>{p.toUpperCase()}</Radio.Button></Tooltip>)}
            </Radio.Group>
          </Form.Item>
          <Form.Item label={t('workspace.connect.account')} htmlFor="connect-account"
            extra={!candidates.length && t('workspace.connect.accountFallbackHint')}>
            {candidates.length ? <Select id="connect-account" value={accountId} onChange={v => { setAccount(v); reset(); }}
              options={candidates.map(a => ({ value: a.account_id, label: <>{a.username} · {a.protocol} · <StatusBadge domain="verify" status={a.verify_status} /></> }))} />
              : <Input id="connect-account" readOnly={k8s} value={account ?? accountId}
                onChange={e => { setAccount(e.target.value); reset(); }} />}
          </Form.Item>
          {accounts.error && accounts.failure?.status !== 403 && <DataState variant="error" message={accounts.error}
            requestId={accounts.requestId} onRetry={accounts.reload} />}
          {blocked && <Alert type="error" message={blocked} />}
          {k8s && !blocked && <>
            <Form.Item label={t('common.table.method')} htmlFor="k8s-connect-mode">
              <Radio.Group id="k8s-connect-mode" aria-label={t('common.table.method')} value={mode}
                onChange={e => setMode(e.target.value)} optionType="button"
                options={[{ label: t('workspace.assets.terminal'), value: 'pty' }, { label: t('workspace.assets.attach'), value: 'attach' }]} />
            </Form.Item>
            <Form.Item label={t('workspace.assets.namespace')} htmlFor="k8s-ns"><Input id="k8s-ns" readOnly value={asset.namespace} /></Form.Item>
            <Form.Item label={t('workspace.assets.podLabel')} required htmlFor="k8s-pod"><Select id="k8s-pod" value={pod} loading={pods.loading}
              placeholder={t('workspace.assets.pod')} notFoundContent={t('workspace.assets.noPods')}
              onChange={v => { setPod(v); setContainer(undefined); }}
              options={pods.data?.items.map(p => ({ value: p.name }))} /></Form.Item>
            <Form.Item label={t('workspace.assets.container')} htmlFor="k8s-container">
              <Select id="k8s-container" allowClear value={container} placeholder={t('workspace.assets.defaultContainer')}
                onChange={setContainer} options={pods.data?.items.find(p => p.name === pod)?.containers.map(value => ({ value }))} />
            </Form.Item>
            {pods.error && !review && <DataState variant="error" message={pods.error} requestId={pods.requestId} onRetry={pods.reload} />}
          </>}
          {grants.error ? <DataState variant="error" message={grants.error} requestId={grants.requestId} onRetry={grants.reload} />
            : grants.loading ? <DataState variant="loading" rows={2} /> : grant && !review ? <>
              <div className="jg-w2-allowed"><StatusBadge domain="grant" status="active" /> {t('workspace.connect.expires')}{' '}
                <TimeText value={grant.expires_at} /> · <TimeText value={grant.expires_at} mode="relative" /></div>
              <Form.Item label={t('workspace.connect.noteLabel')} extra={t('workspace.connect.noteLocalHint')} htmlFor="session-note">
                <Input.TextArea id="session-note" rows={2} maxLength={200} /></Form.Item>
            </> : <section className="jg-w2-request">
              <strong>{t(review ? 'workspace.connect.review' : 'workspace.connect.grantRequired')}</strong>
              {!review && <Form.Item label={t('workspace.connect.duration')}>
                <Segmented name="connect-duration" value={ttl} onChange={setTtl} options={[{ value: 1800, label: t('workspace.connect.ttl30m') },
                  { value: 7200, label: t('workspace.connect.ttl2h') }, { value: 28800, label: t('workspace.connect.ttl8h') }]} />
              </Form.Item>}
              <Form.Item required label={t('workspace.connect.reason')} htmlFor="access-reason">
                <Input.TextArea id="access-reason" value={reason} maxLength={500} rows={3} onChange={e => setReason(e.target.value)} />
              </Form.Item>
            </section>}
        </Form>}
    </div>
  </Drawer>;
}
