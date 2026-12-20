import { DataTable, PageHeader, StatusBadge, TimeText } from '../ui';
import { useI18n } from '../i18n';
import { useConfirm } from '../hooks/useConfirm';
import { Button, Card, Tag } from 'antd';
import { StopOutlined } from '@ant-design/icons';
import { useAuth } from '../auth/AuthContext';
import { useApiData, useApiMessage } from './pageUtils';
import type {
  ListResponse,
  SshCertificate,
  SshCertificateAuthority,
  SshCertificateAuthorityTrustBundle
} from './types';

export function SshCaPage() {
  const { t } = useI18n();
  const { api } = useAuth();
  const toast = useApiMessage();
  const authorities = useApiData(
    () => api.get<ListResponse<SshCertificateAuthority>>('/api/v1/ssh-certificate-authorities/'),
    []
  );
  const trustBundle = useApiData(
    () => api.get<SshCertificateAuthorityTrustBundle>('/api/v1/ssh-certificate-authorities/trust-bundle'),
    []
  );
  const certificates = useApiData(
    () => api.get<ListResponse<SshCertificate>>('/api/v1/ssh-certificates/'),
    []
  );

  const { confirm } = useConfirm();
  const revokeCertificate = (certificate: SshCertificate) => confirm({
    title: t('console.ca.revoke'), description: t('console.ca.impact'),
    severity: 'danger', reasonMode: 'required', impacts: [String(certificate.serial), certificate.principal],
    okText: t('common.actions.revoke'),
    onConfirm: async ({ reason }) => {
      await api.post<SshCertificate>(`/api/v1/ssh-certificates/${certificate.id}/revoke`, { reason });
      toast.success(t('console.ca.revoked'));
      certificates.reload();
    }
  });

  return (
    <section className="jg-page">
      <PageHeader title={t('nav.menu.ca')} tags={<>
        <Tag>{t('console.ca.count', { total: authorities.data?.total ?? 0 })}</Tag>
        <Tag>{t('console.ca.certCount', { total: certificates.data?.total ?? 0 })}</Tag>
      </>} />
      <div className="jg-card-grid">
        <Card title={t('console.ca.title')}>
          <DataTable
            rowKey="id" dataSource={authorities.data?.items ?? []}
            loading={authorities.loading} error={authorities.error} errorRequestId={authorities.requestId} onRefresh={authorities.reload}
            columns={[
              { title: t('common.table.name'), dataIndex: 'name' },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="ssh_ca" status={value} /> },
              { title: t('console.ca.validity'), dataIndex: 'validity_seconds', render: (value: number) => `${value}s` },
              { title: t('console.ca.key'), dataIndex: 'public_key', ellipsis: true }
            ]}
          />
        </Card>

        <Card title={t('console.ca.bundle')}>
          <DataTable
            rowKey="ca_id" dataSource={trustBundle.data?.items ?? []}
            loading={trustBundle.loading} error={trustBundle.error} errorRequestId={trustBundle.requestId} onRefresh={trustBundle.reload}
            columns={[
              { title: 'CA', dataIndex: 'ca_id', render: (value: number) => `CA #${value}` },
              {
                title: t('console.ca.trusted'),
                dataIndex: 'trusted_asset_ids',
                render: (ids: number[]) => t('console.ca.assets', { total: ids.length })
              },
              { title: t('console.ca.key'), dataIndex: 'public_key', ellipsis: true }
            ]}
          />
        </Card>

        <Card title={t('console.ca.certs')}>
          <DataTable
            rowKey="id" dataSource={certificates.data?.items ?? []}
            loading={certificates.loading} error={certificates.error} errorRequestId={certificates.requestId} onRefresh={certificates.reload}
            columns={[
              { title: t('console.ca.serial'), dataIndex: 'serial' },
              { title: t('console.ca.principal'), dataIndex: 'principal' },
              { title: t('common.table.account'), dataIndex: 'account_id' },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="ssh_cert" status={value} /> },
              { title: t('console.ca.issuer'), dataIndex: 'requested_by' },
              { title: t('console.ca.until'), dataIndex: 'valid_before', render: value => <TimeText value={value} /> },
              {
                title: t('common.table.action'), fixed: 'right',
                render: (_: unknown, record: SshCertificate) => (
                  <Button
                    type="link" size="small" danger icon={<StopOutlined aria-hidden />}
                    aria-label={t('console.ca.revokeSerial', { serial: record.serial })}
                    disabled={record.status !== 'issued'}
                    onClick={() => void revokeCertificate(record)}
                  >
                    {t('common.actions.revoke')}
                  </Button>
                )
              }
            ]}
          />
        </Card>
      </div>
    </section>
  );
}
