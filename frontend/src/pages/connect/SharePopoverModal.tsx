import { useState } from 'react';
import { Button, Form, Modal } from 'antd';
import { UserSelect } from '../../components/UserSelect';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { TimeText } from '../../ui';
import { useApiMessage } from '../pageUtils';
import { useResource } from '../queries';
import type { ListResponse, SessionShare } from '../types';
import { sharingBase } from './share';
import { ShareLink, ShareOptions } from './ShareFields';
import { useRemaining } from './GrantCountdownPill';
import { clock } from './transport';

export function SharePopoverModal({ sessionId, open, onClose, interactive }: {
  sessionId: string; open: boolean; onClose: () => void; interactive: boolean;
}) {
  const { t } = useI18n(), { api } = useAuth(), { confirmAudited } = useConfirm(), message = useApiMessage();
  const [person, setPerson] = useState<string>();
  const [duration, setDuration] = useState(900);
  const [permission, setPermission] = useState<'readonly' | 'interactive'>('readonly');
  const [share, setShare] = useState<SessionShare>();
  const [busy, setBusy] = useState(false);
  const base = sharingBase + 'sessions/' + encodeURIComponent(sessionId) + '/shares';
  const shares = useResource<ListResponse<SessionShare>>(open && base);
  const remaining = useRemaining(share?.expires_at);
  const submit = async () => {
    setBusy(true);
    try {
      setShare(await api.post<SessionShare>(base, {
        participant_user_id: Number(person), expires_in_seconds: duration, permission
      }));
      shares.reload();
    } catch (error) {
      message.error(error);
    } finally {
      setBusy(false);
    }
  };
  const close = () => {
    setShare(undefined);
    onClose();
  };
  const active = shares.data?.items?.filter((item) => item.status === 'active') ?? [];
  return (
    <Modal open={open} title={t('connect.share.createTitle')} onCancel={close} destroyOnHidden footer={null}>
      <div data-testid="terminal-share-modal">
        <Form layout="vertical">
          <Form.Item label={t('common.table.user')}>
            <UserSelect value={person} onChange={(value) => setPerson(String(value))} />
          </Form.Item>
          <ShareOptions duration={duration} onDuration={setDuration} permission={permission}
            onPermission={setPermission} interactive={interactive} />
          <Button type="primary" loading={busy} disabled={!person} onClick={() => void submit()} data-testid="share-submit">
            {t('connect.share.create')}
          </Button>
        </Form>
        {share && <div className="jg-stack-md">
          <ShareLink share={share} />
          {remaining !== undefined && <span className="jg-mono">{t('connect.share.expiresIn', { time: clock(remaining * 1000, true) })}</span>}
        </div>}
        {active.length > 0 && <ul className="jg-stack-md">
          {active.map((item) => <li key={item.share_id} className="jg-row">
            <span>{item.participant_username || item.participant_user_id}</span>
            <span>{t(item.permission === 'interactive' ? 'connect.share.permInteractive' : 'connect.share.permReadonly')}</span>
            <TimeText value={item.expires_at} />
            <Button danger size="small" onClick={() => void confirmAudited({
              title: t('common.actions.revoke'),
              description: item.participant_username || item.participant_user_id,
              onConfirm: async ({ reason }) => {
                await api.post(sharingBase + 'shares/' + item.share_id + '/revoke', undefined, reason);
                if (share?.share_id === item.share_id) setShare(undefined);
                shares.reload();
              }
            })}>{t('common.actions.revoke')}</Button>
          </li>)}
        </ul>}
      </div>
    </Modal>
  );
}
