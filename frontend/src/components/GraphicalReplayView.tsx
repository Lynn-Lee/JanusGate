import { TimeText } from '../ui/TimeText';
import { Button, Empty, Select, Slider, Space, Typography } from 'antd';
import Guacamole from 'guacamole-common-js';
import { useEffect, useMemo, useRef, useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { useI18n } from '../i18n';
import type { GraphicalPlaybackSession } from '../pages/types';

type Speed = 1 | 2 | 4;

type Props = {
  recordingId: number;
  onClose: () => void;
};

function formatClock(ms: number): string {
  const totalSeconds = Math.max(0, Math.floor(ms / 1000));
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  return `${String(minutes).padStart(2, '0')}:${String(seconds).padStart(2, '0')}`;
}

export function GraphicalReplayView({ recordingId, onClose }: Props) {
  const { t } = useI18n();
  const { api } = useAuth();
  const displayHostRef = useRef<HTMLDivElement | null>(null);
  const recordingRef = useRef<Guacamole.SessionRecording | null>(null);
  const speedRef = useRef<Speed>(1);
  const tickTimerRef = useRef<number | null>(null);
  const [session, setSession] = useState<GraphicalPlaybackSession | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [positionMs, setPositionMs] = useState(0);
  const [durationMs, setDurationMs] = useState(0);
  const [speed, setSpeed] = useState<Speed>(1);

  const marks = useMemo(() => {
    if (!session?.audit_marks?.length || durationMs <= 0) return undefined;
    const next: Record<number, string> = {};
    for (const mark of session.audit_marks) {
      const pct = Math.min(100, Math.max(0, (mark.offset_ms / durationMs) * 100));
      next[Math.round(pct)] = '';
    }
    return next;
  }, [session, durationMs]);

  useEffect(() => {
    speedRef.current = speed;
  }, [speed]);

  useEffect(() => {
    let cancelled = false;
    const displayHost = displayHostRef.current;
    const clearTick = () => {
      if (tickTimerRef.current != null) {
        window.clearInterval(tickTimerRef.current);
        tickTimerRef.current = null;
      }
    };

    const load = async () => {
      setLoading(true);
      setError(false);
      setSession(null);
      try {
        const playback = await api.get<GraphicalPlaybackSession>(
          `/api/v1/session-recordings/${recordingId}/graphical-playback`
        );
        if (cancelled) return;
        setSession(playback);
        const blob = await api.getBlob(`/api/v1/session-recordings/${recordingId}/graphical-content`);
        if (cancelled) return;
        const recording = new Guacamole.SessionRecording(blob);
        recordingRef.current = recording;
        recording.onload = () => {
          if (cancelled) return;
          setDurationMs(recording.getDuration());
          const display = recording.getDisplay();
          const element = display.getElement();
          const host = displayHostRef.current;
          if (host) {
            host.replaceChildren(element);
          }
          display.scale(1);
        };
        recording.onplay = () => setPlaying(true);
        recording.onpause = () => setPlaying(false);
        recording.onseek = (ms: number) => setPositionMs(ms);
        clearTick();
        tickTimerRef.current = window.setInterval(() => {
          const current = recordingRef.current;
          if (!current) return;
          setPositionMs(current.getPosition());
          setDurationMs(current.getDuration());
          if (speedRef.current !== 1 && current.isPlaying()) {
            // guacamole-common-js 1.5 无原生倍速：用 seek 加速推进。
            const next = current.getPosition() + 40 * (speedRef.current - 1);
            if (next < current.getDuration()) {
              current.seek(next);
            }
          }
        }, 200);
      } catch {
        if (!cancelled) {
          setError(true);
          setSession(null);
        }
      } finally {
        if (!cancelled) setLoading(false);
      }
    };

    void load();
    return () => {
      cancelled = true;
      clearTick();
      const recording = recordingRef.current;
      recordingRef.current = null;
      if (recording) {
        try {
          recording.pause();
        } catch {
          /* ignore */
        }
      }
      if (displayHost) {
        displayHost.replaceChildren();
      }
    };
  }, [api, recordingId]);

  const togglePlay = () => {
    const recording = recordingRef.current;
    if (!recording) return;
    if (recording.isPlaying()) {
      recording.pause();
    } else {
      recording.play();
    }
  };

  const onScrub = (value: number) => {
    const recording = recordingRef.current;
    if (!recording || durationMs <= 0) return;
    const next = Math.round((value / 100) * durationMs);
    recording.seek(next, () => setPositionMs(next));
  };

  const headerBits = session
    ? [session.asset_id, session.subject_id || session.account_id, session.protocol]
    : [];

  return (
    <section className="jg-replay" aria-label={t('workspace.sessions.graphical')}>
      <header className="jg-replay-top">
        <div className="jg-replay-meta">
          {session ? (
            <Typography.Text>
              {headerBits.filter(Boolean).join(' · ')} · <TimeText value={session.started_at} />
            </Typography.Text>
          ) : (
            <Typography.Text type="secondary">{t('workspace.sessions.graphical')}</Typography.Text>
          )}
        </div>
        <Button onClick={onClose}>{t('common.actions.dismiss')}</Button>
      </header>

      <div className="jg-replay-main">
        {loading ? <Typography.Text type="secondary">{t('workspace.sessions.loading')}</Typography.Text> : null}
        {!loading && error ? (
          <Empty description={t('workspace.sessions.unavailable')} />
        ) : null}
        {!loading && !error && !session ? (
          <Empty description={t('workspace.sessions.emptyReplay')} />
        ) : null}
        <div ref={displayHostRef} className="jg-replay-canvas" hidden={error || !session} />
      </div>

      <footer className="jg-replay-bottom">
        <Space wrap>
          <Button onClick={togglePlay} disabled={!session || error}>
            {playing ? t('workspace.sessions.pause') : t('workspace.sessions.play')}
          </Button>
          <Typography.Text>
            {formatClock(positionMs)} / {formatClock(durationMs)}
          </Typography.Text>
          <Select
            aria-label={t('workspace.sessions.speed')}
            value={speed}
            style={{ width: 88 }}
            options={[
              { value: 1, label: '1x' },
              { value: 2, label: '2x' },
              { value: 4, label: '4x' }
            ]}
            onChange={(value: Speed) => setSpeed(value)}
            disabled={!session || error}
          />
        </Space>
        <Slider
          className="jg-replay-scrub"
          min={0}
          max={100}
          tooltip={{ formatter: null }}
          marks={marks}
          value={durationMs > 0 ? Math.min(100, (positionMs / durationMs) * 100) : 0}
          onChange={onScrub}
          disabled={!session || error || durationMs <= 0}
        />
      </footer>
    </section>
  );
}
