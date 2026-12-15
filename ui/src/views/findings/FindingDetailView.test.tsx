import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { never } from '../../test/api';
import { criticalFinding, findingDetailFixture } from '../../test/fixtures';
import { renderRoute } from '../../test/render';

const PATH = `/findings/${criticalFinding.id}`;

describe('FindingDetailView', () => {
  it('shows loading while the finding loads', () => {
    renderRoute(PATH, { api: { 'GET /api/v1/findings/:id': never } });
    expect(screen.getByRole('status', { name: 'Loading the finding' })).toBeInTheDocument();
  });

  it('shows the selector before and after, with the node that drops out', async () => {
    renderRoute(PATH);

    expect(await screen.findByText(/the selection becomes empty/)).toBeInTheDocument();
    const diff = screen.getByRole('list', { name: 'Selection before and after' });
    const cp = within(diff).getByRole('link', { name: 'cp-1' });
    expect(cp).toHaveAttribute('href', '/nodes/cp-1');
    expect(cp.closest('li')).toHaveClass('kp-diff__line--removed');
    expect(within(diff).getByText('(no longer selected)')).toBeInTheDocument();
    expect(screen.getByText('has(node-role.kubernetes.io/master)')).toBeInTheDocument();
  });

  it('shows the summary, what to do and the assessment link', async () => {
    renderRoute(PATH);

    expect(await screen.findByRole('heading', { level: 1, name: findingDetailFixture.kb_entry?.title })).toBeInTheDocument();
    expect(screen.getByText(criticalFinding.message)).toBeInTheDocument();
    const summary = screen.getByRole('region', { name: 'Summary' });
    expect(within(summary).getByText('Critical')).toBeInTheDocument();
    expect(within(summary).getByText('BGPPeer peer-with-route-reflectors')).toBeInTheDocument();
    expect(within(summary).getByText('1.23 → 1.24')).toBeInTheDocument();
    expect(within(summary).getByText('95%')).toBeInTheDocument();
    expect(within(summary).getByRole('link', { name: 'to-1-24' })).toHaveAttribute('href', '/readiness?assessment=to-1-24');
    expect(screen.getByText(criticalFinding.remediation_hint ?? '')).toBeInTheDocument();
  });

  it('links the KB entry sources with their quotes and marks a draft entry', async () => {
    renderRoute(PATH);

    const kb = await screen.findByRole('region', { name: 'Knowledge base entry' });
    const source = within(kb).getByRole('link', { name: /upcoming-changes-in-kubernetes-1-24.*opens in a new tab/ });
    expect(source).toHaveAttribute('href', 'https://kubernetes.io/blog/2022/04/07/upcoming-changes-in-kubernetes-1-24/');
    expect(source).toHaveAttribute('target', '_blank');
    expect(source).toHaveAttribute('rel', 'noopener noreferrer');
    expect(within(kb).getByText('The node-role.kubernetes.io/master label is removed.')).toBeInTheDocument();
    expect(within(kb).getByText('Draft: not yet verified by the author')).toBeInTheDocument();
    expect(within(kb).getByText('selector_depends_on_label')).toBeInTheDocument();
  });

  it('shows the history', async () => {
    renderRoute(PATH);
    const history = await screen.findByRole('table', { name: 'Finding history' });
    expect(within(history).getByText('Opened')).toBeInTheDocument();
  });

  it("falls back to the finding's own sources when the KB entry is gone", async () => {
    renderRoute(PATH, { api: { 'GET /api/v1/findings/:id': { body: { ...findingDetailFixture, kb_entry: null } } } });
    expect(await screen.findByText('KB entry not loaded')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /upcoming-changes-in-kubernetes-1-24/ })).toBeInTheDocument();
  });

  it('says when the finding does not exist', async () => {
    renderRoute('/findings/f_nope');
    expect(await screen.findByRole('alert')).toHaveTextContent('Finding not found');
  });
});
