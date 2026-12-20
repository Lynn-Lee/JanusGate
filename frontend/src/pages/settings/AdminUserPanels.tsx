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

function sourceLabel(authType: string) {
  if (authType === 'local') {
    return '本地';
  }
  return <Tag>{SOURCE_LABEL[authType] ?? authType}</Tag>;
}

/** 只展示接口给出的当前方式，不在浏览器里重算优先级。 */
function mfaLabel(user: AdminUser): string {
  if (user.mfa_method === 'security_key') {
    return `安全密钥 ×${user.security_key_count}`;
  }
  if (user.mfa_method === 'totp') {
    return 'TOTP';
  }
  if (user.mfa_method === 'sms') {
    return '短信';
  }
  if (user.mfa_method === 'email') {
    return '邮件';
  }
  return '—';
}

function fallbackSentence(method: string | null): string {
  if (method === 'totp') {
    return '清除后，该用户登录将改用 TOTP 验证。';
  }
  if (method === 'sms') {
    return '清除后，该用户登录将改用短信验证。';
  }
  if (method === 'email') {
    return '清除后，该用户登录将改用邮件验证。';
  }
  return '清除后该用户将没有二次验证。';
}

export function AdminUserPanels() {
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
      title: '清除安全密钥',
      severity: 'critical', requireMatchText: record.username,
      description: (
        <div>
          <div>
            将清除 {record.username} 的 {record.security_key_count} 把安全密钥。
          </div>
          <div>{fallbackSentence(record.mfa_method_after_security_key_clear)}</div>
          <Typography.Text type="secondary">请先确认对方身份。</Typography.Text>
        </div>
      ),
      okText: '清除',
      onConfirm: async () => {
        try {
          await api.post(`/api/v1/admin/users/${record.id}/security-keys/clear`, { confirm: true });
          messages.success('已清除');
          users.reload();
        } catch {
          throw new Error('清除失败');
        }
      }
    });
  };

  const columns: ColumnsType<AdminUser> = [
    {
      title: '用户名',
      dataIndex: 'username',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (username: string, record) => (
        <Space size={4}>
          <span>{username}</span>
          {user?.id === record.id ? <Typography.Text type="secondary">（你）</Typography.Text> : null}
        </Space>
      )
    },
    {
      title: '显示名',
      dataIndex: 'display_name',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (value: string) => blank(value)
    },
    {
      title: '邮箱',
      dataIndex: 'email',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (value: string) => blank(value)
    },
    {
      title: '来源',
      dataIndex: 'auth_type',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (value: string) => sourceLabel(value)
    },
    {
      title: '状态',
      dataIndex: 'is_active',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (active: boolean) => (<StatusBadge status={active ? 'in_use' : 'disabled'} />)
    },
    {
      title: '二次验证',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (_: unknown, record) => mfaLabel(record)
    },
    {
      title: '操作',
      onHeaderCell: nowrapCell,
      onCell: nowrapCell,
      render: (_: unknown, record) =>
        record.security_key_count >= 1 && user?.id !== record.id ? (
          <Button type="link" danger onClick={() => confirmClear(record)}>
            清除安全密钥
          </Button>
        ) : null
    }
  ];

  const items = users.data?.items ?? [];
  const emptyText = q ? '没有匹配的用户' : '还没有用户';

  return (
    <Card title="用户" className="jg-span-grid">
      <Input.Search
        allowClear
        placeholder="搜索用户名、显示名或邮箱"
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
