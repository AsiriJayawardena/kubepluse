import {
  Table,
  TableBody,
  TableCell,
  TableContainer,
  TableHead,
  TableHeader,
  TableRow,
  TableToolbar,
  TableToolbarContent,
} from '@carbon/react';
import { useMemo, useState, type ReactNode } from 'react';

export interface Column<T> {
  key: string;
  header: string;
  render: (row: T) => ReactNode;
  /** Makes the column sortable. Nullish values sort last. */
  sortValue?: (row: T) => string | number | null | undefined;
}

type Direction = 'ASC' | 'DESC';

export interface KpTableProps<T> {
  /** Accessible name of the table. */
  label: string;
  title?: ReactNode;
  description?: ReactNode;
  columns: readonly Column<T>[];
  rows: readonly T[];
  rowKey: (row: T) => string;
  initialSort?: { key: string; direction: Direction };
  /** Filters and search, rendered in a Carbon table toolbar. */
  toolbar?: ReactNode;
  /** Shown in place of rows when there are none. */
  empty: ReactNode;
  size?: 'xs' | 'sm' | 'md' | 'lg' | 'xl';
  /** Marks the selected row (tinted --kp-accent-subtle, docs/specs/ui-design.md "Tables"). */
  isSelected?: (row: T) => boolean;
}

function compare(a: string | number | null | undefined, b: string | number | null | undefined): number {
  const aMissing = a === null || a === undefined || a === '';
  const bMissing = b === null || b === undefined || b === '';
  if (aMissing || bMissing) return aMissing === bMissing ? 0 : aMissing ? 1 : -1;
  if (typeof a === 'number' && typeof b === 'number') return a - b;
  return String(a).localeCompare(String(b), undefined, { numeric: true });
}

/**
 * Carbon table with sortable headers (docs/specs/ui-design.md, "Tables": compact rows, toolbar
 * filters, sortable headers). Built on Carbon's table primitives so each cell can render rich
 * content (status labels, links) while sorting uses plain values.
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
}: KpTableProps<T>) {
  const [sort, setSort] = useState<{ key: string; direction: Direction } | null>(initialSort ?? null);

  const sorted = useMemo(() => {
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
  }, [rows, columns, sort]);

  function toggle(key: string) {
    setSort((current) => {
      if (!current || current.key !== key) return { key, direction: 'ASC' };
      if (current.direction === 'ASC') return { key, direction: 'DESC' };
      return initialSort ?? null;
    });
  }

  return (
    <TableContainer title={title} description={description} className="kp-table">
      {toolbar ? (
        <TableToolbar aria-label={`${label} filters`}>
          <TableToolbarContent className="kp-table__toolbar">{toolbar}</TableToolbarContent>
        </TableToolbar>
      ) : null}
      <Table size={size} aria-label={label}>
        <TableHead>
          <TableRow>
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
          {sorted.length === 0 ? (
            <TableRow>
              <TableCell colSpan={columns.length}>{empty}</TableCell>
            </TableRow>
          ) : (
            sorted.map((row) => (
              <TableRow key={rowKey(row)} isSelected={isSelected?.(row) ?? false}>
                {columns.map((column) => (
                  <TableCell key={column.key}>{column.render(row)}</TableCell>
                ))}
              </TableRow>
            ))
          )}
        </TableBody>
      </Table>
    </TableContainer>
  );
}
