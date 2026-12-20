import { useI18n, type Translate } from '../../i18n';
import { StatusBadge } from '../../ui';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Card, Input, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData, useApiMessage } from '../pageUtils';

export const ADMIN_USER_PAGE_SIZE = 50;

type AdminUser = {
  id: number;
  username: string;
  display_name: string;
  email: string;
  auth_type: string;
  is_active: boolean;
  security_key_count: number;
  mfa_method: string | null;
  mfa_method_after_security_key_clear: string | null;
};

type AdminUserList = {
  items: AdminUser[];
  total: number;
  limit: number;
  offset: number;
};

const SOURCE_LABEL: Record<string, string> = {
  ldap: 'LDAP',
  oidc: 'OIDC',
  oauth2: 'OAuth2',
  saml: 'SAML',
  cas: 'CAS',
  radius: 'RADIUS'
};

function blank(value: string): string {
  return value.trim() ? value : '—';
}

function nowrapCell() {
  return { style: { whiteSpace: 'nowrap' as const } };
}

function sourceLabel(authType: string, t: Translate) {
  if (authType === 'local') {
    return t('console.users.local');
  }
  return <Tag>{SOURCE_LABEL[authType] ?? authType}</Tag>;
}

/** 只展示接口给出的当前方式，不在浏览器里重算优先级。 */
function mfaLabel(user: AdminUser, t: Translate): string {
  if (user.mfa_method === 'security_key') {
    return t('console.users.keys', { count: user.security_key_count });
  }
  if (user.mfa_method === 'totp') {
    return 'TOTP';
  }
  if (user.mfa_method === 'sms') {
    return t('console.audit.sms');
  }
  if (user.mfa_method === 'email') {
    return t('console.audit.email');
  }
  return '—';
}

function fallbackSentence(method: string | null, t: Translate): string {
  if (method === 'totp') {
    return t('console.users.totp');
  }
  if (method === 'sms') {
    return t('console.users.sms');
  }
  if (method === 'email') {
    return t('console.users.email');
  }
  return t('console.users.noMfa');
}

export function AdminUserPanels() {
  const { t } = useI18n();
  const { api, user } = useAuth();
  const { confirmLocal } = useConfirm();
  const messages = useApiMessage();
  const [page, setPage] = useState(1);
  const [draft, setDraft] = useState('');
  const [q, setQ] = useState('');
  const users = useApiData(
    () => {
      const params = new URLSearchParams({
        limit: String(ADMIN_USER_PAGE_SIZE),
        offset: String((page - 1) * ADMIN_USER_PAGE_SIZE)
      });
      if (q) {
        params.set('q', q);
      }
      return api.get<AdminUserList>(`/api/v1/admin/users/?${params.toString()}`);
    },
    [page, q]
  );

  const confirmClear = (record: AdminUser) => {
    void confirmLocal({
      title: t('console.users.clearKeys'),
      severity: 'critical', requireMatchText: record.username,
      description: (
        <div>
          <div>
            {t('console.users.clearHint', { name: record.username, count: record.security_key_count })}
          </div>
          <div>{fallbackSentence(record.mfa_method_after_security_key_clear, t)}</div>
          <Typography.Text type="secondary">{t('console.users.identity')}</Typography.Text>
        </div>
      ),
      okText: t('console.users.clear'),
      onConfirm: async () => {
        try {
          await api.post(`/api/v1/admin/users/${record.id}/security-keys/clear`, { confirm: true });
          messages.success(t('console.users.cleared'));
          users.reload();
        } catch {
          throw new Error(t('console.users.failed'));
        }
      }
    });
  };

  const columns: ColumnsType<AdminUser> = [
    {
      title: t('common.table.username'),
      dataIndex: 'username',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (username: string, record) => (
        <Space size={4}>
          <span>{username}</span>
          {user?.id === record.id ? <Typography.Text type="secondary">{t('console.users.self')}</Typography.Text> : null}
        </Space>
      )
    },
    {
      title: t('console.users.display'),
      dataIndex: 'display_name',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (value: string) => blank(value)
    },
    {
      title: t('console.users.mail'),
      dataIndex: 'email',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (value: string) => blank(value)
    },
    {
      title: t('console.assets.source'),
      dataIndex: 'auth_type',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (value: string) => sourceLabel(value, t)
    },
    {
      title: t('common.table.status'),
      dataIndex: 'is_active',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (active: boolean) => (<StatusBadge status={active ? 'in_use' : 'disabled'} />)
    },
    {
      title: t('console.audit.secondFactor'),
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (_: unknown, record) => mfaLabel(record, t)
    },
    {
      title: t('common.table.action'),
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (_: unknown, record) =>
        record.security_key_count >= 1 && user?.id !== record.id ? (
          <Button type="link" danger onClick={() => confirmClear(record)}>
            {t('console.users.clearKeys')}
          </Button>
        ) : null
    }
  ];

  const items = users.data?.items ?? [];
  const emptyText = q ? t('console.users.noMatches') : t('console.users.none');

  return (
    <Card title={t('common.table.user')} className="jg-span-grid">
      <Input.Search
        allowClear
        placeholder={t('console.users.search')}
        value={draft}
        onChange={(event) => {
          const next = event.target.value;
          setDraft(next);
          if (next === '') {
            setQ('');
            setPage(1);
          }
        }}
        onSearch={(value) => {
          setQ(value.trim());
          setPage(1);
        }}
        style={{ maxWidth: 360, marginBottom: 16 }}
      />
      {users.loading ? <LoadingState /> : null}
      {users.error ? <ErrorState message={users.error} requestId={users.requestId} onRetry={users.reload} /> : null}
      {!users.loading && !users.error ? (
        <Table
          rowKey="id"
          dataSource={items}
          columns={columns}
          scroll={{ x: 'max-content' }}
          locale={{ emptyText }}
          pagination={{
            current: page,
            pageSize: ADMIN_USER_PAGE_SIZE,
            total: users.data?.total ?? 0,
            showSizeChanger: false,
            hideOnSinglePage: true,
            onChange: (next) => setPage(next)
          }}
        />
      ) : null}
    </Card>
  );
}
