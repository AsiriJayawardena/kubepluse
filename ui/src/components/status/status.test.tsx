import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { SeverityLabel } from './SeverityLabel';
import { compareSeverity, SEVERITIES, SEVERITY_LABEL } from './severity';
import { StateLabel, type StateKind } from './StateLabel';

const STATES: readonly StateKind[] = [
  'ok',
  'investigate',
  'pause',
  'failed',
  'progress',
  'unknown',
  'partial',
  'waiting',
  'undone',
];

function iconMarkup(element: HTMLElement): string {
  const svg = element.querySelector('svg');
  if (!svg) throw new Error('no icon');
  return svg.innerHTML;
}

describe('SeverityLabel', () => {
  it.each(SEVERITIES)('renders %s as icon plus text, with the icon hidden from screen readers', (severity) => {
    render(<SeverityLabel severity={severity} />);
    const label = screen.getByText(SEVERITY_LABEL[severity]).closest('.kp-status') as HTMLElement;

    expect(label).toHaveClass('kp-status', `kp-status--${severity}`);
    expect(label.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
  });

  it('gives every severity a different icon shape, so colour is never the only signal', () => {
    const { container } = render(
      <>
        {SEVERITIES.map((s) => (
          <SeverityLabel key={s} severity={s} />
        ))}
      </>,
    );
    const shapes = [...container.querySelectorAll<HTMLElement>('.kp-status')].map(iconMarkup);
    expect(new Set(shapes).size).toBe(SEVERITIES.length);
  });

  it('takes custom text, such as a count', () => {
    render(<SeverityLabel severity="critical">3 critical</SeverityLabel>);
    expect(screen.getByText('3 critical')).toBeInTheDocument();
  });

  it('sorts highest first', () => {
    expect([...SEVERITIES].reverse().sort(compareSeverity)).toEqual([...SEVERITIES]);
  });
});

describe('StateLabel', () => {
  it('gives every state a different icon shape and always shows its text', () => {
    const { container } = render(
      <>
        {STATES.map((state) => (
          <StateLabel key={state} state={state} label={`label ${state}`} />
        ))}
      </>,
    );
    for (const state of STATES) expect(screen.getByText(`label ${state}`)).toBeInTheDocument();
    const shapes = [...container.querySelectorAll<HTMLElement>('.kp-status')].map(iconMarkup);
    expect(new Set(shapes).size).toBe(STATES.length);
  });
});
