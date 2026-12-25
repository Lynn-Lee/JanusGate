import type { ApiClient } from './client';
import type { JitGrant, SessionRecord } from '../pages/types';

export type SessionConnectionTokenRequest = {
  jit_grant_id: string;
  asset_id: string;
  account_id: string;
  protocol: string;
  action: string;
};

export type SessionConnectionTokenResponse = SessionConnectionTokenRequest & {
  connection_token: string;
  expires_at: string;
  workflow_request_id: string;
};

export type ConnectionTokenGrantInput = Pick<JitGrant, 'asset_id' | 'account_id' | 'protocol' | 'action'> & { id?: string };

export type SessionCreateExtras = {
  pod?: string;
  container?: string;
  k8s_stream_mode?: 'pty' | 'attach' | 'exec';
};

export async function issueConnectionToken(
  api: ApiClient,
  grant: ConnectionTokenGrantInput
): Promise<SessionConnectionTokenResponse> {
  return api.post<SessionConnectionTokenResponse>('/api/v1/sessions/connection-token', {
    ...(grant.id ? { jit_grant_id: grant.id } : {}),
    asset_id: grant.asset_id,
    account_id: grant.account_id,
    protocol: grant.protocol,
    action: grant.action || 'session.connect'
  });
}

export async function createSessionWithConnectionToken(
  api: ApiClient,
  grant: ConnectionTokenGrantInput,
  extras: SessionCreateExtras = {}
): Promise<SessionRecord> {
  const issue = await issueConnectionToken(api, grant);
  const body: Record<string, string> = {
    asset_id: grant.asset_id,
    account_id: grant.account_id,
    protocol: grant.protocol,
    connection_token: issue.connection_token,
    ...(grant.id ? { jit_grant_id: grant.id } : {})
  };
  if (extras.pod) {
    body.pod = extras.pod;
  }
  if (extras.container) {
    body.container = extras.container;
  }
  if (extras.k8s_stream_mode) {
    body.k8s_stream_mode = extras.k8s_stream_mode;
  }
  return api.post<SessionRecord>('/api/v1/sessions/', body);
}
