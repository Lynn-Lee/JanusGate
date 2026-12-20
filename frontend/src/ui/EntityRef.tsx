import {
  ApartmentOutlined, AppstoreOutlined, CloudServerOutlined, CodeOutlined, DesktopOutlined,
  FileProtectOutlined, KeyOutlined, ProjectOutlined, SafetyCertificateOutlined, TeamOutlined, UserOutlined, VideoCameraOutlined
} from '@ant-design/icons';
import { Tooltip } from 'antd';
import { Link } from 'react-router-dom';
import { CopyId } from './CopyId';

export type EntityKind =
  | 'platform'
  | 'role'
  | 'asset'
  | 'account'
  | 'user'
  | 'user_group'
  | 'session'
  | 'request'
  | 'grant'
  | 'job'
  | 'recording'
  | 'ca'
  | 'cert'
  | 'org'
  | 'project';

export interface EntityRefProps {
  kind: EntityKind;
  id: string | number | null | undefined;
  /** 主展示名称；缺省时自动以短 ID 作为主展示 */
  name?: string | null;
  /** 副标签（如资产 IP 或协议） */
  meta?: string | null;
  /** 是否展示短 ID 胶囊，默认当 name 存在时为 false、无 name 时展示完整/短 ID */
  showId?: boolean;
  /** 是否支持一键复制完整 ID，默认 true */
  copyable?: boolean;
  /** 点击跳转路由 */
  to?: string;
  onClick?: () => void;
}

const icons = {
  platform: AppstoreOutlined, role: SafetyCertificateOutlined,
  asset: CloudServerOutlined, account: KeyOutlined, user: UserOutlined, user_group: TeamOutlined,
  session: DesktopOutlined, request: FileProtectOutlined, grant: KeyOutlined, job: CodeOutlined,
  recording: VideoCameraOutlined, ca: SafetyCertificateOutlined, cert: SafetyCertificateOutlined,
  org: ApartmentOutlined, project: ProjectOutlined
};

export function EntityRef({ kind, id, name, meta, showId = !name, copyable = true, to, onClick }: EntityRefProps) {
  const Icon = icons[kind];
  const shortId = id == null ? '—' : typeof id === 'number' ? '#' + id : id.slice(0, 8);
  const title = name || shortId;
  return (
    <span className="jg-entity">
      <Icon aria-hidden />
      <Tooltip title={[name, id].filter(v => v != null).join(' · ')}>
        {to ? <Link to={to} onClick={onClick}>{title}</Link> : onClick
          ? <button type="button" onClick={onClick}>{title}</button> : name ? <span>{title}</span> : <code>{title}</code>}
      </Tooltip>
      {meta && <small>{meta}</small>}
      {name && showId && id != null && <code>{shortId}</code>}
      {copyable && id != null && <CopyId id={id} />}
    </span>
  );
}
