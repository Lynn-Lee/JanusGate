import { Button, Tag } from 'antd';
import { useI18n } from '../../i18n';

export type FilterChip = { key: string; label: string; onRemove: () => void };

export function AuditFilterChips({ chips, onClearAll }: { chips: FilterChip[]; onClearAll: () => void }) {
  const { t } = useI18n();
  if (!chips.length) return null;
  return <div className="jg-row jg-filter-chips" data-testid="audit-filter-chips" role="group"
    aria-label={t('console.audit.activeFilters')}>
    {chips.map(chip => <Tag key={chip.key} closable onClose={event => { event.preventDefault(); chip.onRemove(); }}
      closeIcon={<span className="jg-chip-close" role="img" aria-label={t('console.audit.removeFilter', { name: chip.label })}>×</span>}>
      {chip.label}
    </Tag>)}
    <Button type="link" size="small" data-testid="audit-filter-clear-all" onClick={onClearAll}>
      {t('console.audit.clearFilters')}
    </Button>
  </div>;
}
