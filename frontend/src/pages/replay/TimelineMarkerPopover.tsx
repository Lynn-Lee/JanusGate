import { cloneElement, useState, type ReactElement } from 'react';
import { Button, Popover } from 'antd';
import { useI18n } from '../../i18n';
import { StatusBadge } from '../../ui';
import { clock } from '../connect/transport';
import { riskOf, type Marker, type RiskLevel } from './player';

export const riskBadge: Record<RiskLevel, { status: string; key: `replay.markers.${RiskLevel}` }> = {
  low: { status: 'low', key: 'replay.markers.low' },
  medium: { status: 'medium', key: 'replay.markers.medium' },
  critical: { status: 'critical', key: 'replay.markers.critical' },
  high: { status: 'high', key: 'replay.markers.high' },
  normal: { status: 'info', key: 'replay.markers.normal' }
};

export function useMarkerLabel() {
  const { t } = useI18n();
  return (marker: Marker) => marker.label.trim() || marker.summary?.trim() || t('replay.markers.unnamed', { time: clock(marker.ms) });
}

export function MarkerBadges({ marker, compact = false }: { marker: Marker; compact?: boolean }) {
  const { t } = useI18n();
  const level = riskOf(marker);
  const risk = riskBadge[level];
  const showRisk = !compact || (level !== 'normal' && level !== 'low');
  return <>
    {showRisk && <StatusBadge domain="audit_severity" status={risk.status} label={t(risk.key)} />}
    {marker.blocked && <StatusBadge domain="audit_severity" status="critical" label={t('replay.markers.critical')} />}
    {!marker.label.trim() && !marker.summary && <DegradedBadge />}
  </>;
}

function DegradedBadge() {
  const { t } = useI18n();
  return <span className="jg-marker-degraded" data-testid="replay-degraded-badge">{t('replay.markers.degraded')}</span>;
}

export function TimelineMarkerPopover({ marker, onJump, children }: {
  marker: Marker; onJump: () => void; children: ReactElement<{ onClick?: () => void }>
}) {
  const { t } = useI18n();
  const label = useMarkerLabel();
  const [open, setOpen] = useState(false);
  return <Popover trigger={['hover', 'focus', 'click']} open={open} onOpenChange={setOpen}
    getPopupContainer={node => node.closest<HTMLElement>('.jg-stage') ?? document.body}
    content={<div className="jg-marker-popover" data-testid="replay-marker-popover">
      <div className="jg-row">
        <time className="jg-mono">{clock(marker.ms)}</time>
        <MarkerBadges marker={marker} />
      </div>
      <div className="jg-marker-summary">{label(marker)}</div>
      {marker.summary && marker.summary !== label(marker) && <div>{marker.summary}</div>}
      {!!marker.code && <div>{t('replay.markers.exitCode', { code: marker.code })}</div>}
      <Button size="small" type="primary" onMouseDown={event => event.preventDefault()} onClick={() => { setOpen(false); onJump(); }}>{t('replay.markers.jump')}</Button>
    </div>}>
    {/* A pointer click follows focus, which may already have opened the preview. */}
    {cloneElement(children, { onClick: () => setOpen(true) })}
  </Popover>;
}
