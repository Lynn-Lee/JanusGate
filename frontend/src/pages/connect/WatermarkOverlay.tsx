import { useEffect, useRef } from 'react';
import { useAuth } from '../../auth/AuthContext';

const stamp = () => {
  const now = new Date();
  const two = (value: number) => String(value).padStart(2, '0');
  return `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())} ${two(now.getHours())}:${two(now.getMinutes())}`;
};

function tile(node: HTMLElement, text: string) {
  const canvas = document.createElement('canvas');
  canvas.width = 260;
  canvas.height = 160;
  const context = canvas.getContext?.('2d');
  if (!context) return '';
  context.translate(130, 80);
  context.rotate((-24 * Math.PI) / 180);
  context.textAlign = 'center';
  context.font = '12px sans-serif';
  context.fillStyle = getComputedStyle(node).getPropertyValue('--jg-term-watermark').trim();
  context.fillText(text, 0, 0);
  return `url(${canvas.toDataURL()})`;
}

/** 防截屏溯源水印。节点由本组件直接维护，被删除或改样式后自动复原。 */
export function WatermarkOverlay({ sessionId = '' }: { sessionId?: string }) {
  const { user } = useAuth();
  const anchor = useRef<HTMLSpanElement>(null);
  const enabled = !!user && user.watermark_enabled !== false;
  const username = user?.username ?? '';
  useEffect(() => {
    const host = anchor.current?.parentElement;
    if (!enabled || !host) return;
    const node = document.createElement('div');
    let text = '';
    let image = '';
    const observer = new MutationObserver(() => restore());
    function restore() {
      observer.disconnect();
      if (node.parentElement !== host) host!.append(node);
      for (const { name } of [...node.attributes]) node.removeAttribute(name);
      node.className = 'jg-watermark';
      node.dataset.testid = 'terminal-watermark';
      node.dataset.watermark = text;
      node.setAttribute('aria-hidden', 'true');
      if (image) node.style.backgroundImage = image;
      observer.observe(host!, { childList: true });
      observer.observe(node, { attributes: true });
    }
    const refresh = () => {
      text = `${username} · ${sessionId.slice(0, 8)} · ${stamp()}`;
      host.append(node);
      image = tile(node, text);
      restore();
    };
    refresh();
    const timer = window.setInterval(refresh, 60_000);
    return () => {
      window.clearInterval(timer);
      observer.disconnect();
      node.remove();
    };
  }, [enabled, username, sessionId]);
  return <span ref={anchor} hidden />;
}
