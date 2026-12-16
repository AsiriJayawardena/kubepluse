import type { ReactNode } from 'react';

import { useBreakpoint } from '../../lib/breakpoints';
import { Disclosure } from './text';

export interface ResponsiveFiltersProps {
  /** Accessible name of the filter group, e.g. "Detection filters". */
  label: string;
  /** How many filters differ from their defaults; shown on the small-screen toggle. */
  active?: number;
  children: ReactNode;
  className?: string;
}

/**
 * A row of filters. From md up they show inline; below md they collapse behind a "Filters"
 * disclosure, so the page starts with the data (docs/specs/ui-design.md, "Responsive layout").
 */
export function ResponsiveFilters({ label, active = 0, children, className }: ResponsiveFiltersProps) {
  const breakpoint = useBreakpoint();
  const group = (
    <div className={['kp-filters', className].filter(Boolean).join(' ')} role="group" aria-label={label}>
      {children}
    </div>
  );
  if (breakpoint !== 'sm') return group;
  return (
    <Disclosure label={active > 0 ? `Filters (${active} set)` : 'Filters'} openLabel="Hide filters" className="kp-filters-disclosure">
      {group}
    </Disclosure>
  );
}
