import Guacamole from 'guacamole-common-js';

// The gateway speaks binary guacd instructions, not the text-only Guacamole servlet tunnel.
export function gatewayTunnel(url: string, ticket: string, protocol: string, stage: HTMLElement, ready: () => void, fail: (code?: number) => void, control?: (frame: { type: string; remaining_seconds: number; reason: string }) => void) {
  const tunnel = new Guacamole.WebSocketTunnel(url);
  const parser = new Guacamole.Parser();
  const encoder = new TextEncoder(),
    decoder = new TextDecoder();
  let socket: WebSocket;
  let closed = false;
  const send = (...parts: unknown[]) => {
    if (socket.readyState !== WebSocket.OPEN) return;
    socket.send(
      encoder.encode(
        parts
          .map(String)
          .map((x) => Array.from(x).length + '.' + x)
          .join(',') + ';'
      )
    );
  };
  const keepalive = () => { if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'keepalive' })); };
  tunnel.sendMessage = send;
  tunnel.disconnect = () => {
    closed = true;
    socket?.close();
    tunnel.state = Guacamole.Tunnel.State.CLOSED;
  };
  tunnel.connect = () => {
    socket = new WebSocket(url);
    socket.binaryType = 'arraybuffer';
    socket.onopen = () => {
      socket.send(JSON.stringify({ type: 'auth', ticket }));
      send('select', protocol);
    };
    socket.onclose = (event) => {
      if (!closed) fail(event.code);
    };
    socket.onmessage = (e) => {
      if (closed) return;
      if (!(e.data instanceof ArrayBuffer)) {
        try {
          const frame = JSON.parse(e.data);
          if (!control || !['terminated','idle_warning'].includes(frame.type)) return fail();
          control(frame);
        } catch { fail(); }
        return;
      }
      try {
        parser.receive(decoder.decode(e.data, { stream: true }));
      } catch {
        fail();
      }
    };
  };
  parser.oninstruction = (opcode, args) => {
    if (opcode === 'args') {
      send('size', stage.clientWidth, stage.clientHeight, 96);
      send('audio');
      send('video');
      send('image', 'image/png', 'image/jpeg');
      send('timezone', Intl.DateTimeFormat().resolvedOptions().timeZone);
      send('connect');
    } else if (opcode === 'ready') {
      tunnel.state = Guacamole.Tunnel.State.OPEN;
      tunnel.onstatechange?.(tunnel.state);
      ready();
    } else tunnel.oninstruction?.(opcode, args);
  };
  return Object.assign(tunnel, { keepalive });
}

export function fitDisplay(display: Guacamole.Display, host: HTMLElement, native = false) {
  const w = display.getWidth(),
    h = display.getHeight();
  if (w && h) display.scale(native ? 1 : Math.min(host.clientWidth / w, host.clientHeight / h));
}
