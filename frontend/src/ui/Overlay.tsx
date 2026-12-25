import { createContext, useContext, useLayoutEffect, useState, type ReactNode } from 'react';
import { Drawer, Modal, type DrawerProps, type ModalProps } from 'antd';
import { useMedia } from '../theme/Preferences';
import { LAYOUT_WIDTHS } from '../theme/tokens';

const Visibility = createContext<{ open: boolean; afterOpenChange?: (open: boolean) => void }>({ open: true });

// Undefined closes the overlay. Keep the last selection until AntD finishes the exit
// so that queries, form state and focus restoration survive the transition.
export function Overlay<T>({ value, children }: {
  value: T | undefined; children: (selection: T) => ReactNode
}) {
  const [previous, retain] = useState(value);
  useLayoutEffect(() => {
    if (value !== undefined) retain(value);
  }, [value]);
  const selection = value === undefined ? previous : value;
  return <Visibility.Provider value={{ open: value !== undefined, afterOpenChange: visible => {
    if (!visible && value === undefined) retain(undefined);
  } }}>
    {selection !== undefined && children(selection)}
  </Visibility.Provider>;
}

export function DetailDrawer({ width = LAYOUT_WIDTHS.drawerWide, ...props }: DrawerProps) {
  const visibility = useContext(Visibility);
  const mobile = useMedia('(max-width: 767px)');
  return <Drawer {...props} open={props.open ?? visibility.open} width={mobile ? '100%' : width}
    destroyOnHidden afterOpenChange={props.afterOpenChange ?? visibility.afterOpenChange} />;
}

export function ShareModal(props: ModalProps) {
  const visibility = useContext(Visibility);
  return <Modal {...props} open={visibility.open} afterOpenChange={visibility.afterOpenChange} destroyOnHidden />;
}
