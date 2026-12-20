import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Input } from 'antd';
import { useAuth } from '../../auth/AuthContext';

export function CreateNodeButton({
  parentId,
  onDone,
  label
}: {
  parentId: string | null;
  onDone: () => void;
  label?: string;
}) {
  const { confirm } = useConfirm();
  const { t } = useI18n();
  const { api } = useAuth();
  const title = label ?? t('console.assets.createNode');
  return (
    <Button
      type="primary"
      onClick={() => {
        let name = '';
        void confirm({
          title,
          description: <Input placeholder={t('console.assets.nodeName')} onChange={(event) => { name = event.target.value; }} />,
          onConfirm: async () => {
            if (!name.trim()) {
              throw new Error(t('console.assets.nameRequired'));
            }
            await api.post('/api/v1/asset-nodes/', { name: name.trim(), parent_id: parentId });
            onDone();
          }
        });
      }}
    >
      {title}
    </Button>
  );
}
