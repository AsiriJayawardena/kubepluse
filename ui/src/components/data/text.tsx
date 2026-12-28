import { Button } from '@carbon/react';
import { ChevronDown, ChevronRight } from '@carbon/icons-react';
import { Fragment, useId, useState, type ReactNode } from 'react';

import { LiveValue } from '../../motion/LiveValue';

/**
 * An empty value: an em dash on screen, and `label` ("Not applicable" by default) for screen
 * readers, so nothing reads as a stray word like "None". Use NotReported instead for a value core
 * hasn't reported yet: that is unknown, not empty.
 */
export function EmptyValue({ label = 'Not applicable' }: { label?: string }) {
  return (
    <span className="kp-empty-value">
      <span aria-hidden="true">—</span>
      <span className="kp-visually-hidden">{label}</span>
    </span>
  );
}

/** A number, or words around one, that can change while it is on the screen. */
export function Num({ value }: { value: string | number }) {
  return (
    <LiveValue value={value} className="kp-num">
      {value}
    </LiveValue>
  );
}

const BREAK_AFTER = /([./_=:,@])/;

/**
 * Inserts line-break opportunities after `.`, `/`, `_`, `=`, `:`, `,` and `@`, so field paths,
 * object keys and regexes wrap at their separators instead of mid-word (hyphens already break).
 * The text content is unchanged.
 */
function breakable(text: string): ReactNode {
  const parts = text.split(BREAK_AFTER);
  if (parts.length === 1) return text;
  return parts.map((part, i) =>
    BREAK_AFTER.test(part) ? (
      <Fragment key={i}>
        {part}
        <wbr />
      </Fragment>
    ) : (
      part
    ),
  );
}

/** Plain text with the same break opportunities (object names, paths outside code). */
export function Breakable({ text }: { text: string }) {
  return <>{breakable(text)}</>;
}

/** An id, field path, selector or flag in Plex Mono that wraps at its separators. */
export function Mono({ children, className }: { children: string; className?: string }) {
  return <code className={['kp-code', 'kp-mono', className].filter(Boolean).join(' ')}>{breakable(children)}</code>;
}

/** Text longer than this gets a More / Less toggle when clamped. */
const LONG_TEXT = 110;

/**
 * Long text clamped to two lines with a More toggle that shows all of it in place. Short text is
 * shown as is.
 */
export function ClampedText({ text, lines = 2 }: { text: string; lines?: 2 | 3 }) {
  const [open, setOpen] = useState(false);
  const id = useId();
  if (text.length <= LONG_TEXT) return <span className="kp-clamped__text">{text}</span>;
  return (
    <span className="kp-clamped">
      <span id={id} className={open ? 'kp-clamped__text' : `kp-clamped__text kp-clamp kp-clamp--${lines}`}>
        {text}
      </span>
      <Button
        kind="ghost"
        size="sm"
        className="kp-clamped__toggle"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((v) => !v)}
      >
        {open ? 'Less' : 'More'}
      </Button>
    </span>
  );
}

export interface DisclosureProps {
  /** Button text while closed, e.g. "Show condition". */
  label: string;
  /** Button text while open; defaults to `label`. */
  openLabel?: string;
  children: ReactNode;
  defaultOpen?: boolean;
  className?: string;
}

/**
 * A ghost button that shows and hides details below it (aria-expanded, aria-controls). Details are
 * rendered only while open. Used for raw data behind human text, curator notes, and filters on
 * small screens.
 */
export function Disclosure({ label, openLabel, children, defaultOpen = false, className }: DisclosureProps) {
  const [open, setOpen] = useState(defaultOpen);
  const id = useId();
  return (
    <div className={['kp-disclosure', className].filter(Boolean).join(' ')}>
      <Button
        kind="ghost"
        size="sm"
        renderIcon={open ? ChevronDown : ChevronRight}
        iconDescription=""
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen((v) => !v)}
        className="kp-disclosure__toggle"
      >
        {open ? (openLabel ?? label) : label}
      </Button>
      <div id={id} hidden={!open} className="kp-disclosure__body">
        {open ? children : null}
      </div>
    </div>
  );
}
