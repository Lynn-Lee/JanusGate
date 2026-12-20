import { CheckOutlined, DownOutlined, LogoutOutlined, UserOutlined } from '@ant-design/icons';
import { Avatar, Button, Dropdown, Tag } from 'antd';
import { useNavigate } from 'react-router-dom';
import { useAuth, type UserMe } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { usePreferences } from '../../theme/Preferences';

export function UserMenu({ user }: { user: UserMe }) {
  const { logout } = useAuth();
  const { t } = useI18n();
  const navigate = useNavigate();
  const { density, setDensity } = usePreferences();
  const name = user.display_name || user.username;
  const role = user.is_superuser ? 'super' : user.permissions?.includes('admin') ? 'admin'
    : user.menu_permissions?.includes('audits') ? 'audit' : 'member';
  return (
    <Dropdown trigger={['click']} placement="bottomRight" menu={{ items: [
      { key: 'info', disabled: true, label: <div className="jg-user-info">
        <strong>{name}</strong><div>{user.email}</div><Tag>{t(`nav.user.${role}`)}</Tag>
      </div> },
      { key: 'profile', label: t('nav.menu.profile'), icon: <UserOutlined aria-hidden />, onClick: () => navigate('/workspace/profile') },
      { key: 'density', type: 'group', label: t('nav.preferences.density'), children:
        (['default', 'compact'] as const).map(key => ({
          key, label: t(`nav.preferences.${key}`), extra: density === key ? <CheckOutlined /> : null, onClick: () => setDensity(key)
        })) },
      { type: 'divider' },
      { key: 'logout', label: t('nav.user.logout'), icon: <LogoutOutlined aria-hidden />,
        onClick: () => { void logout().finally(() => navigate('/login', { replace: true })); } }
    ] }}>
      <Button type="text" className="jg-user" aria-label={t('nav.user.menu')}>
        <Avatar size={28}>{name?.slice(0, 1).toUpperCase()}</Avatar>
        <span className="jg-user-name">{name}</span><DownOutlined />
      </Button>
    </Dropdown>
  );
}
