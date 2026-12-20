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
      toast.success('已撤销临时证书');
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
              { title: '有效期', dataIndex: 'validity_seconds', render: (value: number) => `${value}s` },
              { title: '公钥', dataIndex: 'public_key', ellipsis: true }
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
                title: '受信资产',
                dataIndex: 'trusted_asset_ids',
                render: (ids: number[]) => t('console.ca.assets', { total: ids.length })
              },
              { title: '公钥', dataIndex: 'public_key', ellipsis: true }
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
              { title: '签发人', dataIndex: 'requested_by' },
              { title: '有效期至', dataIndex: 'valid_before', render: value => <TimeText value={value} /> },
              {
                title: t('common.table.action'), fixed: 'right',
                render: (_: unknown, record: SshCertificate) => (
                  <Button
                    type="link" size="small" danger icon={<StopOutlined aria-hidden />}
                    aria-label={`撤销证书 ${record.serial}`}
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
