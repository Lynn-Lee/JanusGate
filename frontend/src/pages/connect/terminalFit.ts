import { FitAddon } from '@xterm/addon-fit';
import type { Terminal } from '@xterm/xterm';

export function openFittedTerminal(term: Terminal, host: HTMLElement) {
  const addon = new FitAddon();
  term.loadAddon(addon);
  term.open(host);
  let disposed = false;
  let frame: number | undefined;
  const fit = () => {
    frame = undefined;
    if (disposed || !host.isConnected || term.element?.parentElement !== host) return;
    if (!(host.clientWidth > 0 && host.clientHeight > 0)) return;
    try {
      // xterm 5's FitAddon reads dimensions even when the renderer has been detached.
      const { _core } = term as Terminal & { _core?: { _renderService?: { hasRenderer(): boolean } } };
      if (_core?._renderService?.hasRenderer()) addon.fit();
    } catch {
      // A layout transition can invalidate measurements. The next resize retries.
    }
  };
  const resize = () => {
    if (!disposed && frame === undefined) frame = requestAnimationFrame(fit);
  };
  const observer = new ResizeObserver(resize);
  observer.observe(host);
  resize();
  return {
    resize,
    dispose() {
      disposed = true;
      observer.disconnect();
      if (frame !== undefined) cancelAnimationFrame(frame);
      term.dispose();
    }
  };
}
