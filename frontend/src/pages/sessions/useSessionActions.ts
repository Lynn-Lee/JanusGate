import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { useAccess } from '../queries';
import type { SessionRecord } from '../types';

export function useSessionActions(reload: () => void) {
  const { api } = useAuth(),
    { t } = useI18n(),
    { confirm } = useConfirm(),
    { can } = useAccess();
  const canStop = can('sessions:manage') || can('sessions:revoke');
  function stop(s: SessionRecord, force: boolean) {
    return {
      label: t(force ? 'sessions.actions.forceTerminate' : 'common.actions.close'),
      danger: true,
      onClick: () =>
        void confirm({
          title: t(force ? 'sessions.actions.forceTerminate' : 'common.actions.close'),
          okText: t(force ? 'sessions.actions.forceTerminate' : 'common.actions.close'),
          severity: 'danger',
          reasonMode: 'required',
          description: t(force ? 'sessions.actions.stop' : 'workspace.sessions.closeImpact'),
          impacts: [s.id, s.subject_username || s.subject_id || '', s.asset_name || s.asset_id].filter(Boolean),
          onConfirm: async ({ reason }) => {
            await api.post('/api/v1/sessions/' + encodeURIComponent(s.id) + (force ? '/terminate' : '/close'), { reason });
            reload();
          }
        })
    };
  }
  return { canStop, stop };
}
