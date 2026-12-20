import { useConfirm } from '../../hooks/useConfirm';
import { Button, Input } from 'antd';
import { useAuth } from '../../auth/AuthContext';

export function CreateNodeButton({
  parentId,
  onDone,
  label = '创建节点'
}: {
  parentId: string | null;
  onDone: () => void;
  label?: string;
}) {
  const { confirm } = useConfirm();
  const { api } = useAuth();
  return (
    <Button
      type="primary"
      onClick={() => {
        let name = '';
        void confirm({
          title: label,
          description: <Input placeholder="节点名称" onChange={(event) => { name = event.target.value; }} />,
          onConfirm: async () => {
            if (!name.trim()) {
              throw new Error('请填写名称');
            }
            await api.post('/api/v1/asset-nodes/', { name: name.trim(), parent_id: parentId });
            onDone();
          }
        });
      }}
    >
      {label}
    </Button>
  );
}
