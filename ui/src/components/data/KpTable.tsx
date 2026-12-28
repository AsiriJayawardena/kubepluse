import {
  Select,
  SelectItem,
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableExpandedRow,
  TableExpandHeader,
  TableExpandRow,
  TableHead,
  TableHeader,
  TableRow,
  TableToolbar,
  TableToolbarContent,
} from '@carbon/react';
import { Fragment, useId, useMemo, useState, type ReactNode } from 'react';

import { useBreakpoint } from '../../lib/breakpoints';
import { rowMark } from '../../motion/useLiveRows';
import { LiveList, type Live } from './LiveList';
import { Disclosure } from './text';

export interface Column<T> {
  key: string;
  header: string;
  render: (row: T) => ReactNode;
  /** Makes the column sortable. Nullish values sort last. */
  sortValue?: (row: T) => string | number | null | undefined;
  /** Left out of the stacked card layout on small screens (the card title already shows it, say). */
  hideInCards?: boolean;
  /** Words for ascending and descending in the small-screen "Sort by" menu, e.g. ['oldest first', 'newest first']. */
  sortLabels?: readonly [string, string];
}

type Direction = 'ASC' | 'DESC';

export interface KpTableProps<T> {
  /** Accessible name of the table (or of the card list on small screens). */
  label: string;
  title?: ReactNode;
  description?: ReactNode;
  columns: readonly Column<T>[];
  rows: readonly T[];
  rowKey: (row: T) => string;
  initialSort?: { key: string; direction: Direction };
  /** Filters and search: a Carbon table toolbar from md up, a "Filters" disclosure below md. */
  toolbar?: ReactNode;
  /** Shown in place of rows when there are none. */
  empty: ReactNode;
  size?: 'xs' | 'sm' | 'md' | 'lg' | 'xl';
  /** Marks the selected row (tinted --kp-accent-subtle, docs/specs/ui-design.md "Tables"). */
  isSelected?: (row: T) => boolean;
  /**
   * Below md, render each row as a card of label and value rows instead of a table (the first
   * column is the card's title). Without it, a narrow table scrolls inside its own container.
   */
  cardsBelowMd?: boolean;
  /**
   * Cards below lg too, for tables too wide for a tablet (findings, nodes): at md their right-hand
   * columns would otherwise sit off screen in the scroll container.
   */
  cardsBelowLg?: boolean;
  /** Expandable rows: the content under an expanded row, or null when the row doesn't expand. */
  renderExpanded?: (row: T) => ReactNode | null;
  /** The expand button's label for a row, e.g. "Show the 3 nodes". */
  expandLabel?: (row: T) => string;
  /** The column whose value titles each card (default: the first column). */
  cardTitleKey?: string;
  /** For rows that come and go while they are read. */
  live?: Live;
}

function compare(a: string | number | null | undefined, b: string | number | null | undefined): number {
  const aMissing = a === null || a === undefined || a === '';
  const bMissing = b === null || b === undefined || b === '';
  if (aMissing || bMissing) return aMissing === bMissing ? 0 : aMissing ? 1 : -1;
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  return String(a).localeCompare(String(b), undefined, { numeric: true });
}

function sortRows<T>(rows: readonly T[], columns: readonly Column<T>[], sort: { key: string; direction: Direction } | null): readonly T[] {
  const column = sort ? columns.find((c) => c.key === sort.key) : undefined;
  if (!sort || !column?.sortValue) return rows;
  const value = column.sortValue;
  const sign = sort.direction === 'ASC' ? 1 : -1;
  return [...rows].sort((a, b) => {
    const va = value(a);
    const vb = value(b);
    const missingA = va === null || va === undefined || va === '';
    const missingB = vb === null || vb === undefined || vb === '';
    // Missing values stay last in both directions.
    if (missingA || missingB) return compare(va, vb);
    return sign * compare(va, vb);
  });
}

/**
 * Carbon table with sortable headers (docs/specs/ui-design.md, "Tables": compact rows, toolbar
 * filters, sortable headers), built on Carbon's table primitives so each cell can render rich
 * content (status labels, links) while sorting uses plain values.
 *
 * Responsive (docs/specs/ui-design.md, "Responsive layout"): below md the toolbar collapses into a
 * Filters disclosure, and with `cardsBelowMd` rows become stacked cards with a "Sort by" menu.
 * Otherwise the table scrolls inside its container, never the page.
 */
export function KpTable<T>({
  label,
  title,
  description,
  columns,
  rows,
  rowKey,
  initialSort,
  toolbar,
  empty,
  size = 'sm',
  isSelected,
  cardsBelowMd = false,
  cardsBelowLg = false,
  renderExpanded,
  expandLabel,
  cardTitleKey,
  live,
}: KpTableProps<T>) {
  const [sort, setSort] = useState<{ key: string; direction: Direction } | null>(initialSort ?? null);
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set());
  const breakpoint = useBreakpoint();
  const small = breakpoint === 'sm';
  const cards = ((cardsBelowMd || cardsBelowLg) && small) || (cardsBelowLg && breakpoint === 'md');
  const baseId = useId();
  const expandHeaderId = `${baseId}-expand`;

  const sorted = useMemo(() => sortRows(rows, columns, sort), [rows, columns, sort]);
  const order = sort ? `${sort.key}:${sort.direction}` : '';

  function toggle(key: string) {
    setSort((current) => {
      if (!current || current.key !== key) return { key, direction: 'ASC' };
      if (current.direction === 'ASC') return { key, direction: 'DESC' };
      return initialSort ?? null;
    });
  }

  function toggleExpanded(key: string) {
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  const filters = toolbar ? (
    small ? (
      <Disclosure label="Filters" openLabel="Hide filters" className="kp-filters-disclosure">
        <div className="kp-filters kp-filters--stacked" role="group" aria-label={`${label} filters`}>
          {toolbar}
        </div>
      </Disclosure>
    ) : cards ? (
      // Cards on a tablet: the filters as a plain row above them (no table to hang a toolbar on).
      <div className="kp-filters" role="group" aria-label={`${label} filters`}>
        {toolbar}
      </div>
    ) : (
      <TableToolbar aria-label={`${label} filters`}>
        <TableToolbarContent className="kp-table__toolbar">{toolbar}</TableToolbarContent>
      </TableToolbar>
    )
  ) : null;

  if (cards) {
    const primary = columns.find((c) => c.key === cardTitleKey) ?? columns[0];
    const rest = columns.filter((c) => c !== primary);
    const sortable = columns.filter((c) => c.sortValue);
    return (
      <div className="kp-table kp-table--cards">
        {title ? <h3 className="kp-table__title">{title}</h3> : null}
        {description ? <p className="kp-table__description">{description}</p> : null}
        {filters}
        {sortable.length > 0 && sorted.length > 1 ? (
          <Select
            id={`${baseId}-sort`}
            className="kp-table__sort"
            labelText="Sort by"
            size="sm"
            value={order}
            onChange={(e) => {
              const [key = '', direction = 'ASC'] = e.target.value.split(':');
              setSort(key ? { key, direction: direction as Direction } : null);
            }}
          >
            {order === '' ? <SelectItem value="" text="Default order" /> : null}
            {sortable.flatMap((c) => {
              const [asc, desc] = c.sortLabels ?? ['ascending', 'descending'];
              return [
                <SelectItem key={`${c.key}:ASC`} value={`${c.key}:ASC`} text={`${c.header}, ${asc}`} />,
                <SelectItem key={`${c.key}:DESC`} value={`${c.key}:DESC`} text={`${c.header}, ${desc}`} />,
              ];
            })}
          </Select>
        ) : null}
        <LiveList rows={sorted} idOf={rowKey} live={live} order={order}>
          {(shown) =>
            shown.length === 0 ? (
              <div className="kp-card kp-card--empty">{empty}</div>
            ) : (
              <ul className="kp-cards" aria-label={label}>
                {shown.map(({ item: row, leaving }) => {
                  const key = rowKey(row);
                  const more = renderExpanded?.(row) ?? null;
                  const selected = isSelected?.(row) ?? false;
                  return (
                    <li key={key} className={selected ? 'kp-card kp-card--selected' : 'kp-card'} {...rowMark(key, leaving)}>
                      {primary ? <div className="kp-card__title">{primary.render(row)}</div> : null}
                      <dl className="kp-card__fields">
                        {rest
                          .filter((c) => !c.hideInCards)
                          .map((c) => (
                            <div key={c.key} className="kp-card__field">
                              <dt className="kp-card__label">{c.header}</dt>
                              <dd className="kp-card__value">{c.render(row)}</dd>
                            </div>
                          ))}
                      </dl>
                      {more ? (
                        <Disclosure label={expandLabel?.(row) ?? 'Show details'} openLabel="Hide details">
                          {more}
                        </Disclosure>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            )
          }
        </LiveList>
      </div>
    );
  }

  const expandable = renderExpanded !== undefined;
  const span = columns.length + (expandable ? 1 : 0);

  return (
    <TableContainer title={title} description={description} className="kp-table">
      {filters}
      <LiveList rows={sorted} idOf={rowKey} live={live} order={order}>
        {(shown) => (
          <Table size={size} aria-label={label}>
            <TableHead>
              <TableRow>
                {expandable ? (
                  <TableExpandHeader id={expandHeaderId}>
                    <span className="kp-visually-hidden">Expand</span>
                  </TableExpandHeader>
                ) : null}
                {columns.map((column) =>
                  column.sortValue ? (
                    <TableHeader
                      key={column.key}
                      isSortable
                      isSortHeader={sort?.key === column.key}
                      sortDirection={sort?.key === column.key ? sort.direction : 'NONE'}
                      onClick={() => toggle(column.key)}
                    >
                      {column.header}
                    </TableHeader>
                  ) : (
                    <TableHeader key={column.key}>{column.header}</TableHeader>
                  ),
                )}
              </TableRow>
            </TableHead>
            <TableBody>
              {shown.length === 0 ? (
                <TableRow>
                  <TableCell colSpan={span}>{empty}</TableCell>
                </TableRow>
              ) : (
                shown.map(({ item: row, leaving }) => {
                  const key = rowKey(row);
                  const selected = isSelected?.(row) ?? false;
                  const mark = rowMark(key, leaving);
                  const cells = columns.map((column) => <TableCell key={column.key}>{column.render(row)}</TableCell>);
                  const more = expandable ? (renderExpanded?.(row) ?? null) : null;
                  if (!expandable) {
                    return (
                      <TableRow key={key} isSelected={selected} {...mark}>
                        {cells}
                      </TableRow>
                    );
                  }
                  if (!more) {
                    return (
                      <TableRow key={key} isSelected={selected} {...mark}>
                        <TableCell className="kp-table__no-expand" />
                        {cells}
                      </TableRow>
                    );
                  }
                  const isOpen = expanded.has(key);
                  const childId = `${baseId}-${key}-more`;
                  return (
                    <Fragment key={key}>
                      <TableExpandRow
                        isExpanded={isOpen}
                        isSelected={selected}
                        onExpand={() => toggleExpanded(key)}
                        aria-label={expandLabel?.(row) ?? 'Show details'}
                        aria-controls={childId}
                        expandIconDescription={expandLabel?.(row) ?? 'Show details'}
                        expandHeader={expandHeaderId}
                        {...mark}
                      >
                        {cells}
                      </TableExpandRow>
                      {isOpen ? (
                        <TableExpandedRow colSpan={span} {...mark}>
                          <div id={childId}>{more}</div>
                        </TableExpandedRow>
                      ) : null}
                    </Fragment>
                  );
                })
              )}
            </TableBody>
          </Table>
        )}
      </LiveList>
    </TableContainer>
  );
}
