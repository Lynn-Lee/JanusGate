import { Button, Popover } from 'antd';
import { TeamOutlined } from '@ant-design/icons';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { TimeText } from '../../ui';
import { sharingBase, type Participant } from './share';

const roles = {
  readonly: 'connect.share.permReadonly',
  interactive: 'connect.share.permInteractive',
  supervisor: 'connect.share.supervisor'
} as const;

export function CollaboratorsBadge({ people }: { people: Participant[] }) {
  const { t } = useI18n(), { api } = useAuth(), { confirmAudited } = useConfirm();
  if (!people.length) return null;
  const label = t('connect.share.collaborators', { count: people.length });
  return (
    <Popover trigger="click" title={label} content={
      <ul className="jg-stack-md">
        {people.map((person) => <li key={person.participant_id} className="jg-row">
          <span>{person.username}</span>
          <span>{t(roles[person.role])}</span>
          <TimeText value={person.joined_at} />
          {person.share_id && <Button danger size="small" onClick={() => void confirmAudited({
            title: t('common.actions.revoke'),
            description: person.username,
            onConfirm: async ({ reason }) => {
              await api.post(sharingBase + 'shares/' + person.share_id + '/revoke', undefined, reason);
            }
          })}>{t('common.actions.revoke')}</Button>}
        </li>)}
      </ul>
    }>
      <button className="jg-collaborators" data-testid="terminal-collaborators-badge" aria-label={label}>
        <TeamOutlined /> {people.length}
      </button>
    </Popover>
  );
}
