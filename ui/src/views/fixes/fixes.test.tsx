import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { Fix, FixState } from '../../api/types';
import { overviewFixture } from '../../test/fixtures';
import { buildFix, FIX_POLICY_OFF, FIX_POLICY_ON, FIX_POLICY_PAUSED, FIX_STATES, fixId, fixRoutes, fixWorld, type FixWorld } from '../../test/fixFixtures';
import { S14_INCIDENT_ID } from '../../test/incidentFixtures';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute, renderWritable } from '../../test/render';
import { tokenModeSettingsRoutes } from '../../test/settingsFixtures';
import { ARM_MS } from './ApprovalPanel';

afterEach(() => vi.useRealTimers());

const pathOf = (state: FixState) => `/fixes/${fixId(state)}`;
const open = (world: FixWorld, path: string) => renderWritable(path, { api: fixRoutes(() => world) });
const approveButton = () => screen.getByRole('button', { name: /^Approve/ });
const readBox = () => screen.getByRole('checkbox', { name: /^I have read this change/ });
const nameField = () => screen.getByRole('textbox', { name: 'Your name' });
/** The guard that ignores clicks right after something new has appeared. */
const wait = () => act(() => new Promise((done) => setTimeout(done, ARM_MS + 50)));

async function waiting(world = fixWorld(FIX_POLICY_ON, ['awaiting_approval'])) {
  const page = open(world, pathOf('awaiting_approval'));
  await screen.findByRole('heading', { level: 2, name: 'Your approval' });
  return { world, ...page };
}

describe('the approval panel', () => {
  it('shows the computed change first and the words of the model second', async () => {
    await waiting();
    const panel = screen.getByRole('region', { name: 'Your approval' });
    const facts = within(panel).getByLabelText('The change');
    expect(within(panel).getByText('Nothing has changed yet.')).toBeInTheDocument();
    expect(within(facts).getByText('registry.example/web:v2')).toBeInTheDocument();
    expect(within(facts).getByText('registry.example/web:v1')).toBeInTheDocument();
    expect(within(facts).getByText(/Restarts the pods/)).toBeInTheDocument();
    expect(within(facts).getByText(/hold for 2 min; it is decided within 10 min/)).toBeInTheDocument();
    const words = within(panel).getByText(/The tag v2 does not exist/);
    expect(facts.compareDocumentPosition(words) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(within(panel).getByText('AI')).toBeInTheDocument();
  });

  it('needs the tick and a name, and sends the plan that is on the screen, once', async () => {
    const { world, user } = await waiting();
    await wait();
    expect(approveButton()).toBeDisabled();
    await user.click(readBox());
    expect(approveButton()).toBeDisabled();
    await user.type(nameField(), '  ');
    expect(approveButton()).toBeDisabled();
    await user.type(nameField(), 'Ada ');
    expect(approveButton()).toBeEnabled();
    expect(approveButton()).toHaveTextContent('Approve and change Deployment web');
    await user.dblClick(approveButton());
    expect(await screen.findByRole('heading', { level: 2, name: 'Changing Deployment shop/web' })).toBeInTheDocument();
    expect(world.posts).toEqual([
      { path: `${'/api/v1/fixes/'}${fixId('awaiting_approval')}/approve`, body: { plan_hash: 'a'.repeat(64), candidate_id: 'A1', stated_name: 'Ada' } },
    ]);
  });

  it('is off for a second after it appeared', async () => {
    await waiting();
    fireEvent.click(readBox());
    fireEvent.change(nameField(), { target: { value: 'Ada' } });
    expect(approveButton()).toBeDisabled();
    await wait();
    expect(approveButton()).toBeEnabled();
  });

  it('is never focused by the page, and Enter in the name sends nothing', async () => {
    const { world, user } = await waiting();
    await wait();
    expect(document.activeElement).not.toBe(approveButton());
    await user.click(readBox());
    await user.type(nameField(), 'Ada{Enter}');
    expect(document.activeElement).toBe(nameField());
    expect(approveButton()).toHaveAttribute('type', 'button');
    expect(world.posts).toEqual([]);
  });

  it('clears the tick when another change is chosen, and waits again', async () => {
    const { world, user } = await waiting();
    await wait();
    await user.type(nameField(), 'Ada');
    await user.click(readBox());
    await user.click(screen.getByRole('radio', { name: /Go back to revision 6/ }));
    expect(readBox()).not.toBeChecked();
    expect(approveButton()).toBeDisabled();
    expect(screen.getByText('Cannot tell beforehand whether it removes the cause')).toBeInTheDocument();
    await user.click(readBox());
    await wait();
    await user.click(approveButton());
    await waitFor(() => expect(world.posts).toHaveLength(1));
    expect(world.posts[0]!.body).toMatchObject({ candidate_id: 'A2' });
  });

  it('clears the tick when the plan changes under the reader, and says so', async () => {
    const { world, user, stream } = await waiting();
    await wait();
    await user.type(nameField(), 'Ada');
    await user.click(readBox());
    world.fixes = [buildFix('awaiting_approval', { plan_hash: 'b'.repeat(64) })];
    act(() => void stream.emit('fix.updated', { id: fixId('awaiting_approval'), state: 'awaiting_approval', trigger: {}, verdict: null }));
    expect(await screen.findByText('The plan has changed since you opened this page', undefined, { timeout: 3_000 })).toBeInTheDocument();
    expect(readBox()).not.toBeChecked();
    expect(approveButton()).toBeDisabled();
  });

  it('never repeats an approval that core refused', async () => {
    const world = fixWorld(FIX_POLICY_ON, ['awaiting_approval']);
    const { user } = await waiting(world);
    world.fixes = [buildFix('awaiting_approval', { plan_hash: 'b'.repeat(64) })];
    await wait();
    await user.type(nameField(), 'Ada');
    await user.click(readBox());
    await user.click(approveButton());
    expect(await screen.findByText('The object has changed since this plan')).toBeInTheDocument();
    expect(world.posts).toHaveLength(1);
  });

  it('cannot approve what core says is not possible, and says why', async () => {
    await waiting();
    const radio = screen.getByRole('radio', { name: /Raise the memory limit/ });
    expect(radio).toBeDisabled();
    expect(radio).toHaveAccessibleName(/not possible here: its action is not in remediation.fix.actions/);
  });

  it('preselects nothing when the model found nothing that fits', async () => {
    const fix = buildFix('awaiting_approval');
    const world = fixWorld(FIX_POLICY_ON);
    world.fixes = [{ ...fix, choice: { ...fix.choice!, candidate_id: null, explanation: 'None of these helps.' } }];
    const { user } = await waiting(world);
    expect(screen.getByText('The model found no action that fits')).toBeInTheDocument();
    expect(screen.queryByLabelText('The change')).not.toBeInTheDocument();
    await wait();
    await user.type(nameField(), 'Ada');
    expect(approveButton()).toBeDisabled();
  });

  it('says when no model answered', async () => {
    const fix = buildFix('awaiting_approval');
    const world = fixWorld(FIX_POLICY_ON);
    world.fixes = [{ ...fix, pack: null, choice: { ...fix.choice!, by: 'rules', explanation: null, citations: [], model: null, error: 'timeout: no answer in 300 s' } }];
    await waiting(world);
    expect(screen.getByText(/because the model gave no answer \(timeout: no answer in 300 s\)/)).toBeInTheDocument();
  });

  it('can always be declined, with a reason', async () => {
    const { world, user } = await waiting();
    await user.click(screen.getByRole('button', { name: 'Add a reason for declining' }));
    await user.type(screen.getByRole('textbox', { name: 'Reason (optional)' }), 'Not now');
    await user.click(screen.getByRole('button', { name: 'Decline' }));
    expect(await screen.findByRole('heading', { level: 2, name: 'Declined' })).toBeInTheDocument();
    expect(world.posts[0]!.body).toEqual({ reason: 'Not now' });
  });

  it.each([
    ['off in the chart', fixWorld(FIX_POLICY_OFF, ['awaiting_approval']), 'Approved fixes are off'],
    ['paused', fixWorld(FIX_POLICY_PAUSED, ['awaiting_approval']), 'Fixing is paused'],
    ['after a failed undo', fixWorld({ ...FIX_POLICY_ON, unacknowledged_fix_id: fixId('undo_failed') }, ['awaiting_approval']), 'A failed undo comes first'],
  ])('is not there while fixing is %s, but the change can be read and copied', async (_, world, reason) => {
    await waiting(world);
    expect(await screen.findByText(reason)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Approve/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Decline' })).toBeEnabled();
    expect(screen.getByLabelText('The change')).toBeInTheDocument();
    expect(screen.getByLabelText('Patch of A1')).toBeInTheDocument();
  });

  it('starts anew when what was in the way is gone', async () => {
    const { world, user, stream } = await waiting();
    await wait();
    await user.type(nameField(), 'Ada');
    await user.click(readBox());
    expect(approveButton()).toBeEnabled();
    const again = (policy: FixWorld['policy']) => {
      world.policy = policy;
      act(() => void stream.emit('settings.changed', { keys: ['remediation.fix.paused'], pending_restart: [] }));
    };
    again(FIX_POLICY_PAUSED);
    expect(await screen.findByText('Fixing is paused', undefined, { timeout: 3_000 })).toBeInTheDocument();
    again(FIX_POLICY_ON);
    await waitFor(() => expect(approveButton()).toBeInTheDocument(), { timeout: 3_000 });
    expect(readBox()).not.toBeChecked();
    expect(approveButton()).toBeDisabled();
  });

  it('says when the fixer does not answer', async () => {
    await waiting(fixWorld({ ...FIX_POLICY_ON, fixer: { ready: false, last_seen: null } }, ['awaiting_approval']));
    expect(await screen.findByText('The fixer does not answer')).toBeInTheDocument();
  });

  it('is not there on a read-only dashboard', async () => {
    const world = fixWorld(FIX_POLICY_ON, ['awaiting_approval']);
    renderRoute(pathOf('awaiting_approval'), { api: fixRoutes(() => world) });
    expect(await screen.findByText('This dashboard is read-only')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /^Approve/ })).not.toBeInTheDocument();
  });

  it('exists on no other page', async () => {
    for (const path of ['/fixes', `/incidents/${S14_INCIDENT_ID}`, '/']) {
      const page = open(fixWorld(FIX_POLICY_ON, ['awaiting_approval']), path);
      await screen.findByRole('heading', { level: 1 });
      await screen.findByRole('button', { name: /^Fixing on/ });
      expect(screen.queryByRole('button', { name: /^Approve/ })).not.toBeInTheDocument();
      page.unmount();
    }
  });
});

describe('what each state shows', () => {
  const TITLE: Readonly<Record<FixState, string>> = {
    planning: 'Looking for a fix',
    choosing: 'Looking for a fix',
    checking: 'Looking for a fix',
    awaiting_approval: 'Your approval',
    applying: 'Changing Deployment shop/web',
    verifying: 'Watching whether it works',
    partly_works: 'Partly works',
    undoing: 'Putting the old values back',
    undo_failed: 'The undo failed',
    fixed: 'Worked',
    undone: 'Undone: the old values are back',
    superseded: 'Someone else changed the same field',
    no_action: 'No fix to offer',
    refused: 'Nothing was changed',
    rejected: 'Declined',
    expired: 'Expired',
    failed: 'Nothing was changed',
  };
  it.each(FIX_STATES)('%s', async (state) => {
    open(fixWorld(FIX_POLICY_ON, [state]), pathOf(state));
    expect(await screen.findByRole('heading', { level: 2, name: TITLE[state] })).toBeInTheDocument();
    expect(within(screen.getByLabelText('Stages')).getAllByRole('listitem')).toHaveLength(5);
    expect(within(screen.getByLabelText('History')).getAllByRole('listitem').length).toBeGreaterThan(0);
    expect(screen.queryByRole('button', { name: /^Approve/ }) !== null).toBe(state === 'awaiting_approval');
  });

  it('watches with a row for each signal, and can be undone at once', async () => {
    const world = fixWorld(FIX_POLICY_ON, ['verifying']);
    const { user } = open(world, pathOf('verifying'));
    const table = await screen.findByRole('table', { name: 'Signals' });
    expect(within(table).getByText('Not yet')).toBeInTheDocument();
    expect(within(table).getByText('Met')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Undo now' }));
    expect(await screen.findByRole('button', { name: 'Undo requested' })).toBeDisabled();
    expect(world.posts.map((p) => p.path)).toEqual([`/api/v1/fixes/${fixId('verifying')}/undo`]);
  });

  it('lets a person keep what partly works', async () => {
    const world = fixWorld(FIX_POLICY_ON, ['partly_works']);
    const { user } = open(world, pathOf('partly_works'));
    await user.click(await screen.findByRole('button', { name: 'Keep this change' }));
    expect(await screen.findByRole('heading', { level: 2, name: 'Worked' })).toBeInTheDocument();
    expect(screen.getAllByText('Kept by a person').length).toBeGreaterThan(0);
  });

  it('says what to do after a failed undo, and lets a person confirm it while fixing is off', async () => {
    const world = fixWorld({ ...FIX_POLICY_OFF, unacknowledged_fix_id: fixId('undo_failed') }, ['undo_failed']);
    const { user } = open(world, pathOf('undo_failed'));
    expect(await screen.findByLabelText('Undo command')).toHaveTextContent('kubectl patch deployment.apps/web');
    expect(screen.getByRole('table', { name: 'Values that are live now' })).toBeInTheDocument();
    const confirm = screen.getByRole('button', { name: 'I have seen this' });
    expect(confirm).toBeDisabled();
    await user.type(nameField(), 'Ada');
    await user.click(confirm);
    expect(await screen.findByText(/New fixes are possible again/)).toBeInTheDocument();
    expect(world.posts[0]!.body).toEqual({ stated_name: 'Ada' });
  });

  it('gives a checkmark only when every signal was met', async () => {
    const half: Fix = buildFix('fixed');
    half.verification!.signals = half.verification!.signals.map((s, i) => (i === 0 ? { ...s, result: 'missing' } : s));
    const world = fixWorld(FIX_POLICY_ON);
    world.fixes = [half];
    open(world, pathOf('fixed'));
    await screen.findByRole('heading', { level: 2, name: 'Worked' });
    const label = screen.getAllByText('Worked').find((e) => e.closest('.kp-status'));
    expect(label!.closest('.kp-status')).toHaveClass('kp-status--partial');
  });

  it('announces a state that arrives while the page is open, without taking the focus', async () => {
    const world = fixWorld(FIX_POLICY_ON, ['checking']);
    const { stream } = open(world, pathOf('checking'));
    await screen.findByRole('heading', { level: 2, name: 'Looking for a fix' });
    const focused = document.activeElement;
    world.fixes = [{ ...buildFix('awaiting_approval'), id: fixId('checking') }];
    act(() => void stream.emit('fix.updated', { id: fixId('checking'), state: 'awaiting_approval', trigger: {}, verdict: null }));
    await waitFor(() => expect(screen.getByRole('heading', { level: 2, name: 'Your approval' })).toBeInTheDocument(), { timeout: 3_000 });
    expect(screen.getAllByRole('status').some((s) => s.textContent === 'Waiting for your approval')).toBe(true);
    expect(document.activeElement).toBe(focused);
  });

  it('says when core does not know the fix', async () => {
    open(fixWorld(FIX_POLICY_ON), pathOf('fixed'));
    expect(await screen.findByText('Fix not found')).toBeInTheDocument();
  });
});

describe('the list', () => {
  it('puts a failed undo first, then what waits, what is on its way, and the history', async () => {
    open(fixWorld({ ...FIX_POLICY_ON, unacknowledged_fix_id: fixId('undo_failed') }, FIX_STATES), '/fixes');
    const first = await screen.findByRole('table', { name: 'Fixes waiting for a person' });
    const states = within(first).getAllByRole('row').slice(1).map((row) => within(row).getAllByRole('cell')[1]!.textContent);
    expect(states[0]).toBe('Undo failed');
    expect(new Set(states)).toEqual(new Set(['Undo failed', 'Waiting for your approval', 'Partly works']));
    expect(within(screen.getByRole('table', { name: 'Fixes in progress' })).getAllByRole('row')).toHaveLength(7);
    const history = await screen.findByRole('table', { name: 'Earlier fixes' });
    expect(within(history).queryByText('Undo failed')).not.toBeInTheDocument();
    expect(within(history).getByText('Declined')).toBeInTheDocument();
  });

  it('says that the feature is off, and still shows earlier fixes', async () => {
    renderRoute('/fixes', { api: fixRoutes(() => fixWorld(FIX_POLICY_OFF, ['fixed'])) });
    expect(await screen.findByText('Approved fixes are off, which is the default.')).toBeInTheDocument();
    expect(await screen.findByRole('link', { name: /Undo the change to Deployment/ })).toHaveAttribute('href', pathOf('fixed'));
    expect(screen.queryByRole('button', { name: /^Fixing/ })).not.toBeInTheDocument();
  });

  it('reads as cards on a phone', async () => {
    setViewportWidth(360);
    open(fixWorld(FIX_POLICY_ON, ['awaiting_approval']), '/fixes');
    expect(await screen.findByRole('list', { name: 'Fixes waiting for a person' })).toBeInTheDocument();
  });
});

describe('on an incident', () => {
  it('asks for a fix and opens its page', async () => {
    const world = fixWorld(FIX_POLICY_ON);
    const { user, router } = open(world, `/incidents/${S14_INCIDENT_ID}`);
    await user.click(await screen.findByRole('button', { name: 'Find a fix' }));
    await waitFor(() => expect(router.state.location.pathname).toBe('/fixes/fx_00000000000000ff'));
    expect(world.posts).toEqual([{ path: `/api/v1/incidents/${S14_INCIDENT_ID}/fixes`, body: { model: true } }]);
  });

  it('shows the latest fix in one line, and no second plan while it is open', async () => {
    open(fixWorld(FIX_POLICY_ON, ['awaiting_approval']), `/incidents/${S14_INCIDENT_ID}`);
    const section = await screen.findByRole('region', { name: 'Fix' });
    expect(within(section).getByText('Waiting for your approval')).toBeInTheDocument();
    expect(within(section).queryByRole('button')).not.toBeInTheDocument();
  });

  it('says nothing about fixes while the feature is off', async () => {
    open(fixWorld(FIX_POLICY_OFF), `/incidents/${S14_INCIDENT_ID}`);
    await screen.findByRole('region', { name: 'Likely cause' });
    expect(screen.queryByRole('region', { name: 'Fix' })).not.toBeInTheDocument();
  });
});

describe('on every page', () => {
  const failed = { ...overviewFixture, fixes: { waiting: 0, watching: 0, undo_failed: 1 } };

  it('a failed undo stays in view until somebody has seen it', async () => {
    const world = fixWorld({ ...FIX_POLICY_ON, unacknowledged_fix_id: fixId('undo_failed') }, ['undo_failed']);
    const { user, router } = renderWritable('/nodes', { api: { ...fixRoutes(() => world), 'GET /api/v1/overview': { body: failed } } });
    expect(await screen.findByText('The undo of a fix failed')).toBeInTheDocument();
    await screen.findByRole('button', { name: /^Fixing on/ });
    await user.click(screen.getByRole('button', { name: 'See what to do' }));
    await waitFor(() => expect(router.state.location.pathname).toBe(pathOf('undo_failed')));
    await screen.findByRole('heading', { level: 2, name: 'The undo failed' });
    expect(screen.queryByText(/^The undo of a fix failed/)).not.toBeInTheDocument();
  });

  it('fixing can be paused with one click, and resuming asks first', async () => {
    const world = fixWorld(FIX_POLICY_ON);
    const settings = tokenModeSettingsRoutes();
    const puts: unknown[] = [];
    const put = (request: { body: unknown }) => {
      puts.push(request.body);
      world.policy = puts.length === 1 ? FIX_POLICY_PAUSED : FIX_POLICY_ON;
      return { body: { items: [], pending_restart: [], rejected: [], writes_enabled: true } };
    };
    const { user, stream } = renderWritable('/nodes', { api: { ...settings.routes, ...fixRoutes(() => world), 'PUT /api/v1/settings': put } });
    await user.click(await screen.findByRole('button', { name: 'Fixing on' }));
    await user.click(await screen.findByRole('menuitem', { name: 'Pause fixing' }));
    await waitFor(() => expect(puts).toEqual([{ set: { 'remediation.fix.paused': true }, reset: [] }]));
    act(() => void stream.emit('settings.changed', { keys: ['remediation.fix.paused'], pending_restart: [] }));
    await user.click(await screen.findByRole('button', { name: 'Fixing paused' }, { timeout: 3_000 }));
    await user.click(await screen.findByRole('menuitem', { name: 'Resume fixing…' }));
    const dialog = await screen.findByRole('dialog', { name: 'Resume fixing?' });
    expect(within(dialog).getByText(/namespace shop, ConfigMap kube-system\/coredns/)).toBeInTheDocument();
    await waitFor(() => expect(within(dialog).getByRole('button', { name: 'Cancel' })).toHaveFocus());
    expect(puts).toHaveLength(1);
    await user.click(within(dialog).getByRole('button', { name: 'Resume fixing' }));
    await waitFor(() => expect(puts[1]).toEqual({ set: { 'remediation.fix.paused': false }, reset: [] }));
  });

  it('a plan that is ready elsewhere raises one toast', async () => {
    const world = fixWorld(FIX_POLICY_ON, ['awaiting_approval']);
    const { stream, user, router } = open(world, '/nodes');
    await screen.findByRole('heading', { level: 1, name: 'Nodes' });
    const event = { id: fixId('awaiting_approval'), state: 'awaiting_approval', trigger: {}, verdict: null };
    act(() => {
      stream.emit('fix.updated', event);
      stream.emit('fix.updated', event);
    });
    expect(await screen.findAllByText('A fix waits for your approval')).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: 'Review fix' }));
    await waitFor(() => expect(router.state.location.pathname).toBe(pathOf('awaiting_approval')));
  });
});
