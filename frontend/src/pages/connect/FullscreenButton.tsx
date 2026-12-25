import { useEffect, useState } from 'react';
import { Tooltip } from 'antd';
import { FullscreenExitOutlined, FullscreenOutlined } from '@ant-design/icons';
import { useI18n } from '../../i18n';
import { fullscreen } from './transport';

export function FullscreenButton({ hint }: { hint?: (label: string) => string }) {
  const { t } = useI18n();
  const [active, setActive] = useState(() => !!document.fullscreenElement);
  useEffect(() => {
    const sync = () => setActive(!!document.fullscreenElement);
    document.addEventListener('fullscreenchange', sync);
    return () => document.removeEventListener('fullscreenchange', sync);
  }, []);
  const supported = !!document.documentElement.requestFullscreen;
  const label = t(active ? 'connect.chrome.exitFullscreen' : 'connect.chrome.fullscreen');
  const title = supported ? label : t('connect.fallback.fullscreenUnsupported');
  return (
    <Tooltip title={hint ? hint(title) : title}>
      <button className="jg-key-action" data-testid="terminal-fullscreen-btn" aria-label={label}
        aria-pressed={active} disabled={!supported} onClick={fullscreen}>
        {active ? <FullscreenExitOutlined /> : <FullscreenOutlined />}
      </button>
    </Tooltip>
  );
}
