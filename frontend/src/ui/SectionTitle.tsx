import type { HTMLAttributes, ReactNode } from 'react';

export interface SectionTitleProps extends HTMLAttributes<HTMLHeadingElement> {
  as?: 'h2' | 'h3' | 'h4';
  size?: 'default' | 'sm';
  children: ReactNode;
}

export function SectionTitle({ as: Heading = 'h3', size = 'default', className, ...props }: SectionTitleProps) {
  return <Heading {...props} data-testid="section-title"
    className={['jg-section-title', size === 'sm' && 'jg-section-title-sm', className].filter(Boolean).join(' ')} />;
}
