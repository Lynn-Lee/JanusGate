import { Form, Input } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { DataTable, DetailDrawer, Overlay, RowActions } from '../../ui';
import { Editor } from '../console/Editor';
import { tableState, type QueryState } from '../queries';
import type { JobPlaybook, JobVariable, ListResponse } from '../types';

type Item = JobPlaybook | JobVariable;
type Draft = { name: string; content: string; filename: string };
const preview = (row: Item) => 'content' in row ? row.content : JSON.stringify(row.extra_vars, null, 2);

export function Catalog({ tab, write, creating, close, query }: {
  tab: 'playbooks' | 'variables'; write: boolean; creating: boolean; close: () => void;
  query: QueryState & { data: ListResponse<Item> | null }
}) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { confirmAudited } = useConfirm();
  const [editing, edit] = useState<Item>();
  const [detail, select] = useState<Item>();
  const books = tab === 'playbooks';
  const path = '/api/v1/job-center/' + tab + '/';
  return <>
    <DataTable<Item> rowKey="id" dataSource={query.data?.items} {...tableState(query)}
      empty={{ title: t(books ? 'console.jobs.playbooksEmpty' : 'console.jobs.variablesEmpty') }}
      columns={[
        { title: t('common.table.name'), dataIndex: 'name', className: 'jg-mono' },
        { title: t(books ? 'console.jobs.filename' : 'console.jobs.vars'), render: (_, row) =>
          'filename' in row ? <code>{row.filename}</code> : t('console.jobs.keys', { count: Object.keys(row.extra_vars).length }) },
        { title: t('common.table.summary'), render: (_, row) => <div className="jg-mono jg-summary">
          {'content' in row ? row.content.split('\n')[0] : JSON.stringify(row.extra_vars)}</div> },
        { title: t('common.table.action'), render: (_, row) => <RowActions actions={[
          { label: t('console.jobs.preview'), onClick: () => select(row) },
          ...(write ? [
            { label: t('common.actions.edit'), onClick: () => edit(row) },
            { label: t('common.actions.delete'), danger: true, onClick: () => confirmAudited({
              title: t('common.actions.delete'), description: row.name,
              onConfirm: async ({ reason }) => { await api.delete(path + row.id, reason); query.reload(); }
            }) }
          ] : [])
        ]} /> }
      ]} />
    <Overlay value={detail}>{row => <DetailDrawer title={row.name} width={books ? 600 : 480} onClose={() => select(undefined)}>
      <pre className="jg-job-output jg-mono">{preview(row)}</pre>
    </DetailDrawer>}</Overlay>
    <Overlay value={creating ? null : editing}>{row => <Editor<Draft> width={books ? 600 : 520}
      title={t(row ? 'common.actions.edit' : books ? 'console.jobs.createPlaybook' : 'console.jobs.createVariable')}
      initial={row ? { name: row.name, filename: 'filename' in row ? row.filename : undefined, content: preview(row) } : {}}
      onClose={() => { edit(undefined); close(); }} onSave={async values => {
        const body = books ? values : { name: values.name, extra_vars: JSON.parse(values.content) };
        if (row) await api.patch(path + row.id, body);
        else await api.post(path, body);
        query.reload();
      }}>
      <Form.Item name="name" label={t('common.table.name')} rules={[{ required: true }]}><Input maxLength={books ? 100 : 64} /></Form.Item>
      {books && <Form.Item name="filename" label={t('console.jobs.filename')} rules={[{ required: true }]}><Input maxLength={128} /></Form.Item>}
      <Form.Item name="content" label={books ? 'YAML' : 'JSON'} rules={[{ required: true }, {
        validator: async (_, raw) => {
          if (books || !raw) return;
          try {
            const value = JSON.parse(raw);
            if (value && typeof value === 'object' && !Array.isArray(value)) return;
          } catch { /* Report a localized validation error below. */ }
          throw new Error(t('console.jobs.json'));
        }
      }]}><Input.TextArea rows={books ? 14 : 10} className="jg-mono" /></Form.Item>
    </Editor>}</Overlay>
  </>;
}
