import type { ReactNode } from 'react';

export interface Stat {
  label: string;
  /** null: not reported (shown as "?"). */
  value: number | null;
  /** Draws attention to a non-zero count, e.g. entries that fired. */
  emphasis?: boolean;
}

/**
 * A compact row of counts ("Applicable 34 · Evaluated 34 · Fired 3"). Visual only: `summary` is
 * the same information as one sentence for screen readers, so they don't read a list of numbers
 * out of context.
 */
export function StatList({ stats, summary, label }: { stats: readonly Stat[]; summary: ReactNode; label?: string }) {
  return (
    <div className="kp-stats" role={label ? 'group' : undefined} aria-label={label}>
      <p className="kp-visually-hidden">{summary}</p>
      <dl className="kp-stats__list" aria-hidden="true">
        {stats.map((stat) => (
          <div key={stat.label} className={stat.emphasis && stat.value ? 'kp-stat kp-stat--emphasis' : 'kp-stat'}>
            <dt className="kp-stat__label">{stat.label}</dt>
            <dd className="kp-stat__value">{stat.value === null ? '?' : stat.value}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
