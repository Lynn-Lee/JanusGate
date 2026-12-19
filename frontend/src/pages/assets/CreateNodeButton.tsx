import { Button, Input, Modal } from 'antd';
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
  const { api } = useAuth();
  return (
    <Button
      type="primary"
      onClick={() => {
        let name = '';
        Modal.confirm({
          title: label,
          content: <Input placeholder="节点名称" onChange={(event) => { name = event.target.value; }} />,
          onOk: async () => {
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