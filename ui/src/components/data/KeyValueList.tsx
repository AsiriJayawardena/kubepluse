import type { ReactNode } from 'react';

import { NotReported } from './states';

export interface KeyValue {
  label: string;
  /** null or undefined renders "Not reported yet". */
  value: ReactNode;
}

/** A definition list of labelled values. */
export function KeyValueList({ items, label }: { items: readonly KeyValue[]; label?: string }) {
  return (
    <dl className="kp-kv" aria-label={label}>
      {items.map((item) => (
        <div key={item.label} className="kp-kv__row">
          <dt className="kp-kv__label">{item.label}</dt>
          <dd className="kp-kv__value">{item.value ?? <NotReported />}</dd>
        </div>
      ))}
    </dl>
  );
}
