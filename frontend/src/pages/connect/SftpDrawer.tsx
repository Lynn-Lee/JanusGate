import { useEffect, useRef, useState } from 'react';
import { Alert, Breadcrumb, Button, Drawer, Input, Modal, Progress, Select, Tooltip } from 'antd';
import { ArrowUpOutlined, DeleteOutlined, DownloadOutlined, EditOutlined, FileOutlined, FolderOutlined, ReloadOutlined } from '@ant-design/icons';
import { useAuth } from '../../auth/AuthContext';
import type { ApiError } from '../../api/client';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { DataState } from '../../ui';
import { useResource } from '../queries';
import type { Directory, Entry, Transfer } from './sftpTypes';

const join = (path: string, name: string) => path.replace(/\/$/, '') + '/' + name;
const bytes = (n: number) => new Intl.NumberFormat(undefined, { style: 'unit', unit: 'byte', notation: 'compact' }).format(n);
type Props = { open: boolean; connected: boolean; sessionId: string; onClose: () => void };

export function SftpDrawer({ open, connected, sessionId, onClose }: Props) {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const { confirmAudited } = useConfirm();
  const mobile = useMedia('(max-width: 767px)');
  const [path, setPath] = useState('/');
  const [q, search] = useState('');
  const [sort, setSort] = useState<'name' | 'size' | 'mtime'>('name');
  const [error, setError] = useState<string>();
  const [drag, setDrag] = useState(false);
  const [form, setForm] = useState<{ entry?: Entry; dir: string }>();
  const [name, setName] = useState('');
  const [saving, setSaving] = useState(false);
  const [queue, setQueue] = useState<Transfer[]>([]);
  const controllers = useRef(new Map<number, AbortController>());
  const counter = useRef(0);
  const input = useRef<HTMLInputElement>(null);
  const [revision, refresh] = useState(0);
  const base = '/api/v1/sessions/' + encodeURIComponent(sessionId) + '/sftp/';
  const listing = useResource<Directory>(open && connected && base + 'list?path=' + encodeURIComponent(path), revision);
  const data = listing.data?.path === path ? listing.data : null;
  const offline = !connected || [409,410].includes(listing.failure?.status ?? 0);
  const disabled = offline || listing.loading || !!listing.error || !data;
  const readonly = disabled || data?.readonly !== false;
  const limit = data?.max_upload_bytes ?? 100 * 1024 * 1024;
  const entries = [...data?.entries ?? []].filter(e => e.name.toLowerCase().includes(q.toLowerCase()))
    .sort((a, b) => Number(b.is_dir) - Number(a.is_dir) || (sort === 'name' ? a.name.localeCompare(b.name) : (b[sort] ?? 0) - (a[sort] ?? 0)));
  const parts = path.split('/').filter(Boolean);
  const go = (next: string) => { setPath(next); search(''); setError(undefined); };
  const reload = () => refresh(n => n + 1);
  useEffect(() => {
    const pending = controllers.current;
    const cancel = () => pending.forEach(controller => controller.abort());
    if (!connected) {
      cancel();
      setForm(undefined);
    }
    return cancel;
  }, [connected]);
  function failure(e: unknown) {
    const { status, detail } = e as ApiError;
    if (status === 413) return t('connect.sftp.fileTooLarge', { limit: bytes(limit) });
    if (status === 403) return t('connect.sftp.permissionDenied');
    if (detail === 'SFTP_ALREADY_EXISTS') return t('connect.sftp.conflict');
    if (status === 409 || status === 410) return t('connect.sftp.disconnected');
    if (status === 501 || (status === 404 && detail !== 'SFTP_NOT_FOUND')) return t('connect.sftp.unavailable');
    return t('connect.sftp.failed');
  }

  async function transfer(item: Pick<Transfer, 'path' | 'file' | 'name' | 'size'>, retry?: number) {
    if (disabled || (item.file && readonly)) return;
    const id = retry ?? ++counter.current;
    const controller = new AbortController();
    const start = performance.now();
    const task: Transfer = { ...item, id, sent: 0, rate: 0, state: 'active', error: undefined };
    setQueue(old => [task, ...old.filter(row => row.id !== id)]);
    const update = (change: Partial<Transfer>) => setQueue(old => old.map(row => row.id === id ? { ...row, ...change } : row));
    if (item.size > limit) {
      update({ state: 'failed', error: failure({ status: 413 }) });
      return;
    }
    controllers.current.set(id, controller);
    try {
      const url = base + (item.file ? 'upload' : 'download') + '?path=' + encodeURIComponent(item.path);
      const blob = await api.transfer(url, item.file, controller.signal, fraction => {
        const sent = Math.round(item.size * fraction);
        update({ sent, rate: sent * 1000 / Math.max(1, performance.now() - start) });
      });
      if (!item.file) {
        const link = document.createElement('a');
        link.href = URL.createObjectURL(blob);
        link.download = item.name;
        link.click();
        window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      } else reload();
      update({ state: 'complete', sent: item.size, file: undefined, rate: item.size * 1000 / Math.max(1, performance.now() - start) });
    } catch (e) {
      if ([409, 410].includes((e as ApiError).status)) reload();
      update(controller.signal.aborted ? { state: 'cancelled' } : { state: 'failed', error: failure(e) });
    } finally { controllers.current.delete(id); }
  }
  const upload = (files: FileList | null) => {
    for (const file of Array.from(files ?? [])) void transfer({ name: file.name, size: file.size, file, path: join(path, file.name) });
  };
  const edit = (entry?: Entry) => { setName(entry?.name ?? ''); setForm({ entry, dir: path }); setError(undefined); };
  async function save() {
    if (!form || readonly || saving) return;
    const target = join(form.dir, name);
    setSaving(true);
    try {
      if (form.entry) await api.post(base + 'rename', { old_path: form.entry.path, new_path: target });
      else await api.post(base + 'mkdir', { path: target });
      setForm(undefined);
      reload();
    } catch (e) { setError(failure(e)); }
    finally { setSaving(false); }
  }
  const remove = (entry: Entry) => confirmAudited({
    title: t('connect.sftp.deleteConfirm'), description: entry.path, okText: t('common.actions.delete'),
    onConfirm: async ({ reason }) => {
      await api.request(base + 'entry', { method: 'DELETE', headers: { reason: encodeURIComponent(reason) },
        body: JSON.stringify({ path: entry.path, reason }) });
      reload();
    }
  });
  return <>
    <Drawer open={open} onClose={onClose} width={mobile ? '100%' : 560} title={t('connect.sftp.title')} getContainer={false}>
      <section data-testid="sftp-drawer" data-theme="dark" className="jg-stack-md">
        {offline && <Alert type="warning" message={t('connect.sftp.disconnected')} />}
        {data?.readonly && <Alert type="info" showIcon message={t('connect.sftp.readonly')} />}
        <div className="jg-sftp-toolbar">
          <Button icon={<ArrowUpOutlined />} aria-label={t('connect.sftp.parent')} disabled={offline || !parts.length}
            onClick={() => go('/' + parts.slice(0,-1).join('/'))} />
          <Breadcrumb data-testid="sftp-breadcrumb" items={['/', ...parts].map((part, index) => ({
            title: <button disabled={offline} onClick={() => go('/' + parts.slice(0,index).join('/'))}>{part}</button>
          }))} />
          <Button icon={<ReloadOutlined />} aria-label={t('common.actions.refresh')} onClick={reload} disabled={offline} />
        </div>
        <Input key={path} aria-label={t('connect.sftp.path')} defaultValue={path} disabled={offline}
          onPressEnter={e => go('/' + e.currentTarget.value.trim().split('/').filter(v => v && v !== '.').join('/'))} />
        <div className="jg-sftp-toolbar">
          <Input.Search value={q} allowClear aria-label={t('common.actions.search')} placeholder={t('common.actions.search')} onChange={e => search(e.target.value)} />
          <Select aria-label={t('connect.sftp.name')} value={sort} onChange={setSort}
            options={(['name','size','mtime'] as const).map(value => ({ value, label: t(`connect.sftp.${value}`) }))} />
          <input type="file" multiple hidden disabled={readonly} data-testid="sftp-upload-input" ref={input}
            onChange={e => { upload(e.target.files); e.target.value = ''; }} />
          <Button type="primary" disabled={readonly} onClick={() => input.current?.click()}>{t('connect.sftp.upload')}</Button>
          <Button disabled={readonly} onClick={() => edit()}>{t('connect.sftp.mkdir')}</Button>
        </div>
        <div className="jg-sftp-dropzone" data-dragging={drag}
          onDragOver={e => { e.preventDefault(); setDrag(!readonly); }} onDragLeave={() => setDrag(false)}
          onDrop={e => { e.preventDefault(); setDrag(false); if (!readonly) upload(e.dataTransfer.files); }}>
          {drag && <strong>{t('connect.sftp.dropHint')}</strong>}
          {listing.loading ? <DataState variant="loading" /> : listing.failure ?
            <DataState variant="error" message={failure(listing.failure)} requestId={listing.requestId} onRetry={reload} />
            : !entries.length ? <DataState variant="empty" compact title={t('connect.sftp.empty')} /> :
            entries.map(e => <div className="jg-sftp-entry" key={e.path}>
              <Tooltip title={e.name}><button className="jg-ellipsis" data-testid={'sftp-entry-' + e.name} disabled={disabled}
                onClick={() => e.is_dir ? go(e.path) : void transfer(e)}>
                {e.is_dir ? <FolderOutlined /> : <FileOutlined />} {e.name}</button></Tooltip>
              <small>{!e.is_dir && bytes(e.size)} {e.mode} {e.mtime && new Date(e.mtime * 1000).toLocaleString(locale)}</small>
              <div>
                {!e.is_dir && <Button type="text" icon={<DownloadOutlined />} disabled={disabled} aria-label={t('connect.sftp.download')} onClick={() => void transfer(e)} />}
                <Button type="text" icon={<EditOutlined />} aria-label={t('connect.sftp.rename')} disabled={readonly} onClick={() => edit(e)} />
                <Button type="text" danger icon={<DeleteOutlined />} aria-label={t('common.actions.delete')} disabled={readonly}
                  data-testid={'sftp-delete-' + e.name} onClick={() => void remove(e)} />
              </div>
            </div>)}
        </div>
        <details open data-testid="sftp-transfer-queue"><summary>{t('connect.sftp.queueTitle')} ({queue.length})</summary>
          {queue.map(task => <div key={task.id} className="jg-sftp-transfer-bar" data-state={task.state}>
            <strong>{task.name}</strong> {bytes(task.sent)} / {bytes(task.size)} · {bytes(task.rate)}/s
            <Progress size="small" percent={task.state === 'complete' ? 100 : Math.min(99, Math.round(task.sent * 100 / (task.size || 1)))}
              status={task.state === 'failed' ? 'exception' : task.state === 'active' ? 'active' : 'normal'} />
            {task.state === 'active' ? <Button onClick={() => controllers.current.get(task.id)?.abort()}>{t('common.actions.cancel')}</Button>
              : task.state === 'complete' ? t('connect.sftp.complete') : <>
                {task.error || t('connect.sftp.cancelled')}
                <Button disabled={disabled || (!!task.file && readonly)} onClick={() => void transfer(task, task.id)}>{t('common.actions.retry')}</Button>
              </>}
          </div>)}
        </details>
      </section>
    </Drawer>
    <Modal open={!!form} title={t(form?.entry ? 'connect.sftp.rename' : 'connect.sftp.mkdir')} onCancel={() => setForm(undefined)}
      confirmLoading={saving} onOk={() => void save()} okButtonProps={{ disabled: readonly || !name.trim() || /[\\/]/.test(name) || ['.','..'].includes(name) }}>
      <Input value={name} aria-label={t('connect.sftp.name')} onChange={e => setName(e.target.value)} />
      {error && <Alert type="error" message={error} />}
    </Modal>
  </>;
}
