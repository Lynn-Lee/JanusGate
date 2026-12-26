import { CloseOutlined, LeftOutlined, PlusOutlined, RightOutlined } from '@ant-design/icons';
import { Tooltip } from 'antd';
import { useEffect, useRef } from 'react';
import { useI18n } from '../../i18n';
import type { ConnectionProps } from './transport';

export function AddTab({ disabled, open }: { disabled: boolean; open: () => void }) {
  const { t } = useI18n();
  const label = t(disabled ? 'connect.workspace.tabLimitReached' : 'connect.workspace.newTab');
  return <Tooltip title={label}>
    <button disabled={disabled} data-testid="terminal-tab-add" aria-label={label} onClick={open}><PlusOutlined /></button>
  </Tooltip>;
}

export function TerminalTabBar({ tabs, current, select, close, add }: {
  tabs: (ConnectionProps & { state?: string; label?: string })[];
  current: string; select: (id: string) => void; close: (id: string) => void; add: React.ReactNode;
}) {
  const { t } = useI18n();
  const strip = useRef<HTMLDivElement>(null);
  useEffect(() => {
    strip.current?.querySelector('[aria-selected=true]')?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
  }, [current]);
  return <div className="jg-tabs-bar" data-testid="terminal-tab-bar">
    <button aria-label={t('connect.workspace.previous')} onClick={() => strip.current?.scrollBy({ left: -180 })}><LeftOutlined /></button>
    <div role="tablist" ref={strip}>
      {tabs.map(({ session: s, observe, state, label }) => {
        const name = s.asset_name || s.asset_id;
        return <div key={s.id} className="jg-session-tab" data-current={s.id === current}>
          <button role="tab" data-testid={'terminal-tab-' + s.id} aria-selected={s.id === current}
            onClick={() => select(s.id)} title={name + ' · ' + s.id}>
            <span role="img" className="jg-tab-dot" data-state={state} aria-label={label ?? t('nav.shell.loading')} />
            <span className="jg-ellipsis">{name}</span>
            <small>{s.protocol.toUpperCase()}</small>
            {observe && <small>{t('connect.workspace.observe')}</small>}
          </button>
          <button aria-label={t('connect.workspace.closeTab') + ' ' + name} onClick={() => close(s.id)}><CloseOutlined /></button>
        </div>;
      })}
    </div>
    <button aria-label={t('connect.workspace.next')} onClick={() => strip.current?.scrollBy({ left: 180 })}><RightOutlined /></button>
    {add}
  </div>;
}
