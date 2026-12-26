import { useEffect, useRef, useState } from 'react';
import { App, ConfigProvider, Drawer, Select, Switch } from 'antd';
import {
  ArrowLeftOutlined,
  DownloadOutlined,
  UnorderedListOutlined,
  FullscreenOutlined,
  LinkOutlined,
  PlayCircleOutlined,
  PauseCircleOutlined
} from '@ant-design/icons';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useMedia } from '../../theme/Preferences';
import { cinemaTheme } from '../../theme/antdTheme';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { DataState, SectionTitle, TimeText } from '../../ui';
import { useApiData } from '../pageUtils';
import { useResource } from '../queries';
import type { SessionRecord } from '../types';
import { QueryBlock } from '../QueryBlock';
import { download } from '../download';
import { clock, fullscreen } from '../connect/transport';
import { linkedTime, loadPlayback, mountPlayer, nearestMarker, riskOf, type Playback } from './player';
import { MarkerBadges, TimelineMarkerPopover, riskBadge, useMarkerLabel } from './TimelineMarkerPopover';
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
  const { message } = App.useApp();
  const markerLabel = useMarkerLabel();
  // 深链打开时高亮离目标时间最近的事件，直到用户自己跳转或播放。
  const [linked, setLinked] = useState(-1);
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
        const target = linkedTime(params.get('t'), length);
        setAt(target ?? 0);
        setLinked(target === null ? -1 : nearestMarker(media.markers, target));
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
  const jump = (ms: number) => {
    setLinked(-1);
    setAt(Math.min(duration, Math.max(0, ms)));
  };
  const copyLink = async () => {
    const link = `${location.origin}/replay/${encodeURIComponent(id)}?t=${Math.round(at) / 1000}`;
    try {
      await navigator.clipboard.writeText(link);
      void message.success(t('replay.markers.copied', { time: clock(at) }));
    } catch {
      void message.error(t('replay.markers.copyFailed', { link }));
    }
  };
  const toggle = () => {
    setLinked(-1);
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
  const current = linked >= 0 ? linked : markers.reduce((index, m, i) => (m.ms <= at ? i : index), -1);
  useEffect(() => {
    active.current?.scrollIntoView?.({ block: 'nearest' });
  }, [current, open]);
  const timeline = (
    <aside className="jg-timeline">
      {!small && <SectionTitle as="h2" size="sm">{t('replay.controls.timeline')}</SectionTitle>}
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
      {!markers.length && <DataState variant="empty" compact title={t('replay.markers.empty')} />}
      {markers.map((m, i) => {
        const label = markerLabel(m);
        return (
          (!kind || (kind === 'alert' ? m.blocked || ['high', 'critical'].includes(riskOf(m)) :
            kind === 'mark' ? graphics : m.kind === kind)) &&
          [label, m.summary].join(' ').toLowerCase().includes(filter.toLowerCase()) && (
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
              <MarkerBadges marker={m} compact />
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
          <button data-testid="replay-copy-deeplink-btn" aria-label={t('replay.markers.copy')} title={t('replay.markers.copy')}
            disabled={!duration} onClick={() => void copyLink()}>
            <LinkOutlined />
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
          <div className="jg-marks">
            {duration > 0 &&
              markers.map((m, i) => (
                <TimelineMarkerPopover key={i} marker={m} onJump={() => jump(m.ms)}>
                  <button
                    type="button"
                    className="jg-mark"
                    data-risk={riskOf(m)}
                    data-blocked={m.blocked}
                    data-testid={'replay-marker-' + i}
                    style={/* jg-dynamic-style */ { left: Math.min(100, (m.ms / duration) * 100) + '%' }}
                    aria-label={`${m.blocked ? t('replay.markers.critical') + ' ' : ''}${t(riskBadge[riskOf(m)].key)} ${clock(m.ms)} ${markerLabel(m)}`}
                  />
                </TimelineMarkerPopover>
              ))}
          </div>
          <input
            aria-label={t('replay.controls.seek')}
            type="range"
            min={0}
            max={duration}
            value={at}
            onChange={(e) => jump(Number(e.target.value))}
          />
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
