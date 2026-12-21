import { Button, Card, Statistic, Typography, Input, Progress, Tooltip } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { PageHeader, StatusBadge } from '../../ui';
import { useApiMessage } from '../pageUtils';
import { useResource } from '../queries';
import { QueryBlock } from '../QueryBlock';
import { GovernanceReportCard } from '../settings/ReportCard';
import { SqlReportPanel } from '../settings/SqlReportPanel';
import { canReadReports, canWriteReports } from '../settings/permissions';
import { download } from '../download';
import type { AuditComplianceReport, AuditReportSummary } from '../types';

type Top = { id: string; total: number };
type Trends = { daily: { date: string; total: number; high_critical: number }[]; top_actors: Top[]; top_assets: Top[] };
function Bars({ items }: { items: Record<string, number> }) {
  const total = Object.values(items).reduce((sum, n) => sum + n, 0);
  return Object.entries(items)
    .sort((a, b) => b[1] - a[1])
    .map(([key, n]) => (
      <div key={key}>
        {key} · {n} ({Math.round((100 * n) / (total || 1))}%)
        <Progress
          aria-label={key}
          percent={(100 * n) / (total || 1)}
          size="small"
          showInfo={false}
          strokeColor="var(--jg-brand-primary)"
          trailColor="var(--jg-bg-hover)"
        />
      </div>
    ));
}
export default function AuditReportsPage() {
  const { api, user } = useAuth(),
    { t } = useI18n(),
    msg = useApiMessage();
  const summary = useResource<AuditReportSummary>('/api/v1/audits/reports/summary');
  const trends = useResource<Trends>('/api/v1/audits/reports/trends?days=30');
  const [report, setReport] = useState<AuditComplianceReport>(),
    [template, setTemplate] = useState('soc2-access'),
    [busy, setBusy] = useState(false);
  const data = summary.data;
  const daily = trends.data?.daily ?? [];
  const peak = Math.max(1, ...daily.map((d) => d.total));
  const generate = async () => {
    setBusy(true);
    try {
      const r = await api.get<AuditComplianceReport>(
        '/api/v1/audits/reports/compliance?template=' + encodeURIComponent(template)
      );
      setReport(r);
      download(new Blob([JSON.stringify(r, null, 2)], { type: r.content_type }), r.download_filename);
      msg.success(t('console.audit.downloaded'));
    } catch (e) {
      msg.error(e);
    } finally {
      setBusy(false);
    }
  };
  return (
    <section className="jg-page jg-w2b">
      <PageHeader
        title={t('console.audit.reports.title')}
        actions={
          <Button
            onClick={() =>
              void api
                .getBlob('/api/v1/audits/events/export?format=csv')
                .then((b) => download(b, 'events.csv'))
                .catch(msg.error)
            }
          >
            {t('console.audit.csv')}
          </Button>
        }
      />
      <QueryBlock query={summary}>
        {data && (
          <>
            <div className="jg-w2b-metrics">
              <Card>
                <Statistic title={t('console.audit.total')} value={data.total} />
              </Card>
              <Card>
                <Statistic
                  title={t('console.audit.high')}
                  value={data.high_or_critical_total}
                  valueStyle={{ color: 'var(--jg-danger-fg)' }}
                />
              </Card>
              <Card title="SIEM">
                {['delivered', 'failed', 'dead_letter'].map((k) => (
                  <div key={k}>
                    <StatusBadge domain="audit_result" status={k} /> {data.by_siem_delivery_status?.[k] || 0}
                  </div>
                ))}
              </Card>
              <Card title={t('console.audit.signature')}>
                {report ? <StatusBadge status={report.worm_storage_status} /> : '—'}
              </Card>
            </div>
            <div className="jg-w2b-grid">
              <Card title={t('console.audit.reports.bySeverity')}>
                <Bars items={data.by_severity || {}} />
              </Card>
              <Card title={t('console.audit.reports.byCategory')}>
                <Bars items={data.by_category || {}} />
              </Card>
            </div>
          </>
        )}
      </QueryBlock>
      <QueryBlock query={trends}>
        {trends.data?.daily && (
          <>
            <Card title={t('console.audit.trend')}>
              <div className="jg-trend">
                {daily.map((row) => {
                  const label = [row.date, t('console.audit.total') + ' ' + row.total,
                    t('console.audit.high') + ' ' + row.high_critical].join(' · ');
                  return (
                    <Tooltip key={row.date} title={label} trigger={['hover', 'focus', 'click']}>
                      <div role="img" tabIndex={0} aria-label={label}>
                        <span style={/* jg-dynamic-style */ { height: (row.total * 100) / peak + '%' }}>
                          <span style={/* jg-dynamic-style */ { height: (row.high_critical * 100) / (row.total || 1) + '%' }} />
                        </span>
                      </div>
                    </Tooltip>
                  );
                })}
              </div>
              <div className="jg-row jg-trend-key">
                {daily[0]?.date} — {daily.at(-1)?.date}
                <span>{t('console.audit.total')}</span>
                <span className="jg-w2b-danger">{t('console.audit.high')}</span>
              </div>
            </Card>
            <div className="jg-w2b-grid">
              {(['top_actors', 'top_assets'] as const).map((key) => (
                <Card key={key} title={t(key === 'top_assets' ? 'console.audit.topAssets' : 'console.audit.topActors')}>
                  <Bars items={Object.fromEntries((trends.data?.[key] ?? []).map((x) => [x.id, x.total]))} />
                </Card>
              ))}
            </div>
          </>
        )}
      </QueryBlock>
      <Card title={t('console.audit.compliance')}>
        <div className="jg-row">
          <Input
            className="jg-template"
            aria-label={t('console.accounts.template')}
            value={template}
            onChange={(e) => setTemplate(e.target.value)}
            maxLength={80}
          />
          <Button type="primary" disabled={template.trim().length < 3} loading={busy} onClick={() => void generate()}>
            {t('console.audit.download')}
          </Button>
        </div>
        {report && (
          <>
            <p>
              WORM · {report.worm_record_id} · {report.report_signature_algorithm}
            </p>
            <Typography.Paragraph copyable>{report.report_signature}</Typography.Paragraph>
            <pre className="jg-preview">
              {report.hash_chain_start} → {report.hash_chain_end}
            </pre>
          </>
        )}
      </Card>
      {canReadReports(!!user?.is_superuser, user?.permissions ?? []) && (
        <>
          <GovernanceReportCard />
          <SqlReportPanel canWrite={canWriteReports(!!user?.is_superuser, user?.permissions ?? [])} />
        </>
      )}
    </section>
  );
}
