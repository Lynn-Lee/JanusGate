import '@testing-library/jest-dom/vitest';
import '@ant-design/v5-patch-for-react-19';
import { afterEach, vi } from 'vitest';
import { act, cleanup } from '@testing-library/react';
import { message, notification } from 'antd';

const flushMacrotasks = async (rounds: number): Promise<void> => {
  for (let i = 0; i < rounds; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
};

// jsdom 不自发 transitionend/animationend，rc-motion 的 leave 步骤要等这些事件
// 才移除节点（rc-motion 只校验 event.target）。手动派发让 message/notification
// 通知的关闭动画确定性完成，避免通知文本泄漏进后续用例的查询。
const finishAntdMotions = (): void => {
  document
    .querySelectorAll('.ant-modal-root, .ant-message-root, .ant-notification-root')
    .forEach((root) => {
      root.querySelectorAll('*').forEach((el) => {
        el.dispatchEvent(new Event('transitionend'));
        el.dispatchEvent(new Event('animationend'));
      });
    });
};

afterEach(async () => {
  cleanup();
  // 让消息和通知的异步关闭动画结束，防止残留到下一个用例。
  await act(async () => {
    await flushMacrotasks(2);
    message.destroy();
    notification.destroy();
    const deadline = Date.now() + 1000;
    while (Date.now() < deadline) {
      finishAntdMotions();
      await flushMacrotasks(1);
      if (
        !document.querySelector('.ant-modal-root') &&
        !document.querySelector('.ant-message-notice, .ant-notification-notice')
      ) {
        break;
      }
    }
  });
});

Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => undefined,
    removeListener: () => undefined,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
    dispatchEvent: () => false
  })
});

Object.defineProperty(navigator, 'language', { value: 'zh-CN', configurable: true });

const store = new Map<string, string>();
const memoryStorage: Storage = {
  get length() {
    return store.size;
  },
  clear: () => store.clear(),
  getItem: (key: string) => store.get(key) ?? null,
  key: (index: number) => Array.from(store.keys())[index] ?? null,
  removeItem: (key: string) => void store.delete(key),
  setItem: (key: string, value: string) => void store.set(key, value)
};

Object.defineProperty(window, 'localStorage', { value: memoryStorage, configurable: true });
Object.defineProperty(globalThis, 'localStorage', { value: memoryStorage, configurable: true });

Object.defineProperty(window, 'getComputedStyle', {
  value: () => ({ getPropertyValue: () => '', overflow: 'visible', overflowX: 'visible', overflowY: 'visible' }),
  configurable: true
});

// 整页反复挂载时，antd 为每个主题实例注入组件变量，jsdom 会反复扫描 head。
// 保留真实主题计算与组件交互，CSS 变量及其视觉效果由生产构建的 Playwright 验证。
vi.mock(import('../theme/antdTheme'), async (importOriginal) => {
  const { buildAntdTheme, cinemaTheme } = await importOriginal();
  return {
    cinemaTheme: { ...cinemaTheme, cssVar: false },
    buildAntdTheme: (...args) => ({ ...buildAntdTheme(...args), cssVar: false })
  };
});

vi.mock('guacamole-common-js', () => {
  class FakeDisplay {
    getWidth(){return 1280}
    getHeight(){return 720}
    getElement() {
      const el = document.createElement('div');
      el.className = 'guacamole-display';
      return el;
    }
    scale() {}
  }
  class FakeSessionRecording {
    onload: (() => void) | null = null;
    onplay: (() => void) | null = null;
    onpause: (() => void) | null = null;
    onseek: ((ms: number) => void) | null = null;
    private playing = false;
    private position = 0;
    constructor(source: Blob) {
      void source;
      queueMicrotask(() => this.onload?.());
    }
    getDisplay() {
      return new FakeDisplay();
    }
    abort() {}
    getDuration() {
      return 4000;
    }
    getPosition() {
      return this.position;
    }
    isPlaying() {
      return this.playing;
    }
    play() {
      this.playing = true;
      this.onplay?.();
    }
    pause() {
      this.playing = false;
      this.onpause?.();
    }
    seek(position: number, callback?: () => void) {
      this.position = position;
      this.onseek?.(position);
      callback?.();
    }
  }
  return {
    default: {
      SessionRecording: FakeSessionRecording
    }
  };
});

vi.mock('@xterm/xterm',()=>({
 Terminal:class {
  cols=80; rows=24; options={};
  private host?:HTMLElement;
  private input?:(s:string)=>void;
  open(el:HTMLElement){this.host=el}
  loadAddon(){}
  onData(fn:(s:string)=>void){this.input=fn;return {dispose(){}}}
  onResize(){return {dispose(){}}}
  paste(text:string){this.input?.(text)}
  attachCustomKeyEventHandler(){}
  focus(){this.host?.focus()}
  write(text:string){this.host?.append(text)}
  clear(){this.host?.replaceChildren()}
  reset(){this.clear()}
  dispose(){this.clear()}
 }
}));
vi.mock('@xterm/addon-fit',()=>({FitAddon:class {fit(){}}}));
vi.mock('@xterm/addon-web-links',()=>({WebLinksAddon:class {}}));
vi.mock('@xterm/addon-search',()=>({SearchAddon:class {onDidChangeResults(){} findPrevious(){} findNext(){} clearDecorations(){}}}));

if (!globalThis.ResizeObserver) globalThis.ResizeObserver=class { observe(){} unobserve(){} disconnect(){} };
