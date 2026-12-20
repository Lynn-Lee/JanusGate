import { ApartmentOutlined } from '@ant-design/icons';
import { useI18n } from '../i18n';
import { Select, Typography } from 'antd';
import { useState } from 'react';
import { useAuth } from '../auth/AuthContext';

// E-5d：顶栏组织切换器。显示当前激活组织、列出可访问组织；切换成功后由
// AuthContext 刷新 /auth/me 更新权限/菜单/当前组织，AppShell 以激活组织为 key
// 重挂载内容触发页面数据刷新。单个组织时禁用切换，无可访问组织时不渲染。
// 错误 role="alert"、加载 role="status"，切换器可访问名称 aria-label="切换当前组织"。
export function OrganizationSwitcher() {
  const { t } = useI18n();
  const { user, switchOrganization } = useAuth();
  const [switching, setSwitching] = useState(false);
  const [error, setError] = useState('');

  const organizations = user?.organizations ?? [];
  const active = user?.active_organization_id ?? null;

  if (organizations.length === 0) {
    return null;
  }

  const options = organizations.map((org) => ({ value: org.id, label: org.name }));

  const handleChange = (value: string) => {
    if (value === active || switching) {
      return;
    }
    setSwitching(true);
    setError('');
    switchOrganization(value)
      .catch(() => {
        setError(t('nav.org.failed'));
      })
      .finally(() => {
        setSwitching(false);
      });
  };

  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 8 }}>
      <Select
        aria-label={t('nav.org.switch')}
        prefix={<ApartmentOutlined />}
        className="jg-org"
        value={active ?? undefined}
        options={options}
        loading={switching}
        // 单组织且已激活该组织时禁用；单组织但无激活组织（如仅绑定可达、归属为空）
        // 仍允许选择切换到该组织；多组织始终可切换。
        disabled={switching || (organizations.length <= 1 && active !== null)}
        placeholder={t('nav.org.none')}
        onChange={handleChange}
      />
      {switching && (
        <span role="status" className="jg-visually-hidden">
          {t('nav.org.switching')}
        </span>
      )}
      {error && (
        <Typography.Text type="danger" role="alert">
          {error}
        </Typography.Text>
      )}
    </span>
  );
}
