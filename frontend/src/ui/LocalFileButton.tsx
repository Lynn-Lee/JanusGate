import { Button } from 'antd';
import { useRef } from 'react';

export function LocalFileButton({ label, onFile }: { label: string; onFile: (file: File) => void }) {
  const picker = useRef<HTMLInputElement>(null);
  return <>
    <input ref={picker} type="file" className="jg-file-input" hidden onChange={event => {
      const file = event.target.files?.[0];
      event.target.value = '';
      if (file) onFile(file);
    }} />
    <Button aria-label={label} onClick={() => picker.current?.click()}>{label}</Button>
  </>;
}
