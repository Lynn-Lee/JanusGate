import { DetailDrawer } from '../../ui/Overlay';
import { Alert, Button, Descriptions, Timeline, Typography } from 'antd';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { StatusBadge, EntityRef, TimeText } from '../../ui';
import { useResource } from '../queries';
import type { WorkflowRequest } from '../types';

export function RequestDetailDrawer({
  request: r,
  actions,
  close
}: {
  request: WorkflowRequest;
  actions: { label: string; danger?: boolean; onClick: () => void }[];
  close: () => void;
}) {
  const { t } = useI18n(),
    mobile = useMedia('(max-width: 767px)');
  const host = r.metadata?.host_key as { state?: string; previous_fingerprint?: string; fingerprint?: string } | undefined;
  const members = useResource<{ items: { id: number; username: string }[] }>(
    !!r.steps?.length && '/api/v1/users/?limit=200&offset=0'
  );
  const nodes = [
    {
      color: 'blue',
      children: (
        <>
          {t('workflow.drawer.submitted')} · {r.requester_username} <TimeText value={r.submitted_at || r.created_at} />
          <p>{r.reason}</p>
        </>
      )
    }
  ];
  for (const step of [...(r.steps ?? [])].sort((a, b) => a.level - b.level)) {
    nodes.push({
      color:
        step.status === 'approved'
          ? 'green'
          : step.status === 'rejected'
            ? 'red'
            : step.status === 'pending'
              ? 'blue'
              : 'gray',
      children: (
        <div className="jg-stack-sm">
          <div>
            {t('workspace.requests.step', { level: step.level })}{' '}
            <StatusBadge domain="ticket_step" status={step.status} pulse={step.status === 'pending'} />
          </div>
          <div className="jg-row">
            {step.approver_user_ids.map((id) => (
              <EntityRef
                key={id}
                kind="user"
                id={id}
                name={members.data?.items.find((u) => String(u.id) === String(id))?.username}
              />
            ))}
          </div>
          <div>
            {step.decided_by_username} <TimeText value={step.decided_at} />
          </div>
          {step.decision_reason}
        </div>
      )
    });
  }
  if (!r.steps?.length)
    nodes.push({
      color: 'gray',
      children: (
        <>
          <StatusBadge domain="workflow" status={r.status} /> {r.approver_username} <TimeText value={r.decided_at} />
          <p>{r.decision_reason}</p>
        </>
      )
    });
  if (r.revoked_at)
    nodes.push({
      color: 'red',
      children: (
        <>
          <StatusBadge domain="workflow" status="revoked" /> <TimeText value={r.revoked_at} />
        </>
      )
    });
  return (
    <DetailDrawer
      rootClassName="jg-drawer"
      width={mobile ? '100%' : 560}
      onClose={close}
      title={t('workspace.requests.details')}
      footer={
        <div className="jg-row">
          {actions.map((a) => (
            <Button key={a.label} type={a.danger ? 'default' : 'primary'} danger={a.danger} onClick={a.onClick}>
              {a.label}
            </Button>
          ))}
        </div>
      }
    >
      <div className="jg-stack-md">
        <div className="jg-row">
          <EntityRef kind="request" id={r.id} />
          <StatusBadge domain="workflow" status={r.status} />
          {r.action}
          {r.grant_id && (
            <>
              <EntityRef kind="grant" id={r.grant_id} />
              <TimeText value={r.expires_at} />
            </>
          )}
        </div>
        {(host?.state === 'changed' || host?.state === 'unknown') && (
          <Alert
            type={host.state === 'changed' ? 'error' : 'warning'}
            message={t(host.state === 'changed' ? 'workspace.assets.hostChanged' : 'workspace.assets.hostUnknown')}
            description={
              <code>
                {host.previous_fingerprint}
                <br />
                {host.fingerprint}
              </code>
            }
          />
        )}
        {typeof r.metadata?.command === 'string' && (
          <Typography.Paragraph className="jg-preview" copyable>
            {r.metadata.command}
          </Typography.Paragraph>
        )}
        <Descriptions column={mobile ? 1 : 2}>
          <Descriptions.Item label={t('workspace.requests.requester')}>
            <EntityRef kind="user" id={r.requester_id} name={r.requester_username} />
          </Descriptions.Item>
          <Descriptions.Item label={t('common.table.asset')}>
            <EntityRef kind="asset" id={r.asset_id} />
          </Descriptions.Item>
          <Descriptions.Item label={t('common.table.account')}>
            {r.account_id} · {r.protocol}
          </Descriptions.Item>
          <Descriptions.Item label={t('workflow.drawer.duration')}>
            {t('workflow.drawer.minutes', { count: r.requested_ttl_seconds / 60 })}
          </Descriptions.Item>
        </Descriptions>
        <strong>{t('workflow.drawer.timeline')}</strong>
        <Timeline items={nodes} />
      </div>
    </DetailDrawer>
  );
}
