import { useI18n } from '../i18n';
import { statusKey } from './statuses';

export type StatusTone = 'success' | 'warning' | 'danger' | 'info' | 'neutral';

export type StatusDomain =
  | 'session'
  | 'workflow'
  | 'ticket_step'
  | 'grant'
  | 'account'
  | 'verify'
  | 'host_key'
  | 'ssh_ca'
  | 'ssh_cert'
  | 'job'
  | 'audit_severity'
  | 'audit_result'
  | 'tenancy'
  | 'generic';

export interface StatusBadgeProps {
  /** 后端原始状态枚举值（大小写不敏感） */
  status: string | boolean | null | undefined;
  /** 业务域，用于消歧同名状态（如 active 在会话与组织下的译名不同） */
  domain?: StatusDomain;
  /** 可选覆盖语义色 */
  tone?: StatusTone;
  /** 可选覆盖展示文案 */
  label?: string;
  size?: 'sm' | 'md';
  /** 是否对进行中态启用呼吸点 */
  pulse?: boolean;
}

export function StatusBadge({ status, domain = 'generic', tone, label, size = 'sm', pulse }: StatusBadgeProps) {
  const { t } = useI18n();
  const value = String(status ?? (domain === 'verify' ? 'unverified' : '—'));
  const match = statusKey(domain, value);
  return (
    <span className="jg-status" data-size={size} data-tone={tone ?? match?.tone ?? 'neutral'} data-pulse={pulse}>
      {label ?? (match ? t(match.key) : value)}
    </span>
  );
}
