import { BorderOutlined, ColumnHeightOutlined, ColumnWidthOutlined } from '@ant-design/icons';
import { Button, Modal, Tooltip } from 'antd';
import { useCallback, useEffect, useRef, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { DataState, Overlay } from '../../ui';
import { AssetSelect } from '../assets/AssetSelect';
import { ConnectDrawer } from '../assets/ConnectDrawer';
import { useApiMessage } from '../pageUtils';
import { useAccess, useResource } from '../queries';
import type { Asset, ListResponse, SessionRecord } from '../types';
import TerminalPage from './TerminalPage';
import { AddTab, TerminalTabBar } from './TerminalTabBar';
import { active, type ConnectionProps } from './transport';
import './workspace.css';

const textSession = (s: SessionRecord) => active(s) && ['ssh', 'k8s', 'kubernetes'].includes(s.protocol);
const maximum = 8;

function NewTab({ open, cancel, ids, add }: {
  open: boolean; cancel: () => void; ids: string[]; add: (session: SessionRecord) => void
}) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { menu, can } = useAccess();
  const message = useApiMessage();
  const sessions = useResource<ListResponse<SessionRecord>>(open && '/api/v1/sessions/');
  const choices = sessions.data?.items.filter(s => textSession(s) && !ids.includes(s.id)) ?? [];
  const [asset, setAsset] = useState<Asset>();
  const [busy, setBusy] = useState(false);
  const chooseAsset = async (id: number) => {
    setBusy(true);
    try {
      setAsset(await api.get<Asset>('/api/v1/assets/' + id));
      cancel();
    } catch (error) { message.error(error); }
    finally { setBusy(false); }
  };
  const created = async (id: string) => {
    try {
      const s = await api.get<SessionRecord>('/api/v1/sessions/' + encodeURIComponent(id));
      if (s.id !== id || !textSession(s)) throw new Error(t('connect.workspace.invalid'));
      setAsset(undefined);
      add(s);
    } catch (error) { message.error(error); }
  };
  return <>
    <Modal open={open} onCancel={cancel} title={t('connect.workspace.newTab')} footer={null}
      destroyOnHidden closable={!busy} keyboard={!busy} maskClosable={!busy}>
      <div className="jg-stack-md">
        {menu('assets') && (can('sessions:connect') || menu('workflows')) &&
          <AssetSelect activeOnly disabled={busy} placeholder={t('nav.menu.assets')} onChange={chooseAsset} />}
        <strong>{t('connect.workspace.available')}</strong>
        {sessions.loading ? <DataState variant="loading" rows={2} /> : sessions.error ?
          <DataState variant="error" message={sessions.error} onRetry={sessions.reload} /> :
          choices.length ? choices.map(s => <Button key={s.id} disabled={busy} onClick={() => add(s)}>
            <span className="jg-ellipsis">{s.asset_name || s.asset_id} · {s.protocol.toUpperCase()} · {s.account_id} · {s.id}</span>
          </Button>) : <DataState variant="empty" compact title={t('connect.workspace.empty')} />}
      </div>
    </Modal>
    <Overlay value={asset}>{item => <ConnectDrawer asset={item} onClose={() => setAsset(undefined)} onTerminal={created} />}</Overlay>
  </>;
}

export default function TerminalWorkspace(initial: ConnectionProps) {
  const { t } = useI18n();
  const mobile = useMedia('(max-width: 767px)');
  const [tabs, setTabs] = useState([initial]);
  const [current, focus] = useState(initial.session.id);
  const [layout, setLayout] = useState<'single' | 'horizontal' | 'vertical'>('single');
  const [panes, setPanes] = useState<string[]>([]);
  const [open, show] = useState(false);
  const [header, setHeader] = useState<HTMLDivElement | null>(null);
  const [states, setStates] = useState<Record<string, { state: string; label: string }>>({});
  const grid = useRef<HTMLDivElement>(null);
  const split = !mobile && layout !== 'single';
  const visible = split ? panes : [current];
  const ids = tabs.map(tab => tab.session.id);
  const showBar = tabs.length > 1 || split || open;
  const report = useCallback((id: string, state: string, label: string) => {
    setStates(prev => ({ ...prev, [id]: { state, label } }));
  }, []);
  const newTab = () => { if (tabs.length < maximum) show(true); };
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (!open && tabs.length < maximum && (event.metaKey || event.ctrlKey) && event.shiftKey &&
          event.key.toLowerCase() === 'k' && event.target instanceof Element && event.target.closest('.jg-terminal')) {
        event.preventDefault();
        show(true);
      }
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, [open, tabs.length]);
  const select = (id: string) => {
    if (mobile && layout !== 'single') setLayout('single');
    if (split && !panes.includes(id)) setPanes(panes.length < 2 ? [current, id] : panes.map(p => p === current ? id : p));
    focus(id);
  };
  const close = (id: string) => {
    if (tabs.length === 1) { setLayout('single'); return; }
    const remaining = tabs.filter(tab => tab.session.id !== id);
    setTabs(remaining);
    if (id === current) focus(visible.find(other => other !== id) ?? remaining[0].session.id);
    if (panes.includes(id)) {
      setPanes([]);
      setLayout('single');
    }
  };
  const next = !split ? 'horizontal' : layout === 'horizontal' ? 'vertical' : 'single';
  const toggle = () => {
    if (!split) setPanes([current, ...ids.filter(id => id !== current).slice(0, 1)]);
    grid.current?.style.removeProperty('--pane-size');
    setLayout(next);
  };
  const splitLabel = t(next === 'horizontal' ? 'connect.workspace.splitHorizontal' :
    next === 'vertical' ? 'connect.workspace.splitVertical' : 'connect.workspace.splitSingle');
  const add = <AddTab disabled={tabs.length >= maximum} open={newTab} />;
  const controls = <>
    {!showBar && add}
    {!mobile && <Tooltip title={splitLabel}>
      <button data-testid="terminal-split-toggle" aria-label={splitLabel} onClick={toggle}>
        {next === 'horizontal' ? <ColumnWidthOutlined /> : next === 'vertical' ? <ColumnHeightOutlined /> : <BorderOutlined />}
      </button>
    </Tooltip>}
  </>;
  return <main className="jg-stage jg-term-stage" data-theme="dark">
    <div ref={setHeader} />
    {showBar && <TerminalTabBar tabs={tabs.map(tab => ({ ...tab, ...states[tab.session.id] }))}
      current={current} select={select} close={close} add={add} />}
    <div className="jg-pane-grid" data-layout={split ? layout : 'single'} ref={grid}>
      {tabs.map(tab => {
        const id = tab.session.id;
        const index = visible.indexOf(id);
        const focused = current === id;
        return <section key={id} hidden={index < 0} data-active={focused} data-slot={index}
          id={'terminal-panel-' + id} role={showBar ? 'tabpanel' : undefined}
          aria-labelledby={showBar ? 'terminal-tab-' + id : undefined}
          data-testid={index >= 0 ? 'terminal-pane-' + index : undefined}
          onPointerDownCapture={() => select(id)} onFocusCapture={() => select(id)}>
          <TerminalPage {...tab} focused={focused} header={header} controls={controls} onStatus={report}
            onClose={tabs.length > 1 ? () => close(id) : undefined} />
        </section>;
      })}
      {split && panes.length === 1 && <section data-slot="1" data-testid="terminal-pane-1" className="jg-center">
        <Button onClick={newTab}>{t('connect.workspace.emptyPane')}</Button>
      </section>}
      {split && <div className="jg-pane-divider" role="separator" aria-label={t('connect.workspace.divider')}
        aria-orientation={layout === 'horizontal' ? 'vertical' : 'horizontal'}
        onPointerDown={event => event.currentTarget.setPointerCapture(event.pointerId)}
        onPointerMove={event => {
          if (!event.currentTarget.hasPointerCapture(event.pointerId)) return;
          const box = grid.current!.getBoundingClientRect();
          const horizontal = layout === 'horizontal';
          const length = (horizontal ? box.width : box.height) - 4;
          const size = horizontal ? event.clientX - box.left : event.clientY - box.top;
          const min = Math.min(length / 2, Math.max(280, length / 4));
          grid.current!.style.setProperty('--pane-size', Math.max(min, Math.min(length - min, size)) / length * 100 + '%');
        }} />}
    </div>
    <NewTab open={open} cancel={() => show(false)} ids={ids} add={session => {
      show(false);
      if (ids.includes(session.id) || tabs.length >= maximum) return;
      setTabs([...tabs, { session, observe: false }]);
      select(session.id);
    }} />
  </main>;
}
