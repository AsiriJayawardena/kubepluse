import { DataTableSkeleton, SkeletonText } from '@carbon/react';
import { useState, type ReactNode } from 'react';

/**
 * Loading state: Carbon skeletons inside a labelled, busy status region. It stays out of sight for
 * 150 ms, so an answer that comes at once never flashes one. Sections below one that shows it wait
 * (data.scss, "kp-section").
 */
export function Loading({ what, children }: { what: string; children?: ReactNode }) {
  return (
    <div role="status" aria-busy="true" aria-label={`Loading ${what}`} className="kp-loading kp-comes-late">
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
      />
    </Loading>
  );
}

/** The first section of a detail page while core answers: its title, and labelled values under it. */
export function SummaryLoading({ what, title = 'Summary', rows = 6 }: { what: string; title?: string; rows?: number }) {
  return (
    <Loading what={what}>
      <div className="kp-section" aria-hidden="true">
        <p className="kp-section__title">{title}</p>
        <div className="kp-kv">
          {Array.from({ length: rows }, (_, i) => (
            <div key={i} className="kp-kv__row">
              <SkeletonText className="kp-kv__label kp-kv__bone" width={i % 2 === 0 ? '7rem' : '5rem'} />
              <SkeletonText className="kp-kv__bone" width={i % 3 === 0 ? '18rem' : '12rem'} />
            </div>
          ))}
        </div>
      </div>
    </Loading>
  );
}

/**
 * The skeleton while `pending`, then the content. What took a skeleton's place fades in once. A query
 * that failed and tries again is pending again: the box around that skeleton keeps the sections below
 * on the page, since they are being read by then.
 */
export function Loads({ pending, skeleton, children }: { pending: boolean; skeleton: ReactNode; children: ReactNode }) {
  const [waited, setWaited] = useState(pending);
  const [answered, setAnswered] = useState(!pending);
  if (pending && !waited) setWaited(true);
  if (!pending && !answered) setAnswered(true);
  if (pending) return answered ? <div>{skeleton}</div> : skeleton;
  return waited ? <div className="kp-appears">{children}</div> : children;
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
