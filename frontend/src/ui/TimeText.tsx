import { Tooltip, Typography } from 'antd';
import dayjs from 'dayjs';
import utc from 'dayjs/plugin/utc';
import timezonePlugin from 'dayjs/plugin/timezone';
import { usePreferences } from '../theme/Preferences';
import { useI18n } from '../i18n';
import { relativeTime } from '../i18n/format';

dayjs.extend(utc);
dayjs.extend(timezonePlugin);

export interface TimeTextProps {
  /** ISO 字符串、时间戳（ms）或 Date；null/undefined 渲染占位符 */
  value: string | number | Date | null | undefined;
  mode?: 'datetime' | 'relative' | 'date';
  /** 是否显示秒（仅 datetime 生效，默认 true） */
  showSeconds?: boolean;
  /** 允许点击复制 ISO 时间，默认 false */
  copyable?: boolean;
  /** 空值占位符，默认 '—' */
  emptyText?: string;
}

export function TimeText({ value, mode = 'datetime', showSeconds = true, emptyText = '—', copyable }: TimeTextProps) {
  const { locale } = useI18n();
  const { timezone } = usePreferences();
  const raw = dayjs(value);
  if (value == null || !raw.isValid()) return <>{emptyText}</>;
  const date = timezone ? raw.tz(timezone) : raw;
  const iso = typeof value === 'string' && value.endsWith('Z') ? value : date.toISOString();
  const delta = date.diff(dayjs());
  const format = mode === 'date' ? 'YYYY-MM-DD' : mode === 'datetime' && showSeconds
    ? 'YYYY-MM-DD HH:mm:ss' : 'YYYY-MM-DD HH:mm';
  const display = mode === 'relative' && Math.abs(delta) < 7 * 86400000
    ? relativeTime(delta, locale) : date.format(format);
  const time = (
    <Tooltip title={<>{date.format('YYYY-MM-DD HH:mm:ss [UTC]Z')}<br /><span className="jg-mono">{iso}</span></>}>
      <time className="jg-tabular" dateTime={iso}>{display}</time>
    </Tooltip>
  );
  return copyable ? <Typography.Text copyable={{ text: iso }}>{time}</Typography.Text> : time;
}
