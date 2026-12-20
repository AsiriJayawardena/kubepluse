import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { resetAuth } from '../../api/auth';
import { problem } from '../../test/api';
import { setViewportWidth } from '../../test/matchMedia';
import { renderRoute } from '../../test/render';
import { problemWith, tokenModeSettingsRoutes } from '../../test/settingsFixtures';
import { resetOwnWrites } from '../../sse/ownWrites';
import { controlFor, formatValue, fromEdit, groupFields, sameValue } from './settingsModel';
import { readSettingsFailure } from './settingsErrors';
import { ApiError } from '../../api/client';

vi.setConfig({ testTimeout: 20_000 });

beforeEach(() => resetOwnWrites());
afterEach(() => resetAuth());

const config = () => screen.findByRole('region', { name: 'Settings' });
const field = async (name: string) => within(await config()).findByRole('group', { name: `${name} setting` });
const OVERRIDE = { value: 'gpt-4o', updated_at: '2026-12-15T12:00:00Z', updated_by: 'dashboard-token' };

describe('settingsModel', () => {
  it('builds a control from each value schema', () => {
    expect(controlFor({ enum: ['a', 'b'], type: 'string' })).toEqual({ kind: 'enum', options: ['a', 'b'] });
    expect(controlFor({ maximum: 2, minimum: 0, type: 'number' })).toMatchObject({ kind: 'number', integer: false, min: 0, max: 2, nullable: false });
    expect(controlFor({ anyOf: [{ type: 'integer' }, { type: 'null' }] })).toMatchObject({ kind: 'number', integer: true, nullable: true });
    expect(controlFor({ type: 'boolean' })).toEqual({ kind: 'boolean' });
    expect(controlFor({ items: { enum: ['ips'], type: 'string' }, type: 'array' })).toEqual({ kind: 'multi', options: ['ips'] });
    expect(controlFor({ items: { $ref: '#/$defs/X' }, type: 'array' })).toEqual({ kind: 'json' });
  });

  it('checks bounds and turns edits into stored values', () => {
    const number = controlFor({ maximum: 1, minimum: 0, type: 'number' });
    expect(fromEdit(number, 2)).toEqual({ ok: false, error: 'Must be at most 1.' });
    expect(fromEdit(number, '')).toEqual({ ok: false, error: 'Enter a number.' });
    expect(fromEdit(number, 0.5)).toEqual({ ok: true, value: 0.5 });
    expect(fromEdit(controlFor({ anyOf: [{ type: 'integer' }, { type: 'null' }] }), '')).toEqual({ ok: true, value: null });
    expect(fromEdit({ kind: 'json' }, '[1')).toMatchObject({ ok: false });
    expect(sameValue({ a: [1, 2] }, { a: [1, 2] })).toBe(true);
    expect(formatValue(['ips', 'tokens'])).toBe('ips, tokens');
  });

  it('groups fields by key prefix', () => {
    const groups = groupFields([{ key: 'incidents.explain' }, { key: 'incidents.openAfterSeconds' }, { key: 'remediation.mode' }] as never);
    expect(groups.map((g) => [g.group.id, g.fields.length])).toEqual([['incident-analysis', 1], ['provider', 1], ['incident-timers', 1]]);
  });

  it('reads core refusals per key', () => {
    const invalid = readSettingsFailure(
      new ApiError(422, { type: 'https://x/problems/invalid-settings', title: 't', status: 422, detail: 'd' }, 'x', {
        extensions: { errors: [{ key: 'a.b', message: 'too big' }] },
      }),
    );
    expect(invalid.byKey.get('a.b')).toBe('too big');
    const notWritable = readSettingsFailure(
      new ApiError(400, { type: 'https://x/problems/setting-not-writable', title: 't', status: 400, detail: 'd' }, 'x', { extensions: { keys: ['k'] } }),
    );
    expect(notWritable.byKey.get('k')).toMatch(/Helm release/);
  });
});

describe('Settings editor', () => {
  it('edits several fields, reviews them, and sends one PUT', async () => {
    const core = tokenModeSettingsRoutes();
    const { user, api, notifications } = renderRoute('/settings', { api: core.routes });
    const section = await config();
    await user.selectOptions(await within(section).findByLabelText('Explain with AI'), 'auto');
    fireEvent.change(within(section).getByLabelText('Temperature'), { target: { value: '0.5' } });
    fireEvent.change(within(section).getByLabelText('Pause threshold'), { target: { value: '0.9' } });

    await user.click(within(section).getByRole('button', { name: 'Review 3 changes' }));
    const review = within(section).getByRole('group', { name: 'These settings will change' });
    expect(within(review).getAllByRole('listitem')).toHaveLength(3);
    expect(within(review).getByText('incidents.explain')).toBeInTheDocument();
    // The restart key is flagged, with the restart command.
    expect(within(review).getAllByText('Applies on restart')).toHaveLength(1);
    expect(within(review).getByText(/rollout restart deploy\/kubepulse-core/)).toBeInTheDocument();
    expect(api.callsTo('PUT', '/api/v1/settings')).toHaveLength(0);

    await user.click(within(section).getByRole('button', { name: 'Save 3 changes' }));
    await waitFor(() => expect(core.puts).toHaveLength(1));
    expect(core.puts[0]).toEqual({
      set: { 'incidents.explain': 'auto', 'remediation.provider.temperature': 0.5, 'intelligence.runtime.thresholds.pause': 0.9 },
    });
    expect(await within(section).findByText('Saved 3 changes')).toBeInTheDocument();
    // The restart key now shows as pending, and the override's author.
    const pause = await field('Pause threshold');
    expect(within(pause).getByText('Restart pending')).toBeInTheDocument();
    expect(within(pause).getByText('Runtime override')).toBeInTheDocument();
    expect(within(pause).getByText('dashboard-token')).toBeInTheDocument();
    expect(notifications.getState().toasts.some((t) => t.title === 'Settings saved')).toBe(true);
  });

  it('shows core refusals at the field they name and keeps the edit', async () => {
    const core = tokenModeSettingsRoutes();
    const { user } = renderRoute('/settings', { api: core.routes });
    const section = await config();
    fireEvent.change(await within(section).findByLabelText('Model'), { target: { value: 'refused-model' } });
    await user.click(within(section).getByRole('button', { name: 'Review 1 change' }));
    await user.click(within(section).getByRole('button', { name: 'Save 1 change' }));
    expect(await within(section).findByText('Core refused these values')).toBeInTheDocument();
    const model = await field('Model');
    expect(within(model).getByText('The provider does not serve this model.')).toBeInTheDocument();
    expect(within(model).getByLabelText('Model')).toHaveValue('refused-model');
    // Editing the field clears its message.
    fireEvent.change(within(model).getByLabelText('Model'), { target: { value: 'gpt-4o' } });
    await waitFor(() => expect(within(model).queryByText('The provider does not serve this model.')).toBeNull());
  });

  it('maps a setting-not-writable refusal to its key', async () => {
    const core = tokenModeSettingsRoutes();
    const { user } = renderRoute('/settings', {
      api: { ...core.routes, 'PUT /api/v1/settings': problemWith(400, 'setting-not-writable', 'not writable', { keys: ['incidents.explain'] }) },
    });
    const section = await config();
    await user.selectOptions(await within(section).findByLabelText('Explain with AI'), 'off');
    await user.click(within(section).getByRole('button', { name: 'Review 1 change' }));
    await user.click(within(section).getByRole('button', { name: 'Save 1 change' }));
    const explain = await field('Explain with AI');
    expect(await within(explain).findByText(/Change it in the Helm release/)).toBeInTheDocument();
  });

  it('checks bounds before sending, and blocks the review', async () => {
    const { user } = renderRoute('/settings', { api: tokenModeSettingsRoutes().routes });
    const section = await config();
    fireEvent.change(await within(section).findByLabelText('Temperature'), { target: { value: '5' } });
    const temperature = await field('Temperature');
    expect(await within(temperature).findByText('Must be at most 2.')).toBeInTheDocument();
    expect(within(section).getByRole('button', { name: /Review/ })).toBeDisabled();
    expect(within(section).getByText(/1 value needs fixing first/)).toBeInTheDocument();
    await user.click(within(section).getByRole('button', { name: 'Discard changes' }));
    expect(within(section).queryByText('Must be at most 2.')).toBeNull();
  });

  it('shows the override, its author and a restart-pending badge, and resets to the config value', async () => {
    const core = tokenModeSettingsRoutes({
      overrides: {
        'remediation.provider.model': OVERRIDE,
        'intelligence.runtime.thresholds.pause': { value: 0.9, updated_at: '2026-12-15T12:30:00Z', updated_by: 'alice' },
      },
    });
    const { user } = renderRoute('/settings', { api: core.routes });
    const section = await config();
    const model = await within(section).findByRole('group', { name: 'Model setting' });
    expect(within(model).getByText('Runtime override')).toBeInTheDocument();
    expect(within(model).getByText(/Config value/)).toHaveTextContent('gpt-4o-mini');
    const pause = within(section).getByRole('group', { name: 'Pause threshold setting' });
    expect(within(pause).getByText('Restart pending')).toBeInTheDocument();
    expect(within(section).getByText('1 setting is waiting for a core restart')).toBeInTheDocument();

    await user.click(within(model).getByRole('button', { name: 'Reset Model to its config value' }));
    expect(within(model).getByText(/Will go back to the config value/)).toBeInTheDocument();
    await user.click(within(section).getByRole('button', { name: 'Review 1 change' }));
    expect(within(section).getByText(/Remove the override/)).toBeInTheDocument();
    await user.click(within(section).getByRole('button', { name: 'Save 1 change' }));
    await waitFor(() => expect(core.puts[0]).toEqual({ reset: ['remediation.provider.model'] }));
    await waitFor(() => expect(within(section).queryByText('Runtime override')).toBeInTheDocument());
    await waitFor(() => expect(core.overrides['remediation.provider.model']).toBeUndefined());
  });

  it('keeps the chart masks locked, and lets masks be added', async () => {
    const core = tokenModeSettingsRoutes();
    const { user } = renderRoute('/settings', { api: core.routes });
    const section = await config();
    const masks = await within(section).findByRole('group', { name: 'Redaction masks' });
    for (const locked of ['ips', 'hostnames', 'tokens']) expect(within(masks).getByRole('checkbox', { name: locked })).toBeDisabled();
    expect(within(masks).getAllByText('Set by the chart: locked')).toHaveLength(3);
    expect(within(section).getAllByText(/removing one needs a chart change/).length).toBeGreaterThan(0);
    await user.click(within(masks).getByRole('checkbox', { name: 'emails' }));
    await user.click(within(section).getByRole('button', { name: 'Review 1 change' }));
    await user.click(within(section).getByRole('button', { name: 'Save 1 change' }));
    await waitFor(() => expect(core.puts[0]).toEqual({ set: { 'remediation.redaction.mask': ['ips', 'hostnames', 'emails', 'tokens'] } }));
  });

  it('edits a list of objects as JSON and rejects bad JSON', async () => {
    const { user } = renderRoute('/settings', { api: tokenModeSettingsRoutes().routes });
    const section = await config();
    const detectors = await within(section).findByLabelText('Runtime detectors');
    fireEvent.change(detectors, { target: { value: '[1' } });
    expect(await within(section).findByText('This is not valid JSON.')).toBeInTheDocument();
    fireEvent.change(detectors, { target: { value: '[{"name":"rules"}]' } });
    await user.click(await within(section).findByRole('button', { name: 'Review 1 change' }));
  });

  it('turns every control off after core says writes are disabled (403 on save)', async () => {
    const core = tokenModeSettingsRoutes();
    const { user } = renderRoute('/settings', {
      api: {
        ...core.routes,
        'PUT /api/v1/settings': problem(403, 'writes-disabled', 'writes are disabled', 'Forbidden'),
      },
    });
    const section = await config();
    await user.selectOptions(await within(section).findByLabelText('Explain with AI'), 'off');
    await user.click(within(section).getByRole('button', { name: 'Review 1 change' }));
    await user.click(within(section).getByRole('button', { name: 'Save 1 change' }));
    expect(await within(section).findByText('Settings are read-only here')).toBeInTheDocument();
    expect(within(section).getByLabelText('Temperature')).toBeDisabled();
  });

  it('lists stored overrides core could not apply, with a way to remove them', async () => {
    const core = tokenModeSettingsRoutes({ rejected: [{ key: 'old.setting', reason: 'no longer writable' }] });
    const { user } = renderRoute('/settings', { api: core.routes });
    const section = await config();
    expect(await within(section).findByText('Core could not apply some stored overrides')).toBeInTheDocument();
    await user.click(within(section).getByRole('button', { name: 'Remove the stored override of old.setting' }));
    expect(within(section).getByRole('button', { name: 'Review 1 change' })).toBeEnabled();
  });

  it('refreshes and toasts when someone else changes a setting, but not for its own save', async () => {
    const core = tokenModeSettingsRoutes();
    const { stream, api, notifications, user } = renderRoute('/settings', { api: core.routes });
    const section = await config();
    await within(section).findByLabelText('Temperature');
    const before = api.callsTo('GET', '/api/v1/settings').length;
    core.overrides['remediation.provider.model'] = OVERRIDE;
    stream.emit('settings.changed', { keys: ['remediation.provider.model'], pending_restart: [] });
    await waitFor(() => expect(api.callsTo('GET', '/api/v1/settings').length).toBeGreaterThan(before));
    expect(await within(section).findByText('Runtime override')).toBeInTheDocument();
    const toast = notifications.getState().history.find((n) => n.title === 'Settings changed');
    expect(toast?.body).toMatch(/remediation\.provider\.model was changed by someone else/);
    expect(toast?.quietOn).toBe('/settings');

    // This tab's own PUT raises no "someone else" toast.
    await user.selectOptions(within(section).getByLabelText('Explain with AI'), 'off');
    await user.click(within(section).getByRole('button', { name: 'Review 1 change' }));
    await user.click(within(section).getByRole('button', { name: 'Save 1 change' }));
    await within(section).findByText('Saved 1 change');
    stream.emit('settings.changed', { keys: ['incidents.explain'], pending_restart: [] });
    expect(notifications.getState().history.filter((n) => n.title === 'Settings changed')).toHaveLength(1);
  });

  it('shows a loading and an error state', async () => {
    renderRoute('/settings', { api: { 'GET /api/v1/settings': problem(500, null, 'boom', 'Server Error') } });
    const section = await config();
    expect(await within(section).findByText('Could not load the settings')).toBeInTheDocument();
  });

  it('stacks at 360 px without losing the controls', async () => {
    setViewportWidth(360);
    renderRoute('/settings', { api: tokenModeSettingsRoutes().routes });
    const section = await config();
    expect(await within(section).findByLabelText('Temperature')).toBeInTheDocument();
    expect(within(section).getByRole('group', { name: 'Redaction masks' })).toBeInTheDocument();
  });
});
