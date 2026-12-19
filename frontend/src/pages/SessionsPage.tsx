import { Alert, Button, Card, Input, InputNumber, Modal, Space, Table, Tag, Typography } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { GraphicalReplayView } from '../components/GraphicalReplayView';
import { ErrorState, LoadingState } from '../components/StatusView';
import { getErrorMessage, useApiData, useApiMessage } from './pageUtils';
import type {
  ListResponse,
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
  const { api } = useAuth();
  const sessions = useApiData(() => api.get<ListResponse<SessionRecord>>('/api/v1/sessions/'), []);
  const [closing, setClosing] = useState('');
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
  const [observationStatus, setObservationStatus] = useState('未连接');
  const observationSocket = useRef<WebSocket | null>(null);
  const msg = useApiMessage();
  const timeline = useApiData(
    () =>
      activeRecordingId
        ? api.get<ListResponse<SessionCommandEvent>>(`/api/v1/session-recordings/${activeRecordingId}/commands`)
        : Promise.resolve({ items: [], total: 0 }),
    [activeRecordingId]
  );

  const closeSession = async (session: SessionRecord) => {
    setClosing(session.id);
    try {
      await api.post<SessionRecord>(`/api/v1/sessions/${session.id}/close`, { reason: 'console_requested' });
      sessions.reload();
      msg.success('会话已关闭');
    } catch (err) {
      msg.error(getErrorMessage(err));
    } finally {
      setClosing('');
    }
  };

  const createShare = async () => {
    if (!shareSession || !participantUserId) return;
    setShareLoading(true);
    try {
      const created = await api.post<SessionShare>(
        `/api/v1/session-sharing/sessions/${shareSession.id}/shares`,
        { participant_user_id: participantUserId, expires_in_seconds: 300 }
      );
      setShareToken(created.share_token ?? '');
      msg.success('会话分享已创建，请安全传递一次性 Token');
    } catch (err) {
      msg.error(getErrorMessage(err));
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
      setObservationStatus('连接中');
      if (typeof WebSocket !== 'undefined') {
        const apiBase = import.meta.env.VITE_API_BASE_URL || window.location.origin;
        const websocketBase = apiBase.replace(/^http/, 'ws').replace(/\/$/, '');
        const socket = new WebSocket(
          `${websocketBase}/api/v1/session-sharing/joins/${joined.join_id}/ws?share_token=${encodeURIComponent(joinToken.trim())}`
        );
        socket.onopen = () => setObservationStatus('已连接');
        socket.onclose = () => setObservationStatus('已断开');
        socket.onerror = () => setObservationStatus('连接失败');
        socket.onmessage = (event) => {
          try {
            const payload = JSON.parse(event.data) as SessionObservationEvent;
            if (payload.type === 'session.command') {
              setObservationEvents((items) => [...items.slice(-49), payload]);
            }
          } catch {
            setObservationStatus('事件格式错误');
          }
        };
        observationSocket.current = socket;
      } else {
        setObservationStatus('当前浏览器不支持 WebSocket');
      }
      msg.success('已加入会话观察');
    } catch (err) {
      msg.error(getErrorMessage(err));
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
      msg.success('已离开会话观察');
    } catch (err) {
      msg.error(getErrorMessage(err));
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
    <section className="jg-page">
      <div className="jg-page-header">
        <div>
          <Typography.Title level={2}>会话列表</Typography.Title>
          <Typography.Text type="secondary">展示后端记录的当前用户会话，并提供关闭与审计追踪入口。</Typography.Text>
        </div>
      </div>
      <Card>
        {sessions.loading ? <LoadingState /> : null}
        {sessions.error ? <ErrorState message={sessions.error} onRetry={sessions.reload} /> : null}
        {(sessions.data?.items ?? []).some(
          (item) => item.status === 'active' && k8sModeFromConnectionUrl(item.connection_url) === 'attach'
        ) ? (
          <Alert
            type="info"
            showIcon
            message="已附加到容器"
            style={{ marginBottom: 16 }}
          />
        ) : null}
        <Table
          rowKey="id"
          loading={sessions.loading}
          dataSource={(sessions.data?.items ?? []).map((item) => ({
            ...item,
            graphical_recording_id: replayableBySession[item.id]
          }))}
          locale={{ emptyText: '当前尚无会话。请在 Workflow/JIT 页面使用 active grant 创建会话。' }}
          columns={[
            { title: '会话 ID', dataIndex: 'id', ellipsis: true },
            { title: '资产', dataIndex: 'asset_id' },
            { title: '账号', dataIndex: 'account_id' },
            { title: '协议', dataIndex: 'protocol' },
            { title: 'JIT Grant', dataIndex: 'jit_grant_id', ellipsis: true },
            { title: '状态', dataIndex: 'status', render: (status: string) => <Tag color={status === 'active' ? 'green' : 'default'}>{status}</Tag> },
            { title: '开始时间', dataIndex: 'created_at' },
            { title: '关闭时间', dataIndex: 'closed_at', render: (value: string | null) => value || '-' },
            {
              title: '操作',
              render: (_: unknown, record: SessionRecord) => (
                <Space>
                  <Button disabled={record.status !== 'active'} loading={closing === record.id} onClick={() => void closeSession(record)}>关闭会话</Button>
                  <Button disabled={record.status !== 'active'} onClick={() => { setShareSession(record); setParticipantUserId(null); setShareToken(''); }}>创建共享</Button>
                  {record.graphical_recording_id ? (
                    <Button onClick={() => setReplayRecordingId(record.graphical_recording_id ?? null)}>重放</Button>
                  ) : null}
                  <Button href="/audits">查看审计</Button>
                </Space>
              )
            }
          ]}
        />
      </Card>

      <Card title="加入会话观察">
        <Space wrap>
          <Input aria-label="分享 ID" placeholder="分享 ID" value={joinShareId} onChange={(event) => setJoinShareId(event.target.value)} />
          <Input.Password aria-label="分享 Token" placeholder="一次性分享 Token" value={joinToken} onChange={(event) => setJoinToken(event.target.value)} />
          <Button type="primary" loading={joinLoading} disabled={!joinShareId.trim() || !joinToken.trim()} onClick={() => void joinSharedSession()}>加入观察</Button>
          {joinRecord ? <Tag color={joinRecord.status === 'active' ? 'green' : 'default'}>观察状态：{joinRecord.status}</Tag> : null}
          {joinRecord?.status === 'active' ? <Button onClick={() => void leaveSharedSession()}>离开观察</Button> : null}
        </Space>
        {joinRecord?.status === 'active' ? (
          <>
            <Typography.Text type="secondary">实时观察：{observationStatus}</Typography.Text>
            <Table
              className="jg-mt-12"
              rowKey={(record) => `${record.session_id}-${record.sequence ?? record.type}-${record.occurred_at ?? ''}`}
              size="small"
              pagination={false}
              dataSource={observationEvents}
              locale={{ emptyText: '等待会话命令事件；观察流只读，不支持输入。' }}
              columns={[
                { title: 'Seq', dataIndex: 'sequence', width: 80 },
                { title: '命令', dataIndex: 'command', ellipsis: true },
                { title: '输出摘要', dataIndex: 'output_excerpt', ellipsis: true },
                { title: '退出码', dataIndex: 'exit_code', render: (value: number | null | undefined) => value ?? '-' }
              ]}
            />
          </>
        ) : null}
      </Card>

      <Card title="录制回放时间线">
        {timeline.error ? <ErrorState message={timeline.error} onRetry={timeline.reload} /> : null}
        <Space className="jg-toolbar" wrap>
          <InputNumber
            aria-label="Recording ID"
            min={1}
            precision={0}
            placeholder="Recording ID"
            value={recordingIdInput}
            onChange={(value) => setRecordingIdInput(value)}
          />
          <Button
            type="primary"
            disabled={!recordingIdInput}
            loading={timeline.loading}
            onClick={() => setActiveRecordingId(recordingIdInput)}
          >
            加载回放时间线
          </Button>
          <Tag color="cyan">{timeline.data?.total ?? 0} Commands</Tag>
        </Space>
        <Table
          rowKey="id"
          size="small"
          loading={timeline.loading}
          dataSource={timeline.data?.items ?? []}
          pagination={false}
          locale={{ emptyText: '输入 Recording ID 后加载命令时间线。' }}
          columns={[
            { title: 'Seq', dataIndex: 'sequence', width: 80 },
            { title: '命令', dataIndex: 'command', ellipsis: true },
            { title: '退出码', dataIndex: 'exit_code', render: (value: number | null) => value ?? '-' },
            { title: '输出摘要', dataIndex: 'output_excerpt', ellipsis: true },
            { title: '发生时间', dataIndex: 'occurred_at', render: (value: string | null) => value ?? '-' }
          ]}
        />
      </Card>

      <Card title="图形会话重放">
        <Typography.Paragraph type="secondary">
          在会话列表行点击「重放」打开控制台内 Guacamole 图形回放。仅同租户、已完成且 hash 一致的录像可播；跨租户视为不存在。
        </Typography.Paragraph>
        {!Object.keys(replayableBySession).length ? (
          <Typography.Text type="secondary">没有可重放的会话</Typography.Text>
        ) : (
          <Typography.Text type="secondary">当前有 {Object.keys(replayableBySession).length} 条可重放录像。</Typography.Text>
        )}
      </Card>

      <Modal
        title="图形会话重放窗口"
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
        title="创建会话共享"
        open={Boolean(shareSession)}
        confirmLoading={shareLoading}
        okText="创建共享"
        cancelText="关闭"
        onCancel={() => { setShareSession(null); setParticipantUserId(null); setShareToken(''); }}
        onOk={() => void createShare()}
      >
        <Typography.Paragraph type="secondary">
          仅允许指定同租户用户观察当前会话。Token 只在创建成功时显示一次，不包含连接地址或凭据。
        </Typography.Paragraph>
        <InputNumber
          aria-label="观察者用户 ID"
          min={1}
          precision={0}
          placeholder="观察者用户 ID"
          value={participantUserId}
          onChange={(value) => setParticipantUserId(value)}
        />
        {shareToken ? <Alert className="jg-mt-12" type="warning" message="请立即安全传递一次性 Token" description={<Typography.Text copyable code>{shareToken}</Typography.Text>} /> : null}
      </Modal>
    </section>
  );
}
