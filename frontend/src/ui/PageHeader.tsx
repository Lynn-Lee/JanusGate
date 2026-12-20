import { Breadcrumb } from 'antd';
import { Link } from 'react-router-dom';
import { useI18n } from '../i18n';
import type { ReactNode } from 'react';

export interface PageHeaderBreadcrumbItem {
  label: string;
  to?: string;
}

export interface PageHeaderProps {
  title: ReactNode;
  subtitle?: ReactNode;
  breadcrumbs?: PageHeaderBreadcrumbItem[];
  /** 标题旁的辅助徽标（如状态、计数） */
  tags?: ReactNode;
  /** 右侧主/次操作按钮区 */
  actions?: ReactNode;
  /** 页头下方可选扩展条（如 Tabs 或筛选提示） */
  footer?: ReactNode;
  className?: string;
}

export function PageHeader({ title, subtitle, breadcrumbs, tags, actions, footer, className }: PageHeaderProps) {
  const { t } = useI18n();
  return (
    <header className={['jg-page-header', className].filter(Boolean).join(' ')}>
      {breadcrumbs && <Breadcrumb aria-label={t('nav.shell.breadcrumb')} items={breadcrumbs.map(({ label, to }) =>
        ({ title: to ? <Link to={to}>{label}</Link> : label }))} />}
      <div>
        <div className="jg-row"><h1>{title}</h1>{tags}</div>
        {subtitle && <div className="jg-subtitle">{subtitle}</div>}
      </div>
      {actions && <div className="jg-row">{actions}</div>}
      {footer && <div className="jg-page-footer">{footer}</div>}
    </header>
  );
}
