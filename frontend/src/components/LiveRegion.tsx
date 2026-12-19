import { useEffect, useState } from 'react';

// E-3b：全局 polite 状态播报区。antd message 视觉提示不带 live 语义，
// useApiMessage 经 announceStatus 同步播报，读屏可感知保存/操作反馈。
type Listener = (text: string) => void;
const listeners = new Set<Listener>();

export function announceStatus(text: string) {
  listeners.forEach((listener) => listener(text));
}

export function LiveRegion() {
  const [text, setText] = useState('');
  useEffect(() => {
    listeners.add(setText);
    return () => {
      listeners.delete(setText);
    };
  }, []);
  return (
    <div aria-live="polite" aria-atomic="true" className="jg-visually-hidden">
      {text}
    </div>
  );
}