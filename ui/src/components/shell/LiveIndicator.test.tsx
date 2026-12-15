import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { renderRoute } from '../../test/render';
import { createFakeStream } from '../../test/stream';

describe('LiveIndicator', () => {
  it.each([
    ['connecting', 'Connecting'],
    ['live', 'Live'],
    ['reconnecting', 'Reconnecting'],
    ['offline', 'Offline'],
  ] as const)('shows %s as "%s" in the header', async (status, label) => {
    renderRoute('/', { stream: createFakeStream(status) });
    const header = await screen.findByRole('banner', { name: 'KubePulse' });

    const indicator = within(header).getByRole('status', { name: `Live updates: ${label}` });
    expect(indicator).toHaveTextContent(label);
    expect(indicator.querySelector('svg')).not.toBeNull();
  });

  it('follows the stream as it drops and recovers', async () => {
    const stream = createFakeStream('live');
    renderRoute('/', { stream });
    expect(await screen.findByRole('status', { name: 'Live updates: Live' })).toBeInTheDocument();

    stream.setStatus('reconnecting');
    expect(screen.getByRole('status', { name: 'Live updates: Reconnecting' })).toBeInTheDocument();
    stream.setStatus('offline');
    expect(screen.getByRole('status', { name: 'Live updates: Offline' })).toBeInTheDocument();
    stream.setStatus('live');
    expect(screen.getByRole('status', { name: 'Live updates: Live' })).toBeInTheDocument();
  });
});
