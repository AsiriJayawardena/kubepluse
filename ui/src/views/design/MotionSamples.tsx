import { Button, SkeletonText } from '@carbon/react';
import { useRef, useState } from 'react';

import { LiveValue } from '../../motion/LiveValue';
import { useGlide } from '../../motion/useGlide';
import { useLeave, useLeaving } from '../../motion/useLeaving';
import { usePresence } from '../../motion/usePresence';
import { useReducedMotion } from '../../motion/useReducedMotion';

const NAMES = ['worker-1', 'worker-2', 'worker-3', 'worker-4', 'worker-5'];
const same = (name: string) => name;

function PanelSample() {
  const [open, setOpen] = useState(true);
  const ref = useRef<HTMLDivElement>(null);
  const { present, leaving } = usePresence(open, ref);
  return (
    <div className="kp-design__sample">
      <Button size="sm" kind="tertiary" onClick={() => setOpen(!open)}>
        {open ? 'Hide the panel' : 'Show the panel'}
      </Button>
      <div className="kp-design__stage">
        {present ? (
          <div ref={ref} className="kp-design__panel" data-kp-leaving={leaving || undefined}>
            A panel comes from the side and goes back to it.
          </div>
        ) : null}
      </div>
    </div>
  );
}

function RowSample({ name, leaving, gone }: { name: string; leaving: boolean; gone: (id: string) => void }) {
  const ref = useLeave<HTMLLIElement>(name, leaving, gone);
  return (
    <li ref={ref} className="kp-design__row" data-kp-leaving={leaving || undefined}>
      {name}
    </li>
  );
}

function ListSample() {
  const [names, setNames] = useState<readonly string[]>(NAMES.slice(0, 4));
  const { shown, gone } = useLeaving(names, same);
  const list = useRef<HTMLUListElement>(null);
  useGlide(list, names);
  const missing = NAMES.find((name) => !names.includes(name));
  return (
    <div className="kp-design__sample">
      <div className="kp-design__buttons">
        <Button size="sm" kind="tertiary" disabled={names.length === 0} onClick={() => setNames(names.slice(1))}>
          Remove the first
        </Button>
        <Button size="sm" kind="tertiary" disabled={!missing} onClick={() => missing && setNames([missing, ...names])}>
          Add one
        </Button>
      </div>
      <ul ref={list} className="kp-design__rows">
        {shown.map(({ item, leaving }) => (
          <RowSample key={item} name={item} leaving={leaving} gone={gone} />
        ))}
      </ul>
    </div>
  );
}

function ValueSample() {
  const [count, setCount] = useState(3);
  return (
    <div className="kp-design__sample">
      <Button size="sm" kind="tertiary" onClick={() => setCount(count + 1)}>
        One more
      </Button>
      <p>
        <LiveValue value={count}>{count} open findings</LiveValue>
      </p>
    </div>
  );
}

function LoadingSample() {
  const [loading, setLoading] = useState(false);
  const load = (ms: number) => {
    setLoading(true);
    window.setTimeout(() => setLoading(false), ms);
  };
  return (
    <div className="kp-design__sample">
      <div className="kp-design__buttons">
        <Button size="sm" kind="tertiary" onClick={() => load(100)}>
          Load in 0.1 s
        </Button>
        <Button size="sm" kind="tertiary" onClick={() => load(1_000)}>
          Load in 1 s
        </Button>
      </div>
      <div className="kp-design__loaded">
        {loading ? (
          <div className="kp-comes-late">
            <SkeletonText paragraph lineCount={2} />
          </div>
        ) : (
          <p className="kp-appears">A skeleton shows only when the answer takes longer than 150 ms; then the content fades in.</p>
        )}
      </div>
    </div>
  );
}

/** The movements of docs/specs/ui-design.md ("Motion"), to try by hand. */
export function MotionSamples() {
  const reduced = useReducedMotion();
  return (
    <section aria-labelledby="kp-design-motion">
      <h2 id="kp-design-motion" className="kp-page__section-title">
        Motion
      </h2>
      <p className="kp-prose">
        {reduced
          ? 'This system asks for less motion: everything below changes at once.'
          : 'This system allows motion. Turn on "reduce motion" in its settings to see every sample change at once.'}
      </p>
      <h3 className="kp-design__heading">Panels, drawers and toasts</h3>
      <PanelSample />
      <h3 className="kp-design__heading">Neighbours glide</h3>
      <ListSample />
      <h3 className="kp-design__heading">A value that changed</h3>
      <ValueSample />
      <h3 className="kp-design__heading">Skeleton, then content</h3>
      <LoadingSample />
    </section>
  );
}
