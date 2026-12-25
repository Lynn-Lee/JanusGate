import { ShareModal } from '../../ui/Overlay';
import { useState } from 'react';
import { Button, Input, Alert, Form } from 'antd';
import { useNavigate } from 'react-router-dom';
import { UserSelect } from '../../components/UserSelect';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { CopyId } from '../../ui/CopyId';
import { DataTable, StatusBadge, TimeText } from '../../ui';
import { useConfirm } from '../../hooks/useConfirm';
import { ShareLink, ShareOptions } from '../connect/ShareFields';
import { joins, type Join } from '../connect/invitation';
import { useApiMessage } from '../pageUtils';
import { tableState, useResource } from '../queries';
import type { ListResponse, SessionJoinRecord, SessionShare } from '../types';

const base = '/api/v1/session-sharing/';
export function ShareDialog({ sessionId, close }: { sessionId?: string; close: () => void }) {
  const { t } = useI18n(),
    { api } = useAuth(),
    msg = useApiMessage();
  const navigate = useNavigate();
  const [person, setPerson] = useState<string>();
  const [share, setShare] = useState<SessionShare>();
  const [duration, setDuration] = useState(900);
  const [permission, setPermission] = useState<'readonly' | 'interactive'>('readonly');
  const capability = useResource<{ live_observation: boolean; interactive: boolean }>(
    !!sessionId && base + 'sessions/' + sessionId + '/capability');
  const graphical = capability.data?.live_observation === false;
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
            expires_in_seconds: duration,
            permission
          })
        );
        msg.success(t('workspace.sessions.shareCreated'));
      } else {
        const shareId = id.trim();
        const join = await api.post<Join>(base + 'shares/' + encodeURIComponent(shareId) + '/join', {
          share_token: token.trim()
        });
        joins.set(shareId, Promise.resolve(join));
        navigate('/connect/' + encodeURIComponent(join.session_id) + '?mode=share&shareId=' + encodeURIComponent(shareId));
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
      okButtonProps={{ disabled: sessionId ? !person || graphical : !id.trim() || !token.trim() }}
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
            <ShareLink share={share} />
          </>
        ) : sessionId ? (
          <>
            {graphical && <Alert type="info" message={t('connect.fallback.rdpObserveFallback')} />}
            <Form.Item label={t('common.table.user')} extra={t('workspace.sessions.shareHint')}>
              <UserSelect onChange={(v) => setPerson(String(v))} />
            </Form.Item>
            <ShareOptions duration={duration} onDuration={setDuration} permission={permission}
              onPermission={setPermission} interactive={!!capability.data?.interactive} />
          </>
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

export function Sharing({ sid }: { sid: string }) {
  const { t } = useI18n(),
    { api } = useAuth(),
    { confirmAudited } = useConfirm();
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
                    void confirmAudited({
                      title: t('common.actions.revoke'),
                      description: r.share_id,
                      onConfirm: async ({ reason }) => {
                        await api.post(base + 'shares/' + r.share_id + '/revoke', undefined, reason);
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
