import { SearchOutlined } from '@ant-design/icons';
import { Button, Input, Modal, Spin, Tag, type InputRef } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { useAccess } from '../../pages/queries';
import { useMedia, usePreferences } from '../../theme/Preferences';
import { DataState } from '../../ui';
import type { Navigation } from './navConfig';
import { useAssetSearch } from './useCommandPalette';

type Command = { id: string; label: string; detail?: string; protocol?: string; path?: string };

export function CommandPalette({ open, onClose, nav }: { open: boolean; onClose: () => void; nav: Navigation }) {
  const { t } = useI18n();
  const mobile = useMedia('(max-width: 767px)');
  const input = useRef<InputRef>(null);
  const [recent, remember] = useState<Command[]>([]);
  return <Modal open={open} onCancel={onClose} destroyOnHidden footer={null} closable={false}
    width={mobile ? 'calc(100vw - 24px)' : 600} className="jg-command-modal"
    title={t('nav.commandPalette.trigger')} classNames={{ header: 'jg-visually-hidden' }}
    afterOpenChange={visible => { if (visible) input.current?.focus(); }}>
    {open && <Results nav={nav} input={input} recent={recent} select={command => {
      remember([command, ...recent.filter(item => item.id !== command.id)].slice(0, 5));
      onClose();
    }} />}
  </Modal>;
}

function Results({ nav, input, recent, select }: {
  nav: Navigation; input: React.RefObject<InputRef | null>; recent: Command[]; select: (item: Command) => void
}) {
  const { t } = useI18n();
  const { mode, setTheme } = usePreferences();
  const { can } = useAccess();
  const navigate = useNavigate();
  const [query, setQuery] = useState('');
  const [index, highlight] = useState(0);
  const keyword = query.trim().toLowerCase();
  const pages: Command[] = [...nav.workspace, ...nav.console].map(([, key, path]) =>
    ({ id: path, path, label: t(`nav.menu.${key}`) }));
  const allowed = (path: string) => pages.some(item => item.path === path);
  const assets = allowed('/workspace/assets') && can('assets:read');
  const search = useAssetSearch(assets ? query.trim() : '');
  const actions: Command[] = [{ id: 'theme', label: t('nav.commandPalette.actionToggleTheme') }];
  if (allowed('/console/assets') && can('assets:write'))
    actions.push({ id: 'create', path: '/console/assets?action=create', label: t('console.assets.create') });
  if (allowed('/workspace/requests'))
    actions.push({ id: 'request', path: '/workspace/requests?create=1', label: t('workflow.drawer.createTitle') });
  const matches = (item: Command) => (item.label + ' ' + (item.path ?? '')).toLowerCase().includes(keyword);
  const groups = [
    { key: 'recent', items: keyword ? [] : recent.flatMap(item =>
      item.id.startsWith('asset:') ? (assets ? [item] : []) : [...actions, ...pages].find(c => c.id === item.id) ?? []) },
    { key: 'groupAssets', items: search.items.map(a => ({
      id: 'asset:' + a.id, label: a.name, detail: a.address + ':' + a.port,
      protocol: a.connect_protocols?.join(' / ').toUpperCase(), path: '/workspace/assets?q=' + encodeURIComponent(a.name)
    })) },
    { key: 'groupNavigation', items: pages.filter(matches) },
    { key: 'groupActions', items: actions.filter(matches) }
  ] as const;
  const items: Command[] = groups.flatMap(group => group.items);
  const active = index < items.length ? index : 0;
  const run = (command: Command) => {
    select(command);
    if (command.path) navigate(command.path);
    else setTheme(mode === 'dark' ? 'light' : 'dark');
  };
  useEffect(() => { document.getElementById('jg-command-' + active)?.scrollIntoView?.({ block: 'nearest' }); },
    [active, items.length]);
  let position = 0;
  return <div data-testid="command-palette-modal">
    <Input autoFocus ref={input} data-testid="command-palette-input" className="jg-command-input"
      role="combobox" aria-controls="jg-commands" aria-expanded aria-autocomplete="list"
      aria-activedescendant={items.length ? 'jg-command-' + active : undefined}
      prefix={<SearchOutlined />} suffix={<kbd>Esc</kbd>} placeholder={t('nav.commandPalette.placeholder')}
      value={query} onChange={event => { setQuery(event.target.value); highlight(0); }}
      onKeyDown={event => {
        if (event.nativeEvent.isComposing || !items.length) return;
        if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
          event.preventDefault();
          highlight((active + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length);
        } else if (event.key === 'Enter') {
          event.preventDefault();
          run(items[active]);
        }
      }} />
    <div role="listbox" id="jg-commands">
      {groups.map(group => {
        const searching = group.key === 'groupAssets' && (search.loading || search.error);
        if (!group.items.length && !searching) return null;
        const title = t(`nav.commandPalette.${group.key}`);
        return <div key={group.key} role="group" aria-label={title}>
          <strong>{title}</strong>
          {searching && (search.error ? <DataState variant="error" message={t('nav.commandPalette.assetLoadFailed')}
            onRetry={search.retry} /> : <div><Spin size="small" /> {t('nav.commandPalette.searching')}</div>)}
          {group.items.map((command: Command) => {
            const i = position++;
            return <button key={command.id} type="button" role="option" tabIndex={-1} id={'jg-command-' + i}
              aria-selected={active === i} onMouseMove={() => highlight(i)} onClick={() => run(command)}>
              <span className="jg-ellipsis">{command.label}</span>
              {command.detail && <span className="jg-mono jg-ellipsis">{command.detail}</span>}
              {command.protocol && <Tag>{command.protocol}</Tag>}
            </button>;
          })}
        </div>;
      })}
      {!items.length && !search.loading && !search.error && <DataState variant="empty" compact
        title={t('nav.commandPalette.empty')} action={<Button onClick={() => { setQuery(''); input.current?.focus(); }}>
          {t('common.actions.reset')}</Button>} />}
    </div>
    <div className="jg-command-hints">↑ ↓ {t('nav.commandPalette.hintNavigate')} · ↵ {t('nav.commandPalette.hintSelect')} · Esc {t('nav.commandPalette.hintClose')}</div>
  </div>;
}
