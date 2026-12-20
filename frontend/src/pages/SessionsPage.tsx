import { OnlineSessionTable } from './OnlineSessionTable';
import { useLocation, useNavigate } from 'react-router-dom';
import { useConfirm } from '../hooks/useConfirm';
import { useMedia } from '../theme/Preferences';
import { useI18n, type TranslationKey } from '../i18n';
import { DataTable, EntityRef, PageHeader, RowActions, StatusBadge, TimeText } from '../ui';
import { Alert, Button, Card, Input, InputNumber, Modal, Space, Table, Tag, Typography } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { GraphicalReplayView } from '../components/GraphicalReplayView';
import { ErrorState } from '../components/StatusView';
import { useApiData, useApiMessage } from './pageUtils';
import type {
  ListResponse,
  OnlineSessionListResponse,
  SessionCommandEvent,
  SessionJoinRecord,
  SessionObservationEvent,
  SessionRecord,
  SessionShare
} from './types';


function k8sModeFromConnectionUrl(url: string | undefined): string | null {
  if (!url) return null;
  try {
    const parsed = new URL(url);
    return parsed.searchParams.get('k8s_mode');
  } catch {
    const match = /[?&]k8s_mode=([^&]+)/.exec(url);
    return match ? decodeURIComponent(match[1]) : null;
  }
}

export function SessionsPage() {
  const { t } = useI18n();
  const monitor = useLocation().pathname === '/console/sessions';
  return (
    <section className="jg-page">
      <PageHeader title={t(monitor ? 'nav.menu.monitor' : 'nav.menu.sessions')}
        subtitle={t(monitor ? 'console.audit.pam' : 'workspace.sessions.subtitle')} />
      {monitor ? <OnlineSessions /> : <PersonalSessions />}
    </section>
  );
}

function OnlineSessions() {
  const { api } = useAuth();
  const sessions = useApiData(() => api.get<OnlineSessionListResponse>('/api/v1/audits/online-sessions'));
  return <Card><OnlineSessionTable source={sessions} /></Card>;
}

function PersonalSessions() {
  const { api, user } = useAuth();
  const { confirm } = useConfirm();
  const { t } = useI18n();
  const mobile = useMedia('(max-width: 767px)');
  const navigate = useNavigate();
  const sessions = useApiData(() => api.get<ListResponse<SessionRecord>>('/api/v1/sessions/'), []);
  const [recordingIdInput, setRecordingIdInput] = useState<number | null>(null);
  const [activeRecordingId, setActiveRecordingId] = useState<number | null>(null);
  const [replayRecordingId, setReplayRecordingId] = useState<number | null>(null);
  const [replayableBySession, setReplayableBySession] = useState<Record<string, number>>({});
  const [shareSession, setShareSession] = useState<SessionRecord | null>(null);
  const [participantUserId, setParticipantUserId] = useState<number | null>(null);
  const [shareToken, setShareToken] = useState('');
  const [shareLoading, setShareLoading] = useState(false);
  const [joinShareId, setJoinShareId] = useState('');
  const [joinToken, setJoinToken] = useState('');
  const [joinLoading, setJoinLoading] = useState(false);
  const [joinRecord, setJoinRecord] = useState<SessionJoinRecord | null>(null);
  const [observationEvents, setObservationEvents] = useState<SessionObservationEvent[]>([]);
  const [observationStatus, setObservationStatus] = useState<TranslationKey>('workspace.sessions.offline');
  const observationSocket = useRef<WebSocket | null>(null);
  const msg = useApiMessage();
  const timeline = useApiData(
    () =>
      activeRecordingId
        ? api.get<ListResponse<SessionCommandEvent>>(`/api/v1/session-recordings/${activeRecordingId}/commands`)
        : Promise.resolve({ items: [], total: 0 }),
    [activeRecordingId]
  );

  const closeSession = (session: SessionRecord) => confirm({
    title: t('common.actions.close'), description: t('workspace.sessions.closeImpact'),
    severity: 'danger', reasonMode: 'required', impacts: [session.id, session.asset_id, session.account_id],
    okText: t('common.actions.close'),
    onConfirm: async ({ reason }) => {
      await api.post<SessionRecord>(`/api/v1/sessions/${session.id}/close`, { reason });
      sessions.reload();
      msg.success(t('workspace.sessions.closed'));
    }
  });

  const createShare = async () => {
    if (!shareSession || !participantUserId) return;
    setShareLoading(true);
    try {
      const created = await api.post<SessionShare>(
        `/api/v1/session-sharing/sessions/${shareSession.id}/shares`,
        { participant_user_id: participantUserId, expires_in_seconds: 300 }
      );
      setShareToken(created.share_token ?? '');
      msg.success(t('workspace.sessions.shareCreated'));
    } catch (err) {
      msg.error(err);
    } finally {
      setShareLoading(false);
    }
  };

  const joinSharedSession = async () => {
    if (!joinShareId.trim() || !joinToken.trim()) return;
    setJoinLoading(true);
    try {
      const joined = await api.post<SessionJoinRecord>(
        `/api/v1/session-sharing/shares/${joinShareId.trim()}/join`,
        { share_token: joinToken.trim() }
      );
      setJoinRecord(joined);
      setObservationEvents([]);
      setObservationStatus('status.session.connecting');
      if (typeof WebSocket !== 'undefined') {
        const apiBase = import.meta.env.VITE_API_BASE_URL || window.location.origin;
        const websocketBase = apiBase.replace(/^http/, 'ws').replace(/\/$/, '');
        const socket = new WebSocket(
          `${websocketBase}/api/v1/session-sharing/joins/${joined.join_id}/ws?share_token=${encodeURIComponent(joinToken.trim())}`
        );
        socket.onopen = () => setObservationStatus('workspace.sessions.connected');
        socket.onclose = () => setObservationStatus('workspace.sessions.disconnected');
        socket.onerror = () => setObservationStatus('status.session.failed');
        socket.onmessage = (event) => {
          try {
            const payload = JSON.parse(event.data) as SessionObservationEvent;
            if (payload.type === 'session.command') {
              setObservationEvents((items) => [...items.slice(-49), payload]);
            }
          } catch {
            setObservationStatus('workspace.sessions.badEvent');
          }
        };
        observationSocket.current = socket;
      } else {
        setObservationStatus('workspace.sessions.noSocket');
      }
      msg.success(t('workspace.sessions.joined'));
    } catch (err) {
      msg.error(err);
    } finally {
      setJoinLoading(false);
    }
  };

  const leaveSharedSession = async () => {
    if (!joinRecord) return;
    try {
      const left = await api.post<SessionJoinRecord>(
        `/api/v1/session-sharing/joins/${joinRecord.join_id}/leave`
      );
      observationSocket.current?.close();
      observationSocket.current = null;
      setJoinRecord(left);
      msg.success(t('workspace.sessions.left'));
    } catch (err) {
      msg.error(err);
    }
  };

  useEffect(() => () => observationSocket.current?.close(), []);

  const sessionIdsKey = (sessions.data?.items ?? []).map((item) => item.id).join(',');

  useEffect(() => {
    if (!sessionIdsKey) {
      setReplayableBySession({});
      return;
    }
    let cancelled = false;
    void api
      .get<{ items: Record<string, number> }>(
        `/api/v1/session-recordings/graphical-replayable?session_ids=${encodeURIComponent(sessionIdsKey)}`
      )
      .then((payload) => {
        if (!cancelled) setReplayableBySession(payload.items ?? {});
      })
      .catch(() => {
        if (!cancelled) setReplayableBySession({});
      });
    return () => {
      cancelled = true;
    };
  }, [api, sessionIdsKey]);




  return (
    <>
      <Card>
        {(sessions.data?.items ?? []).some(
          (item) => item.status === 'active' && k8sModeFromConnectionUrl(item.connection_url) === 'attach'
        ) ? (
          <Alert
            type="info"
            showIcon
            message={t('workspace.sessions.attached')}
            style={{ marginBottom: 16 }}
          />
        ) : null}
        <DataTable
          className="jg-sessions" tableLayout="fixed" scroll={{ x: 1100 }}
          rowKey="id" error={sessions.error} errorRequestId={sessions.requestId} onRefresh={sessions.reload}
          loading={sessions.loading}
          dataSource={(sessions.data?.items ?? []).map((item) => ({
            ...item,
            graphical_recording_id: replayableBySession[item.id]
          }))}
          empty={{ title: t('workspace.sessions.empty'), description: t('workspace.sessions.hint'),
            action: user?.menu_permissions?.includes('workflows') &&
              <Button type="primary" onClick={() => navigate('/workspace/requests')}>{t('nav.menu.requests')}</Button> }}
          columns={[
            { title: t('common.table.sessionId'), dataIndex: 'id', width: 122, render: id => <EntityRef kind="session" id={id} /> },
            { title: t('common.table.asset'), dataIndex: 'asset_id', ellipsis: true },
            { title: t('common.table.account'), dataIndex: 'account_id', ellipsis: true },
            { title: t('common.table.protocol'), dataIndex: 'protocol', width: 86 },
            { title: t('workspace.requests.grant'), dataIndex: 'jit_grant_id', width: 122, render: id => <EntityRef kind="grant" id={id} /> },
            { title: t('common.table.status'), dataIndex: 'status', width: 112, render: (status: string) => <StatusBadge domain="session" status={status} /> },
            { title: t('common.table.startedAt'), dataIndex: 'created_at', width: 150, render: value => <TimeText value={value} /> },
            { title: t('workspace.sessions.closedAt'), dataIndex: 'closed_at', width: 150, render: value => <TimeText value={value} /> },
            {
              title: t('common.table.action'), className: 'jg-session-actions', width: 222, fixed: mobile ? false : 'right',
              render: (_: unknown, record: SessionRecord) => (
                <RowActions actions={[
                  { label: t('common.actions.close'), danger: true, disabled: record.status !== 'active', onClick: () => void closeSession(record) },
                  { label: t('workspace.sessions.share'), disabled: record.status !== 'active', onClick: () => {
                    setShareSession(record); setParticipantUserId(null); setShareToken('');
                  } },
                  ...(record.graphical_recording_id ? [{ label: t('workspace.sessions.replay'), onClick: () => setReplayRecordingId(record.graphical_recording_id ?? null) }] : []),
                  ...(user?.menu_permissions?.includes('audits') ? [{
                    label: t('workspace.sessions.audit'), onClick: () => navigate('/console/audits?q=' + encodeURIComponent(record.id))
                  }] : [])
                ]} />
              )
            }
          ]}
        />
      </Card>

      <Card title={t('workspace.sessions.observe')}>
        <Space wrap>
          <Input aria-label={t('workspace.sessions.shareId')} placeholder={t('workspace.sessions.shareId')} value={joinShareId} onChange={(event) => setJoinShareId(event.target.value)} />
          <Input.Password aria-label={t('workspace.sessions.token')} placeholder={t('workspace.sessions.oneTime')} value={joinToken} onChange={(event) => setJoinToken(event.target.value)} />
          <Button type="primary" loading={joinLoading} disabled={!joinShareId.trim() || !joinToken.trim()} onClick={() => void joinSharedSession()}>{t('workspace.sessions.join')}</Button>
          {joinRecord ? <StatusBadge domain="session" status={joinRecord.status} /> : null}
          {joinRecord?.status === 'active' ? <Button onClick={() => void leaveSharedSession()}>{t('workspace.sessions.leave')}</Button> : null}
        </Space>
        {joinRecord?.status === 'active' ? (
          <>
            <Typography.Text type="secondary">{t('workspace.sessions.live', { status: t(observationStatus) })}</Typography.Text>
            <Table
              style={{ marginTop: 12 }}
              rowKey={(record) => `${record.session_id}-${record.sequence ?? record.type}-${record.occurred_at ?? ''}`}
              size="small"
              scroll={{ x: 'max-content' }}
              pagination={false}
              dataSource={observationEvents}
              locale={{ emptyText: t('workspace.sessions.waiting') }}
              columns={[
                { title: t('workspace.sessions.seq'), dataIndex: 'sequence', width: 80 },
                { title: t('common.table.command'), dataIndex: 'command', width: 200, ellipsis: true },
                { title: t('workspace.sessions.output'), dataIndex: 'output_excerpt', width: 240, ellipsis: true },
                { title: t('workspace.sessions.exit'), dataIndex: 'exit_code', render: (value: number | null | undefined) => value ?? '-' }
              ]}
            />
          </>
        ) : null}
      </Card>

      <Card title={t('workspace.sessions.timelineTitle')}>
        {timeline.error ? <ErrorState message={timeline.error} requestId={timeline.requestId} onRetry={timeline.reload} /> : null}
        <Space className="jg-block" wrap>
          <InputNumber
            aria-label={t('workspace.sessions.recording')}
            style={{ minWidth: 160 }}
            min={1}
            precision={0}
            placeholder={t('workspace.sessions.recording')}
            value={recordingIdInput}
            onChange={(value) => setRecordingIdInput(value)}
          />
          <Button
            type="primary"
            disabled={!recordingIdInput}
            loading={timeline.loading}
            onClick={() => setActiveRecordingId(recordingIdInput)}
          >
            {t('workspace.sessions.load')}
          </Button>
          <Tag className="jg-command-count">{t('workspace.sessions.commands', { total: timeline.data?.total ?? 0 })}</Tag>
        </Space>
        <Table
          rowKey="id"
          size="small"
          loading={timeline.loading}
          dataSource={timeline.data?.items ?? []}
          pagination={false}
          scroll={{ x: 'max-content' }}
          locale={{ emptyText: <span className="jg-replay-prompt">{t('workspace.sessions.timeline')}</span> }}
          columns={[
            { title: t('workspace.sessions.seq'), dataIndex: 'sequence', width: 80 },
            { title: t('common.table.command'), dataIndex: 'command', width: 200, ellipsis: true },
            { title: t('workspace.sessions.exit'), dataIndex: 'exit_code', render: (value: number | null) => value ?? '-' },
            { title: t('workspace.sessions.output'), dataIndex: 'output_excerpt', width: 240, ellipsis: true },
            { title: t('workspace.sessions.occurred'), dataIndex: 'occurred_at', render: value => <TimeText value={value} /> },
          ]}
        />
      </Card>

      <Card title={t('workspace.sessions.graphical')}>
        <Typography.Paragraph type="secondary">
          {t('workspace.sessions.graphicalHint')}
        </Typography.Paragraph>
        {!Object.keys(replayableBySession).length ? (
          <Typography.Text type="secondary">{t('workspace.sessions.noReplay')}</Typography.Text>
        ) : (
          <Typography.Text type="secondary">{t('workspace.sessions.available', { count: Object.keys(replayableBySession).length })}</Typography.Text>
        )}
      </Card>

      <Modal
        title={t('workspace.sessions.window')}
        open={replayRecordingId != null}
        footer={null}
        width="90vw"
        destroyOnHidden
        closable={false}
        styles={{ header: { display: 'none' }, body: { padding: 0 } }}
        onCancel={() => setReplayRecordingId(null)}
      >
        {replayRecordingId != null ? (
          <GraphicalReplayView recordingId={replayRecordingId} onClose={() => setReplayRecordingId(null)} />
        ) : null}
      </Modal>

      <Modal
        title={t('workspace.sessions.createShare')}
        open={Boolean(shareSession)}
        confirmLoading={shareLoading}
        okText={t('workspace.sessions.share')}
        cancelText={t('common.actions.dismiss')}
        onCancel={() => { setShareSession(null); setParticipantUserId(null); setShareToken(''); }}
        onOk={() => void createShare()}
      >
        <Typography.Paragraph type="secondary">
          {t('workspace.sessions.shareHint')}
        </Typography.Paragraph>
        <InputNumber
          aria-label={t('workspace.sessions.observer')}
          min={1}
          precision={0}
          placeholder={t('workspace.sessions.observer')}
          value={participantUserId}
          onChange={(value) => setParticipantUserId(value)}
        />
        {shareToken ? <Alert style={{ marginTop: 12 }} type="warning" message={t('workspace.sessions.sendToken')} description={<Typography.Text copyable code>{shareToken}</Typography.Text>} /> : null}
      </Modal>
    </>
  );
}
