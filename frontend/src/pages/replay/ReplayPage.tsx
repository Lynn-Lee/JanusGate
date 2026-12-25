import { useEffect, useRef, useState } from 'react';
import { ConfigProvider, Drawer, Select, Switch, Tooltip } from 'antd';
import {
  ArrowLeftOutlined,
  DownloadOutlined,
  UnorderedListOutlined,
  FullscreenOutlined,
  PlayCircleOutlined,
  PauseCircleOutlined
} from '@ant-design/icons';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useMedia } from '../../theme/Preferences';
import { cinemaTheme } from '../../theme/antdTheme';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { DataState, TimeText } from '../../ui';
import { useApiData } from '../pageUtils';
import { useResource } from '../queries';
import type { SessionRecord } from '../types';
import { QueryBlock } from '../QueryBlock';
import { download } from '../download';
import { clock, fullscreen } from '../connect/transport';
import { loadPlayback, mountPlayer, type Playback } from './player';
import '../../theme/terminal.css';
import { WatermarkOverlay } from '../connect/WatermarkOverlay';

export default function ReplayPage() {
  const { id } = useParams(),
    { api } = useAuth(),
    { t } = useI18n();
  const query = useApiData(() => loadPlayback(api, id!), [id]);
  return (
    <main data-theme="dark" className="jg-stage" aria-label={t('workspace.sessions.window')}>
      <ConfigProvider theme={cinemaTheme}>
        <QueryBlock query={query}>{query.data && <Player media={query.data} id={id!} />}</QueryBlock>
      </ConfigProvider>
    </main>
  );
}

function Player({ media, id }: { media: Playback; id: string }) {
  const { t } = useI18n();
  const { record, markers, frames, graphics, blob } = media;
  const session = useResource<SessionRecord>(
    !record.asset_name && !!record.session_id && '/api/v1/sessions/' + encodeURIComponent(record.session_id)
  );
  const assetName = record.asset_name || (session.data?.id === record.session_id && session.data?.asset_name);
  const [params] = useSearchParams();
  const small = useMedia('(max-width: 1023px)');
  const [open, setOpen] = useState(!small);
  const [filter, setFilter] = useState(''),
    [kind, setKind] = useState('');
  const [playing, setPlaying] = useState(false),
    [skip, setSkip] = useState(false);
  const [speed, setSpeed] = useState(1),
    [duration, setDuration] = useState(0);
  const [at, setAt] = useState(0),
    [error, setError] = useState(false);
  const host = useRef<HTMLDivElement>(null),
    active = useRef<HTMLButtonElement>(null);
  const player = useRef<ReturnType<typeof mountPlayer> | null>(null);
  useEffect(() => setOpen(!small), [small]);
  useEffect(() => {
    const instance = mountPlayer(
      host.current!,
      media,
      (length) => {
        setDuration(length);
        setAt(Math.max(0, Math.min(length, Number(params.get('t')) || 0)));
      },
      () => setError(true)
    );
    player.current = instance;
    return () => instance.dispose();
  }, [media, params]);
  useEffect(() => {
    if (duration) player.current?.seek(at);
  }, [at, duration]);
  useEffect(() => {
    if (!playing) return;
    let last = performance.now(),
      frame: number;
    const tick = (now: number) => {
      const delta = (now - last) * speed;
      last = now;
      setAt((prev) => {
        const next = skip && frames.find((f) => f.ms > prev);
        const value = next && next.ms - prev > 2000 ? next.ms - 500 : prev + delta;
        return Math.min(value, duration);
      });
      frame = requestAnimationFrame(tick);
    };
    frame = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(frame);
  }, [playing, speed, skip, duration, frames]);
  useEffect(() => {
    if (duration && at >= duration) setPlaying(false);
  }, [duration, at]);
  const jump = (ms: number) => setAt(Math.min(duration, Math.max(0, ms)));
  const toggle = () => {
    if (at >= duration) setAt(0);
    setPlaying((v) => !v);
  };
  useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement).closest('button,input,select,a')) return;
      if (e.key === ' ') toggle();
      else if (e.key === 'ArrowRight') jump(at + 10000);
      else if (e.key === 'ArrowLeft') jump(at - 10000);
      else if (e.key.toLowerCase() === 'f') fullscreen();
      else return;
      e.preventDefault();
    };
    window.addEventListener('keydown', key);
    return () => window.removeEventListener('keydown', key);
  });
  const current = markers.reduce((index, m, i) => (m.ms <= at ? i : index), -1);
  useEffect(() => {
    active.current?.scrollIntoView?.({ block: 'nearest' });
  }, [current, open]);
  const timeline = (
    <aside className="jg-timeline">
      {!small && <h2>{t('replay.controls.timeline')}</h2>}
      <input
        type="search"
        placeholder={t('replay.controls.searchEvents')}
        aria-label={t('replay.controls.searchEvents')}
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
      />
      <Select
        size="small"
        aria-label={t('common.table.type')}
        value={kind}
        onChange={setKind}
        options={[
          { value: '', label: t('sessions.actions.all') },
          { value: 'command', label: t('common.table.command') },
          { value: 'alert', label: t('replay.controls.alert') },
          { value: 'mark', label: t('replay.controls.mark') }
        ]}
      />
      {markers.map((m, i) => {
        const label = m.label || t('replay.controls.mark');
        return (
          (!kind || m.kind === kind) &&
          label.toLowerCase().includes(filter.toLowerCase()) && (
            <button
              key={i}
              ref={current === i ? active : null}
              aria-current={current === i}
              onClick={() => {
                jump(m.ms);
                if (small) setOpen(false);
              }}
            >
              <time>{clock(m.ms)}</time>
              <span title={label}>{label}</span>
              {m.code != null && <b>{m.code}</b>}
            </button>
          )
        );
      })}
    </aside>
  );
  return (
    <>
      <header className="jg-term-bar jg-term-replay-bar">
        <Link aria-label={t('sessions.actions.back')} to={'/sessions/' + encodeURIComponent(record.session_id)}>
          <ArrowLeftOutlined />
        </Link>
        <strong className="jg-term-name">
          {assetName || record.asset_id} · {record.account_id}
        </strong>
        <span className="jg-term-protocol">{record.protocol.toUpperCase()}</span>
        <span className="jg-term-duration">
          <TimeText value={record.started_at} />
        </span>
        <div className="jg-term-tools">
          <button
            disabled={!blob}
            aria-label={t('replay.controls.download')}
            onClick={() => blob && download(blob, 'recording-' + id + (graphics ? '.guac' : '.cast'))}
          >
            <DownloadOutlined />
          </button>
          <button className="jg-key-action" aria-label={t('connect.chrome.fullscreen')} onClick={fullscreen}>
            <FullscreenOutlined />
          </button>
          <button aria-label={t('replay.controls.timeline')} aria-pressed={open} onClick={() => setOpen(!open)}>
            <UnorderedListOutlined />
          </button>
        </div>
      </header>
      <WatermarkOverlay sessionId={record.session_id} />
      {media.commandOnly && <div className="jg-observe">{t('replay.notice.commandOnly')}</div>}
      {error && <DataState variant="error" message={t('workspace.sessions.unavailable')} />}
      <section className="jg-cinema">
        <div className={graphics ? 'jg-graphical' : 'jg-terminal'} ref={host} />
        {!small && open && timeline}
      </section>
      <footer className="jg-playbar">
        <div className="jg-scrub">
          <input
            aria-label={t('replay.controls.seek')}
            type="range"
            min={0}
            max={duration}
            value={at}
            onChange={(e) => jump(Number(e.target.value))}
          />
          {duration > 0 &&
            markers.map(
              (m, i) =>
                m.kind !== 'command' && (
                  <Tooltip key={i} title={clock(m.ms) + ' ' + (m.label || t('replay.controls.mark'))}>
                    <button
                      className="jg-mark"
                      style={/* jg-dynamic-style */ { left: Math.min(100, (m.ms / duration) * 100) + '%' }}
                      aria-label={t('replay.controls.seek') + ' ' + clock(m.ms)}
                      onClick={() => jump(m.ms)}
                    />
                  </Tooltip>
                )
            )}
        </div>
        <div className="jg-term-tools">
          <button
            disabled={!duration}
            aria-label={t(playing ? 'workspace.sessions.pause' : 'workspace.sessions.play')}
            onClick={toggle}
          >
            {playing ? <PauseCircleOutlined /> : <PlayCircleOutlined />}
          </button>
          <button aria-label={t('replay.controls.back')} onClick={() => jump(at - 10000)}>
            −10
          </button>
          <button aria-label={t('replay.controls.forward')} onClick={() => jump(at + 10000)}>
            +10
          </button>
          <span className="jg-mono">
            {clock(at)} / {clock(duration)}
          </span>
          <Select
            size="small"
            aria-label={t('workspace.sessions.speed')}
            value={speed}
            onChange={setSpeed}
            options={[0.5, 1, 2, 4].map((value) => ({ value, label: value + '×' }))}
          />
          {!graphics && (
            <label>
              <Switch size="small" checked={skip} onChange={setSkip} aria-label={t('replay.controls.skipIdle')} />{' '}
              {t('replay.controls.skipIdle')}
            </label>
          )}
        </div>
      </footer>
      <Drawer
        placement="bottom"
        height="55vh"
        open={small && open}
        onClose={() => setOpen(false)}
        title={t('replay.controls.timeline')}
      >
        {timeline}
      </Drawer>
    </>
  );
}
