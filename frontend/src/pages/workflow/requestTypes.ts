import type { WorkflowRequest } from '../types';
import type { Translate } from '../../i18n';
type HostKeyMeta = {
  state?: string;
  title?: string;
  fingerprint?: string;
  public_key?: string;
  previous_fingerprint?: string;
};

export function hostKeyMeta(request: WorkflowRequest): HostKeyMeta | null {
  const raw = request.metadata?.host_key;
  if (!raw || typeof raw !== 'object') {
    return null;
  }
  return raw as HostKeyMeta;
}

export function hasTicketFlow(request: WorkflowRequest): boolean {
  return Boolean(request.ticket_flow_id) && (request.total_levels ?? 0) > 0;
}

export function isCommandReview(request: WorkflowRequest): boolean {
  return request.action === 'command.review' || request.metadata?.ticket_type === 'command_review';
}

export function isLoginRequest(request: WorkflowRequest): boolean {
  return request.action === 'login.review' || request.metadata?.ticket_type === 'login_request';
}

export function isAssetLoginReview(request: WorkflowRequest): boolean {
  return request.action === 'asset_login.review' || request.metadata?.ticket_type === 'asset_login_review';
}

export function ticketTypeLabel(request: WorkflowRequest, t: Translate): string {
  if (isCommandReview(request)) return t('workspace.requests.commandReview');
  if (isLoginRequest(request)) return t('workspace.requests.login');
  if (isAssetLoginReview(request)) return t('workspace.requests.assetLogin');
  if (hasTicketFlow(request)) return t('workspace.requests.assetGrant');
  return request.action === 'session.connect'
    ? t('workspace.requests.temporary')
    : request.action || t('workspace.requests.access');
}
