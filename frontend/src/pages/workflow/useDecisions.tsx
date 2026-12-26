import { InputNumber } from 'antd';
import { useI18n } from '../../i18n';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useApiMessage } from '../pageUtils';
import { hasTicketFlow, hostKeyMeta, isCommandReview, isLoginRequest, isAssetLoginReview } from './requestTypes';
import type { WorkflowRequest } from '../types';

export function decisionBody(request: WorkflowRequest, action: 'approve' | 'reject', reason: string,
  minutes = Math.max(1, Math.ceil(request.requested_ttl_seconds / 60))) {
  if (action === 'reject') return { decision_reason: reason };
  const ttl = isCommandReview(request) ? 600 :
    isLoginRequest(request) || isAssetLoginReview(request) ? 28800 : minutes * 60;
  return { decision_reason: reason, grant_ttl_seconds: ttl };
}

export function useDecisions(refresh: () => void) {
  const { api } = useAuth(),
    { t } = useI18n(),
    { confirm } = useConfirm(),
    msg = useApiMessage();
  const decide = (request: WorkflowRequest, action: 'approve' | 'reject') => {
    let minutes = Math.max(1, Math.ceil(request.requested_ttl_seconds / 60));
    const special = isCommandReview(request) || isLoginRequest(request) || isAssetLoginReview(request);
    const hostKey = hostKeyMeta(request);
    const reject = action === 'reject';
    const changed = !reject && hostKey?.state === 'changed';
    const first = !reject && hostKey?.state === 'unknown';
    const label = t(reject ? 'common.actions.reject' : 'common.actions.approve');
    const rejection = isCommandReview(request)
      ? t('workspace.requests.rejectCommand')
      : isLoginRequest(request)
        ? t('workspace.requests.rejectLogin')
        : isAssetLoginReview(request)
          ? t('workspace.requests.rejectAsset')
          : t('console.approvals.reject');
    return confirm({
      title: changed ? t('workspace.assets.hostChanged') : first ? t('workspace.assets.hostUnknown') : label,
      severity: reject || changed ? 'danger' : 'standard',
      description: reject ? (
        rejection
      ) : (
        <div className="jg-stack-sm">
          <div>{t('console.approvals.review')}</div>
          {!special && (
            <label className="jg-row">
              {t('workflow.drawer.ttl')}{' '}
              <InputNumber
                min={1}
                max={1440}
                precision={0}
                defaultValue={minutes}
                onChange={(v) => {
                  minutes = v ?? 0;
                }}
              />
            </label>
          )}
        </div>
      ),
      impacts: [
        request.id,
        [
          request.requester_username || request.requester_id,
          request.asset_name || request.asset_id,
          request.target_account_name || request.account_id
        ].join(' · '),
        ...((changed || first) && hostKey?.fingerprint ? [hostKey.fingerprint] : [])
      ],
      reasonMode: 'required',
      reasonLabel: t('common.confirm.decision'),
      okText: changed ? t('console.approvals.changed') : label,
      onConfirm: async ({ reason }) => {
        const updated = await api.post<WorkflowRequest>(
          `/api/v1/workflows/requests/${request.id}/${action}`,
          decisionBody(request, action, reason, minutes)
        );
        if (action === 'approve') {
          if (updated.status === 'pending' && hasTicketFlow(request)) {
            msg.success(t('workspace.requests.stepApproved'));
          } else if (isCommandReview(request)) {
            msg.success(t('workspace.requests.runAgain'));
          } else if (isLoginRequest(request)) {
            msg.success(t('workspace.requests.signInAgain'));
          } else if (isAssetLoginReview(request)) {
            msg.success(t('workspace.requests.connectAgain'));
          } else if (hasTicketFlow(request)) {
            msg.success(t('workspace.requests.stepApproved'));
          } else {
            msg.success(t('workspace.requests.approved'));
          }
        } else if (isCommandReview(request)) {
          msg.success(t('workspace.requests.commandDenied'));
        } else if (isLoginRequest(request)) {
          msg.success(t('workspace.requests.loginDenied'));
        } else if (isAssetLoginReview(request)) {
          msg.success(t('workspace.requests.assetDenied'));
        } else {
          msg.success(t('workspace.requests.denied'));
        }
        refresh();
      }
    });
  };

  const revoke = (request: WorkflowRequest) =>
    confirm({
      title: t('console.approvals.revoke'),
      severity: 'danger',
      reasonMode: 'required',
      description: t('console.approvals.impact'),
      impacts: [request.id, request.asset_id],
      okText: t('common.actions.revoke'),
      onConfirm: async ({ reason }) => {
        await api.post<WorkflowRequest>(`/api/v1/workflows/requests/${request.id}/revoke`, { reason });
        msg.success(t('console.approvals.revoked'));
        refresh();
      }
    });

  return { decide, revoke };
}
