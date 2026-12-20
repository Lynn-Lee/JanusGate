import { App } from 'antd';
import { ExclamationCircleFilled } from '@ant-design/icons';
import { createElement, useCallback, useEffect, useRef } from 'react';
import { useI18n } from '../i18n';
import { ConfirmBody } from '../ui/ConfirmBody';

export interface ConfirmOptions {
  title: string;
  description: React.ReactNode;
  severity?: 'standard' | 'danger' | 'critical';
  /** 影响范围条目（展示在摘要框内） */
  impacts?: string[];
  /** 审计理由输入模式，默认 'none'；高危审批/撤销类操作推荐 'required' 或 'optional' */
  reasonMode?: 'none' | 'optional' | 'required';
  reasonLabel?: string;
  reasonPlaceholder?: string;
  /** 极高危二次输入校验的目标字符串 */
  requireMatchText?: string;
  okText?: string;
  cancelText?: string;
  onConfirm: (payload: { reason: string }) => Promise<void> | void;
}

export function useConfirm() {
  const { t } = useI18n();
  const { modal } = App.useApp();
  const dialogs = useRef(new Set<() => void>());
  useEffect(() => {
    const active = dialogs.current;
    return () => active.forEach(cancel => cancel());
  }, []);

  const confirm = useCallback((options: ConfirmOptions) => new Promise<boolean>(resolve => {
    const danger = !!options.severity && options.severity !== 'standard';
    const finish = (confirmed: boolean) => {
      if (!dialogs.current.delete(cancel)) return;
      dialog.destroy();
      resolve(confirmed);
    };
    const cancel = () => finish(false);
    const dialog = modal.confirm({
      width: danger ? 480 : 440,
      title: options.title,
      icon: danger ? createElement(ExclamationCircleFilled, { className: 'jg-danger-icon' }) : undefined,
      autoFocusButton: null,
      footer: null,
      onCancel: cancel,
      content: createElement(ConfirmBody, {
        options, danger, finish,
        setBusy: (busy: boolean) => dialog.update({ keyboard: !busy })
      })
    });
    dialogs.current.add(cancel);
  }), [modal]);
  // 旧接口不接收理由，明确告知用户此输入只参与本地确认。
  const confirmLocal = (options: ConfirmOptions) => confirm({
    severity: 'danger', ...options, reasonMode: 'required',
    impacts: [...(options.impacts ?? []), t('common.confirm.local')]
  });
  return { confirm, confirmLocal };
}
