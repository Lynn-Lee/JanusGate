import { ShareModal } from '../../ui/Overlay';
import { useEffect, useState } from 'react';
import { Button, Input, Alert, Form } from 'antd';
import { useNavigate } from 'react-router-dom';
import { UserSelect } from '../../components/UserSelect';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { CopyId } from '../../ui/CopyId';
import { DataTable, StatusBadge, TimeText } from '../../ui';
import { useConfirm } from '../../hooks/useConfirm';
import { socketUrl } from '../connect/transport';
import { useApiMessage } from '../pageUtils';
import { tableState, useResource } from '../queries';
import type { ListResponse, SessionJoinRecord, SessionObservationEvent, SessionShare } from '../types';

const base = '/api/v1/session-sharing/';
let invitation: { join: SessionJoinRecord; token: string } | undefined;
export function ShareDialog({ sessionId, close }: { sessionId?: string; close: () => void }) {
  const { t } = useI18n(),
    { api } = useAuth(),
    msg = useApiMessage();
  const navigate = useNavigate();
  const [person, setPerson] = useState<string>();
  const [share, setShare] = useState<SessionShare>();
  const [id, setId] = useState(''),
    [token, setToken] = useState(''),
    [busy, setBusy] = useState(false);
  const submit = async () => {
    setBusy(true);
    try {
      if (sessionId) {
        setShare(
          await api.post<SessionShare>(base + 'sessions/' + sessionId + '/shares', {
            participant_user_id: Number(person),
            expires_in_seconds: 300
          })
        );
        msg.success(t('workspace.sessions.shareCreated'));
      } else {
        const join = await api.post<SessionJoinRecord>(base + 'shares/' + encodeURIComponent(id.trim()) + '/join', {
          share_token: token.trim()
        });
        invitation = { join, token: token.trim() };
        navigate('/sessions/' + join.session_id + '?space=workspace&joinId=' + join.join_id);
      }
    } catch (e) {
      msg.error(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <ShareModal
      title={t(sessionId ? 'workspace.sessions.createShare' : 'sessions.actions.joinShared')}
      onCancel={close}
      confirmLoading={busy}
      okText={t(share ? 'common.actions.dismiss' : sessionId ? 'workspace.sessions.share' : 'workspace.sessions.join')}
      okButtonProps={{ disabled: sessionId ? !person : !id.trim() || !token.trim() }}
      onOk={share ? close : submit}
    >
      <Form layout="vertical">
        {share ? (
          <>
            <Alert type="warning" message={t('workspace.sessions.sendToken')} />
            <p>
              {share.share_id}
              <CopyId id={share.share_id} />
            </p>
            <code>{share.share_token}</code>
          </>
        ) : sessionId ? (
          <Form.Item label={t('common.table.user')} extra={t('workspace.sessions.shareHint')}>
            <UserSelect onChange={(v) => setPerson(String(v))} />
          </Form.Item>
        ) : (
          <>
            <Input placeholder={t('workspace.sessions.shareId')} value={id} onChange={(e) => setId(e.target.value)} />
            <Input.Password
              placeholder={t('workspace.sessions.token')}
              value={token}
              onChange={(e) => setToken(e.target.value)}
            />
          </>
        )}
      </Form>
    </ShareModal>
  );
}

export function Observation({ joinId, sid }: { joinId: string; sid: string }) {
  const { t } = useI18n(),
    { api } = useAuth(),
    navigate = useNavigate(),
    msg = useApiMessage();
  const [events, setEvents] = useState<SessionObservationEvent[]>([]);
  const [status, setStatus] = useState('');
  const [draft, setDraft] = useState('');
  const [token, setToken] = useState(() =>
    invitation?.join.join_id === joinId && invitation.join.session_id === sid ? invitation.token : ''
  );
  const path = base + 'joins/' + encodeURIComponent(joinId);
  useEffect(() => {
    invitation = undefined;
    if (!token) return;
    setStatus('connecting');
    const socket = new WebSocket(socketUrl(path + '/ws', token, 'share_token'));
    socket.onopen = () => setStatus('active');
    socket.onclose = (e) => {
      setStatus([4409, 4410].includes(e.code) ? 'closed' : 'failed');
      setToken('');
    };
    socket.onmessage = (e) => {
      try {
        const event = JSON.parse(e.data);
        if (event.type === 'session.command') setEvents((items) => [...items.slice(-49), event]);
      } catch {
        setStatus('failed');
      }
    };
    return () => {
      socket.onopen = socket.onmessage = socket.onclose = null;
      socket.close();
    };
  }, [path, token]);
  return (
    <div className="jg-page">
      {token && <Alert type="info" message={t('workspace.sessions.waiting')} />}
      {status && <StatusBadge domain="session" status={status} />}
      {!token && status !== 'closed' && (
        <Form
          layout="inline"
          onFinish={() => {
            setToken(draft.trim());
            setDraft('');
          }}
        >
          <Form.Item label={t('workspace.sessions.token')}>
            <Input.Password
              aria-label={t('workspace.sessions.token')}
              autoComplete="off"
              value={draft}
              maxLength={512}
              onChange={(e) => setDraft(e.target.value)}
            />
          </Form.Item>
          <Button type="primary" htmlType="submit" disabled={!draft.trim()}>
            {t('workspace.sessions.join')}
          </Button>
        </Form>
      )}
      <pre className="jg-preview">{events.map((e) => e.command + '\n' + e.output_excerpt).join('\n')}</pre>
      <Button
        onClick={() =>
          void api
            .post(path + '/leave')
            .then(() => navigate('/workspace/sessions'))
            .catch(msg.error)
        }
      >
        {t('workspace.sessions.leave')}
      </Button>
    </div>
  );
}

export function Sharing({ sid }: { sid: string }) {
  const { t } = useI18n(),
    { api } = useAuth(),
    { confirmLocal } = useConfirm();
  const shares = useResource<ListResponse<SessionShare>>(base + 'sessions/' + sid + '/shares');
  const joins = useResource<ListResponse<SessionJoinRecord>>(base + 'sessions/' + sid + '/joins');
  return (
    <div className="jg-stack-md">
      <DataTable
        rowKey="share_id"
        {...tableState(shares)}
        dataSource={shares.data?.items ?? []}
        columns={[
          { title: t('workspace.sessions.shareId'), dataIndex: 'share_id' },
          { title: t('common.table.user'), dataIndex: 'participant_user_id' },
          { title: t('console.assets.expires'), render: (_, r) => <TimeText value={r.expires_at} /> },
          {
            title: t('common.table.action'),
            render: (_, r) =>
              r.status === 'active' ? (
                <Button
                  danger
                  onClick={() =>
                    void confirmLocal({
                      title: t('common.actions.revoke'),
                      description: r.share_id,
                      onConfirm: async () => {
                        await api.post(base + 'shares/' + r.share_id + '/revoke');
                        shares.reload();
                        joins.reload();
                      }
                    })
                  }
                >
                  {t('common.actions.revoke')}
                </Button>
              ) : (
                <StatusBadge domain="session" status={r.status} />
              )
          }
        ]}
      />
      <DataTable
        rowKey="join_id"
        {...tableState(joins)}
        dataSource={joins.data?.items ?? []}
        columns={[
          { title: t('common.table.user'), dataIndex: 'participant_user_id' },
          { title: t('common.table.status'), render: (_, r) => <StatusBadge domain="session" status={r.status} /> },
          { title: t('common.table.startedAt'), render: (_, r) => <TimeText value={r.joined_at} /> },
          { title: t('workspace.sessions.closedAt'), render: (_, r) => <TimeText value={r.left_at} /> }
        ]}
      />
    </div>
  );
}
