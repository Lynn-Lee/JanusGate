import '@testing-library/jest-dom/vitest';
import '@ant-design/v5-patch-for-react-19';
import { afterEach, vi } from 'vitest';
import { act, cleanup } from '@testing-library/react';
import { Modal, message, notification, unstableSetRender } from 'antd';

const flushMacrotasks = async (rounds: number): Promise<void> => {
  for (let i = 0; i < rounds; i += 1) {
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
};

// antd 静态 holder 经 React19 补丁走 unstableSetRender 渲染。Modal.confirm 的
// 销毁链全是异步宏任务（scheduleRender → close → afterClose → destroy →
// setTimeout unmount），且实例销毁后悬空的 scheduleRender 仍会把模态「复活」
// 进 root（此时已不在 destroyFns，destroyAll 关不掉）。手动删除 React 仍持有
// 的 portal 节点，会让延迟的 unmount commit 在 removeChild 时抛 NotFoundError
// 并污染后续用例。因此包装 unstableSetRender，记录每个 Modal root 的幂等
// unmount，清理时把残留 Modal root 经其自身 unmount 强制卸载（复活的新 root
// 也会被记录并在下一轮卸载）。message/notification 的 holder 是模块级单例，
// 只销毁其内容、不卸载 root，否则后续静态消息会渲染进已卸载的 root。
const modalRoots = new Set<() => Promise<void>>();
const baseRender = unstableSetRender();
unstableSetRender((node, container) => {
  const rawUnmount = baseRender(node, container);
  let done = false;
  const unmount = (): Promise<void> => {
    if (done) {
      return Promise.resolve();
    }
    done = true;
    modalRoots.delete(unmount);
    return rawUnmount();
  };
  const child = (node as { props?: { children?: { type?: { name?: string } } } }).props?.children;
  if (child?.type?.name === 'ConfirmDialogWrapper') {
    modalRoots.add(unmount);
  }
  return unmount;
});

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
  // 先 flush 让悬空的挂载渲染落地（避免 destroy 与挂载竞态），再 destroy 内容，
  // 然后循环：派发 motion 结束事件 + 强制卸载残留 Modal root，直到 Modal 容器
  // 与通知都消失。全程包在 act 里，避免清理诱发的 React 更新产生大量
  // 「not wrapped in act」噪声。
  await act(async () => {
    await flushMacrotasks(2);
    Modal.destroyAll();
    message.destroy();
    notification.destroy();
    const deadline = Date.now() + 1000;
    while (Date.now() < deadline) {
      finishAntdMotions();
      await flushMacrotasks(1);
      for (const unmount of [...modalRoots]) {
        unmount();
      }
      if (
        modalRoots.size === 0 &&
        !document.querySelector('.ant-modal-root') &&
        !document.querySelector('.ant-message-notice, .ant-notification-notice')
      ) {
        break;
      }
    }
  });
  // 兜底：正常情况下 Modal root 均已卸载、容器已被 React 移除。message/
  // notification 容器属于存活的单例 holder，不可手删。
  document.querySelectorAll('.ant-modal-root').forEach((el) => el.remove());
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

vi.mock('guacamole-common-js', () => {
  class FakeDisplay {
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
