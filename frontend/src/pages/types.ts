export type OnboardingStatus = {
  has_asset?: boolean;
  has_account?: boolean;
  has_permission_or_acl?: boolean;
  has_session?: boolean;
  steps?: { key: string; completed: boolean }[];
  completed_count?: number;
  total_steps?: number;
  dismissed?: boolean;
};

export type Asset = {
  access_mode?: 'permanent' | 'jit_required';
  default_account_id?: string | null;
  asset_type?: string;
  id: number;
  name: string;
  address: string;
  platform_id: number;
  port: number;
  username: string;
  is_active: boolean;
  description: string;
  created_at: string;
  namespace?: string;
  has_server_ca?: boolean;
  clipboard_policy?: ClipboardPolicy;
  rdp_tls_mode?: 'strict' | 'pinned' | 'insecure';
  rdp_cert_fingerprint?: string;
  connect_protocols?: string[];
  zone_id?: number | null;
  is_favorite?: boolean;
};

export type Zone = {
  id: number;
  name: string;
  gateway_count: number;
  gateway_asset_ids: number[];
};

export type UserGroupRole = {
  id: string;
  name: string;
  display_name: string;
};

export type UserGroup = {
  id: string;
  tenant_id: string;
  name: string;
  enabled: boolean;
  member_count: number;
  member_ids: number[];
  role_ids: string[];
  roles: UserGroupRole[];
};

export type GatewayCandidate = {
  id: number;
  name: string;
  address: string;
  asset_type: string;
  is_active: boolean;
};

export type Platform = {
  asset_type?: string;
  id: number;
  name: string;
  category: string;
  protocols: string;
  is_active: boolean;
};

export type TicketStep = {
  approver_usernames?: string[];
  id?: string;
  level: number;
  status: string;
  approver_user_ids: string[];
  decided_by_id?: string;
  decided_by_username?: string;
  decided_at?: string | null;
  decision_reason?: string;
};

export type WorkflowRequest = {
  requester_name?: string;
  approver_name?: string;
  approver_names?: string[];
  target_account_name?: string;
  asset_name?: string;
  asset_address?: string;
  can_decide?: boolean;
  id: string;
  tenant_id: string;
  requester_id: string;
  requester_username: string;
  asset_id: string;
  account_id: string;
  protocol: string;
  action: string;
  reason: string;
  requested_ttl_seconds: number;
  status: string;
  created_at: string;
  submitted_at: string | null;
  decided_at: string | null;
  expires_at: string | null;
  revoked_at: string | null;
  decision_reason: string;
  approver_id: string;
  approver_username: string;
  grant_id: string;
  metadata: Record<string, unknown>;
  ticket_flow_id?: string;
  current_level?: number;
  total_levels?: number;
  steps?: TicketStep[];
};

export type TicketFlow = {
  id: string;
  name: string;
  flow_type: string;
  enabled: boolean;
  level_count: number;
  levels: Array<{ level: number; approver_user_ids: string[] }>;
};

export type JitGrant = {
  max_uses?: number | null;
  used_count?: number;
  remaining_uses?: number | null;
  id: string;
  tenant_id: string;
  workflow_request_id: string;
  subject_id: string;
  asset_id: string;
  account_id: string;
  protocol: string;
  action: string;
  status: string;
  issued_at: string;
  expires_at: string;
  revoked_at: string | null;
  max_session_ttl_seconds: number;
  constraints: Record<string, unknown>;
};

export type ListResponse<T> = { items: T[]; total: number };

export type TerminalMode = 'raw_pty' | 'line_buffered';

export type ClipboardPolicy = 'bidirectional' | 'copy_only' | 'paste_only' | 'disabled';

export type SessionRecord = {
  clipboard_policy?: ClipboardPolicy;
  grant_expires_at?: string | null;
  idle_timeout_seconds?: number | null;
  close_reason?: string | null;
  terminal_mode?: TerminalMode;
  lease_id?:string;
  subject_id?:string;
  subject_username?:string;
  asset_name?:string;
  asset_address?:string;
  client_ip?:string;
  pod?:string;
  container?:string;
  k8s_stream_mode?:string;
  recording_ids?:number[];
  id: string;
  asset_id: string;
  account_id: string;
  connector_id: string;
  protocol: string;
  status: string;
  connection_url: string;
  workflow_request_id: string;
  jit_grant_id: string;
  created_at: string;
  updated_at: string;
  closed_at: string | null;
  audit_event_ids: string[];
  graphical_recording_id?: number;
};

export type SessionShare = {
  share_id: string;
  session_id: string;
  participant_user_id: string;
  status: string;
  expires_at: string;
  created_at: string;
  share_token?: string | null;
  permission?: 'readonly' | 'interactive';
  participant_username?: string;
};

export type SessionJoinRecord = {
  join_id: string;
  share_id: string;
  session_id: string;
  participant_user_id: string;
  status: string;
  joined_at: string;
  left_at: string | null;
};

export type ConnectorSummary = {
  id: number;
  name: string;
  environment: string;
  status: string;
};

export type Endpoint = {
  id: string;
  name: string;
  connector_id: number;
  protocol: string;
  status: string;
  created_at: string | null;
};

export type EndpointRule = {
  id: string;
  name: string;
  endpoint_id: string;
  priority: number;
  protocol: string;
  asset_ids: number[];
  zone_ids: number[];
  enabled: boolean;
  created_at: string | null;
};

export type DiagnosticStep = {
  step: 'network' | 'dns' | 'port' | 'auth' | 'permission';
  status: 'ok' | 'warn' | 'fail' | 'skipped';
  duration_ms: number;
  detail: string;
  fix_hint: string | null;
};

export type AssetDiagnosticReport = {
  asset_id: number;
  status: 'ok' | 'warn' | 'fail';
  checked_at: string;
  total_duration_ms: number;
  steps: DiagnosticStep[];
};

export type CommandRisk = 'low' | 'medium' | 'high';

export type SessionCommandEvent = {
  id: number;
  tenant_id: string;
  recording_id: number;
  session_id: string;
  sequence: number;
  command: string;
  exit_code: number | null;
  output_excerpt: string;
  occurred_at: string | null;
  risk_level: CommandRisk;
  blocked: boolean;
};

export type GraphicalRecordingManifest = {
  recording_id: number;
  tenant_id: string;
  status: string;
  storage_uri: string;
  byte_count: number;
  content_sha256: string;
  started_at: string;
  ended_at: string;
};

export type GraphicalAuditMark = {
  offset_ms: number;
  label: string;
  kind: string;
  severity: CommandRisk;
  summary: string;
};

export type GraphicalPlaybackSession = GraphicalRecordingManifest & {
  session_id: string;
  subject_id: string;
  asset_id: string;
  account_id: string;
  protocol: string;
  audit_marks: GraphicalAuditMark[];
};

export type AuditEvent = {
  event_hash?:string;
  previous_event_hash?:string;
  hash_algorithm?:string;
  siem_delivery_status?:string;
  siem_delivery_attempts?:number;
  siem_delivery_error?:string;
  id: string;
  tenant_id: string;
  actor_id: string;
  actor_username: string;
  event_type: string;
  category: string;
  action: string;
  resource_type: string;
  resource_id: string;
  session_id: string | null;
  severity: string;
  message: string | null;
  metadata?: Record<string, unknown> | null;
  sequence_number: number;
  created_at: string;
};

export type AuditListResponse = { items: AuditEvent[]; total: number; limit: number; offset: number };

export type OnlineSession = {
  id: string;
  subject_id: string;
  asset_id: string;
  account_id: string;
  protocol: string;
  status: string;
  client_ip: string;
  created_at: string;
  updated_at: string;
};

export type OnlineSessionListResponse = { items: OnlineSession[]; total: number };

export type LoginSession = {
  sid: string;
  user_id: number;
  username: string;
  method: string;
  ip: string;
  issued_at: string;
  current: boolean;
};

export type LoginSessionListResponse = {
  items: LoginSession[];
  total: number;
  limit: number;
  offset: number;
};

export type AuditReportSummary = {
  tenant_id: string;
  total: number;
  high_or_critical_total: number;
  by_severity: Record<string, number>;
  by_category: Record<string, number>;
  by_siem_delivery_status: Record<string, number>;
};

export type AuditComplianceReport = {
  schema_version: string;
  export_format: string;
  content_type: string;
  download_filename: string;
  tenant_id: string;
  template: string;
  total: number;
  event_ids: string[];
  hash_chain_start: string;
  hash_chain_end: string;
  period_start: string | null;
  period_end: string | null;
  generated_at: string;
  report_signature: string;
  report_signature_algorithm: string;
  report_signature_key_id: string;
  worm_storage_status: string;
  worm_record_id: string;
  worm_sequence_number: number;
  worm_content_hash: string;
};

export type TenantEntityStatus = 'active' | 'disabled' | 'suspended' | 'archived';

export type Organization = {
  id: string;
  tenant_id: string;
  name: string;
  status: string;
  domain: string | null;
  quotas: Record<string, number> | null;
};

export type Team = {
  id: string;
  tenant_id: string;
  organization_id: string;
  name: string;
  status: string;
  quotas: Record<string, number> | null;
};

export type Project = {
  id: string;
  tenant_id: string;
  organization_id: string;
  team_id: string | null;
  name: string;
  status: string;
  quotas: Record<string, number> | null;
};

export type AccountTemplate = {
  id: number;
  name: string;
  protocol: string;
  default_username: string;
};

export type Account = {
  id: number;
  tenant_id: string;
  asset_id: number;
  username: string;
  protocol: string;
  domain?: string | null;
  secret_id: string;
  organization_id: string | null;
  team_id: string | null;
  project_id: string | null;
  status: string;
  rotation_policy: string;
  use_token_request?: boolean;
  token_ttl_seconds?: number;
  template_id?: number | null;
  verify_status?: string;
  last_verify_message_id?: string | null;
  last_gateway_verify_message_id?:string|null;
  credential_type?: string | null;
  gateway_verify_status?: string;
};

export type AccountBackup = {
  id: number;
  account_id: number;
  message_id: string;
  secret_id: string;
  created_at: string;
};

export type AutomationJobRun = {
  message_id: string;
  job_type: string;
  status: string;
  requested_by: string;
  playbook_name: string | null;
  check_mode: boolean | null;
  target_count: number | null;
  error_code: string | null;
  reason?: string | null;
};

export type JobPlaybook = {
  id: number;
  name: string;
  filename: string;
  content: string;
};

export type JobVariable = {
  id: number;
  name: string;
  extra_vars: Record<string, unknown>;
};

export type JobDefinition = {
  id: number;
  name: string;
  kind: 'playbook' | 'adhoc' | string;
  playbook_id: number | null;
  adhoc_module: string;
  adhoc_args: string;
  target_asset_ids: number[];
  extra_var_names: string[];
  runas_account_id: number | null;
  interval_seconds: number | null;
  next_run_at: string | null;
  enabled: boolean;
  check_mode: boolean;
};

export type JobExecution = {
  id: number;
  job_id: number;
  message_id: string;
  status: string;
  requested_by: string;
  error_code: string | null;
  queued_at: string | null;
};

export type CredentialRotation = {
  id: number;
  tenant_id: string;
  account_id: number;
  status: string;
  reason: string;
  requested_by: string;
  scheduled_at: string | null;
};

export type SshCertificateAuthority = {
  id: number;
  tenant_id: string;
  name: string;
  public_key: string;
  status: string;
  validity_seconds: number;
};

export type SshCertificateAuthorityTrustBundleItem = {
  ca_id: number;
  name: string;
  public_key: string;
  trusted_asset_ids: number[];
};

export type SshCertificateAuthorityTrustBundle = {
  items: SshCertificateAuthorityTrustBundleItem[];
  total: number;
};

export type SshCertificate = {
  id: number;
  tenant_id: string;
  ca_id: number;
  asset_id: number;
  account_id: number;
  principal: string;
  public_key: string;
  serial: string;
  certificate_body: string;
  requested_by: string;
  valid_after: string;
  valid_before: string;
  status: string;
  revoked_at: string | null;
  revoke_reason: string | null;
};

export type AssetNode = {
  id: string;
  tenant_id: string;
  parent_id: string | null;
  name: string;
  is_root: boolean;
  ancestor_ids: string[];
};

export type TreeAsset = {
  id: number;
  name: string;
  address: string;
  node_id: string | null;
  location_label: string;
  zone_id?: number | null;
};

export type AssetGrant = {
  id: string;
  tenant_id: string;
  subject_id: string;
  subject_type: 'user' | 'user_group';
  resource_type: string;
  resource_id: string;
  account_id: string;
  protocol: string;
  action: string;
  expires_at: string | null;
  from_ticket: string | null;
  expired: boolean;
  inherited: boolean;
  inherited_from_node_id: string | null;
  inherited_from_node_name: string | null;
};

export type ConnectImpact = {
  lost: Array<{ subject_id: string; asset_id: string; asset_name: string }>;
};
