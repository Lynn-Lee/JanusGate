import { DataTable, PageHeader, StatusBadge } from '../ui';
import { useI18n } from '../i18n';
import { Card, Tag } from 'antd';
import { useAuth } from '../auth/AuthContext';
import { useApiData } from './pageUtils';
import type { ListResponse, Organization, Project, Team } from './types';

export function TenancyPage() {
  const { t } = useI18n();
  const { api } = useAuth();
  const organizations = useApiData(
    () => api.get<ListResponse<Organization>>('/api/v1/tenancy/organizations'),
    []
  );
  const teams = useApiData(() => api.get<ListResponse<Team>>('/api/v1/tenancy/teams'), []);
  const projects = useApiData(() => api.get<ListResponse<Project>>('/api/v1/tenancy/projects'), []);
  return (
    <section className="jg-page">
      <PageHeader title={t('nav.menu.tenancy')} subtitle={t('console.tenancy.subtitle')} tags={<>
        <Tag>{t('console.tenancy.org')} {organizations.data?.total ?? 0}</Tag>
        <Tag>{t('console.tenancy.team')} {teams.data?.total ?? 0}</Tag>
        <Tag>{t('console.tenancy.project')} {projects.data?.total ?? 0}</Tag>
      </>} />
      <div className="jg-card-grid">
        <Card title={t('console.tenancy.org')}>
          <DataTable
            rowKey="id" dataSource={organizations.data?.items ?? []}
            loading={organizations.loading} error={organizations.error} errorRequestId={organizations.requestId} onRefresh={organizations.reload}
            columns={[
              { title: t('common.table.name'), dataIndex: 'name' },
              { title: 'ID', dataIndex: 'id' },
              { title: t('common.table.tenant'), dataIndex: 'tenant_id' },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="tenancy" status={value} /> }
            ]}
          />
        </Card>

        <Card title={t('console.tenancy.team')}>
          <DataTable
            rowKey="id" dataSource={teams.data?.items ?? []}
            loading={teams.loading} error={teams.error} errorRequestId={teams.requestId} onRefresh={teams.reload}
            columns={[
              { title: t('common.table.name'), dataIndex: 'name' },
              { title: 'ID', dataIndex: 'id' },
              { title: t('console.tenancy.org'), dataIndex: 'organization_id' },
              { title: t('common.table.tenant'), dataIndex: 'tenant_id' }
            ]}
          />
        </Card>

        <Card title={t('console.tenancy.project')}>
          <DataTable
            rowKey="id" dataSource={projects.data?.items ?? []}
            loading={projects.loading} error={projects.error} errorRequestId={projects.requestId} onRefresh={projects.reload}
            columns={[
              { title: t('common.table.name'), dataIndex: 'name' },
              { title: 'ID', dataIndex: 'id' },
              { title: t('console.tenancy.org'), dataIndex: 'organization_id' },
              { title: t('console.tenancy.team'), dataIndex: 'team_id', render: (value: string | null) => value ?? t('common.table.unbound') },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="tenancy" status={value} /> }
            ]}
          />
        </Card>
      </div>
    </section>
  );
}
