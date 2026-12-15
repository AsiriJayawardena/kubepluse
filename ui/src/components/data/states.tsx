import { DataTableSkeleton, SkeletonText } from '@carbon/react';
import type { ReactNode } from 'react';

/** Loading state: Carbon skeletons inside a labelled, busy status region. */
export function Loading({ what, children }: { what: string; children?: ReactNode }) {
  return (
    <div role="status" aria-busy="true" aria-label={`Loading ${what}`} className="kp-loading">
      {children ?? <SkeletonText paragraph lineCount={4} />}
    </div>
  );
}

export function TableLoading({ what, columns, rows = 5 }: { what: string; columns: readonly string[]; rows?: number }) {
  return (
    <Loading what={what}>
      <DataTableSkeleton
        headers={columns.map((header) => ({ header, key: header }))}
        columnCount={columns.length}
        rowCount={rows}
        showHeader={false}
        showToolbar={false}
        compact
      />
    </Loading>
  );
}

/** Empty state: a heading and one line of help, never an empty frame. */
export function EmptyState({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="kp-empty">
      <p className="kp-empty__title">{title}</p>
      {children ? <p className="kp-empty__body">{children}</p> : null}
    </div>
  );
}

/** A value core doesn't have yet. Never replaced by a made-up default. */
export function NotReported({ children = 'Not reported yet' }: { children?: string }) {
  return <span className="kp-not-reported">{children}</span>;
}
