import { Descriptions, Drawer, Typography, Button } from 'antd';
import { useMedia } from '../../theme/Preferences';
import { EntityRef, StatusBadge, TimeText } from '../../ui';
import { CopyId } from '../../ui/CopyId';
import { useI18n } from '../../i18n';
import type { AuditEvent, SessionRecord } from '../types';
import { useResource } from '../queries';
import { safeMetadata } from './columns';

export function AuditDetailDrawer({ record: r, close }: { record?: AuditEvent; close: () => void }) {
  const { t } = useI18n(),
    mobile = useMedia('(max-width: 767px)');
  const info = useResource<SessionRecord>(!!r?.session_id && '/api/v1/sessions/' + encodeURIComponent(r.session_id));
  const rid = info.data?.id === r?.session_id ? info.data?.recording_ids?.[0] : undefined;
  const safe = safeMetadata(r?.metadata ?? {});
  const diff = JSON.parse(safe);
  return (
    <Drawer
      rootClassName="jg-drawer"
      width={mobile ? '100%' : 580}
      title={t('console.audit.details')}
      open={!!r}
      onClose={close}
    >
      {r && (
        <div className="jg-stack-md">
          <Descriptions size="small" column={1} bordered>
            <Descriptions.Item label={t('console.audit.eventId')}>
              #{r.sequence_number} · {r.id}
              <CopyId id={r.id} />
            </Descriptions.Item>
            <Descriptions.Item label={t('console.audit.time')}>
              <TimeText value={r.created_at} />
            </Descriptions.Item>
            <Descriptions.Item label={t('console.audit.actor')}>
              <EntityRef kind="user" id={r.actor_id} name={r.actor_username} />
            </Descriptions.Item>
            <Descriptions.Item label={t('console.audit.type')}>
              {r.category} · {r.event_type} · {r.action}
            </Descriptions.Item>
            <Descriptions.Item label={t('console.audit.level')}>
              <StatusBadge domain="audit_severity" status={r.severity} />
            </Descriptions.Item>
            <Descriptions.Item label={t('console.audit.resource')}>
              {r.resource_type} · {r.resource_id}
            </Descriptions.Item>
            {r.session_id && (
              <Descriptions.Item label={t('console.audit.session')}>
                <EntityRef kind="session" id={r.session_id} to={'/sessions/' + r.session_id + '?space=console'} />
                {rid && (
                  <Button href={'/replay/' + rid} target="_blank" rel="noopener">
                    {t('workspace.sessions.replay')}
                  </Button>
                )}
              </Descriptions.Item>
            )}
            <Descriptions.Item label={r.hash_algorithm || t('console.audit.hash')}>
              {[r.previous_event_hash, r.event_hash].map(
                (h, i) =>
                  h && (
                    <code key={i}>
                      {h.slice(0, 12)}…<CopyId id={h} />
                    </code>
                  )
              )}
            </Descriptions.Item>
            <Descriptions.Item label="SIEM">
              <StatusBadge domain="audit_result" status={r.siem_delivery_status} /> × {r.siem_delivery_attempts ?? 0}{' '}
              {r.siem_delivery_error}
            </Descriptions.Item>
          </Descriptions>
          {(diff.changed_fields || diff.old_value || diff.new_value) && (
            <Descriptions column={1} size="small" bordered>
              <Descriptions.Item label={t('console.audit.before')}>{JSON.stringify(diff.old_value)}</Descriptions.Item>
              <Descriptions.Item label={t('console.audit.after')}>{JSON.stringify(diff.new_value)}</Descriptions.Item>
            </Descriptions>
          )}
          <Typography.Text copyable={{ text: safe }}>{t('console.audit.redaction')}</Typography.Text>
          <pre className="jg-preview">{safe}</pre>
        </div>
      )}
    </Drawer>
  );
}
