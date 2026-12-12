import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import { FEEDBACK_KINDS, roleForKind } from './kinds';
import { Notice } from './Notice';

describe('Notice', () => {
  it.each(FEEDBACK_KINDS)('renders %s as a low-contrast Carbon notice with the kp-notice classes', (kind) => {
    render(<Notice kind={kind} title="Showing stale data" body="Last updated 3 minutes ago." />);
    const notice = screen.getByRole(roleForKind(kind));

    expect(notice).toHaveClass(
      'kp-notice',
      `kp-notice--${kind}`,
      'cds--inline-notification',
      'cds--inline-notification--low-contrast',
      `cds--inline-notification--${kind}`,
    );
    expect(notice).toHaveTextContent('Showing stale data');
    expect(notice).toHaveTextContent('Last updated 3 minutes ago.');
  });

  it('announces info and success politely, warnings and errors as alerts', () => {
    expect(roleForKind('info')).toBe('status');
    expect(roleForKind('success')).toBe('status');
    expect(roleForKind('warning')).toBe('alert');
    expect(roleForKind('error')).toBe('alert');
  });

  it('marks notices that sit on a layer', () => {
    render(<Notice kind="error" title="Load failed" onLayer />);
    expect(screen.getByRole('alert')).toHaveClass('kp-notice--on-layer');
  });

  it('is not dismissible by default', () => {
    render(<Notice kind="info" title="Assessment completed" />);
    expect(screen.queryByRole('button')).toBeNull();
  });

  it('calls onClose when dismissed', async () => {
    const onClose = vi.fn();
    render(<Notice kind="info" title="Assessment completed" dismissible onClose={onClose} />);
    await userEvent.click(screen.getByRole('button'));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});
