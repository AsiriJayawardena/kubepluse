import { screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { AuditList } from '../../api/types';
import { problem } from '../../test/api';
import { renderRoute } from '../../test/render';

vi.setConfig({ testTimeout: 15_000 });

const AUDIT: AuditList = {
  next_cursor: null,
  items: [
    {
      type: 'provider_call',
      ref: 'c_1',
      ts: '2026-12-15T11:00:10Z',
      provider_call: {
        id: 'c_1',
        ts: '2026-12-15T11:00:10Z',
        kind: 'remediation',
        provider: 'openai-compatible',
        model: 'qwen2.5-coder',
        params: { attempt: 1 },
        prompt_sha256: 'abc123',
        prompt_redacted: 'Fix HOST_1 please',
        response: '{"status":"ok"}',
        outcome: 'ok',
        error: null,
        latency_ms: 2400,
        tokens_in: 3100,
        tokens_out: 420,
        cost_usd: null,
        suggestion_id: 's_done',
      },
    },
    {
      type: 'provider_call',
      ref: 'c_2',
      ts: '2026-12-15T10:00:10Z',
      provider_call: {
        id: 'c_2',
        ts: '2026-12-15T10:00:10Z',
        kind: 'remediation',
        provider: 'openai-compatible',
        model: 'qwen2.5-coder',
        params: {},
        prompt_sha256: 'def456',
        prompt_redacted: 'other prompt',
        response: null,
        outcome: 'timeout',
        error: 'timed out',
        latency_ms: 60000,
        suggestion_id: 's_other',
      },
    },
    {
      type: 'action',
      ref: '7',
      ts: '2026-12-15T09:00:00Z',
      action: { id: 7, ts: '2026-12-15T09:00:00Z', action: 'remediation.request', actor: 'token', target: 's_done', detail: { grounded: true } },
    },
  ],
};

describe('AuditView', () => {
  it('lists provider calls and actions, with the prompt and response collapsed', async () => {
    const { user } = renderRoute('/audit', { api: { 'GET /api/v1/audit': { body: AUDIT } } });
    const list = await screen.findByRole('list', { name: 'Audit entries' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(3);
    expect(within(list).getAllByText(/qwen2.5-coder/)).toHaveLength(2);
    expect(within(list).getByText('2.4 s')).toBeInTheDocument();
    expect(within(list).getByText('timeout')).toBeInTheDocument();
    expect(within(list).getByText('remediation.request')).toBeInTheDocument();
    expect(screen.queryByText('Fix HOST_1 please')).not.toBeInTheDocument();

    await user.click(within(list).getAllByRole('button', { name: 'Show redacted prompt and response' })[0]!);
    expect(await screen.findByText('Fix HOST_1 please')).toBeInTheDocument();
    expect(screen.getByText('{"status":"ok"}')).toBeInTheDocument();
  });

  it('narrows to one suggestion with ?suggestion=', async () => {
    renderRoute('/audit?suggestion=s_done', { api: { 'GET /api/v1/audit': { body: AUDIT } } });
    const list = await screen.findByRole('list', { name: 'Audit entries' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    expect(within(list).queryByText('timeout')).not.toBeInTheDocument();
  });

  it('narrows to one incident analysis with ?analysis=: its provider calls and the requests answered with it', async () => {
    const analysis = 'a_51400a1b2c3d4e5f';
    const withAnalysis: AuditList = {
      next_cursor: null,
      items: [
        {
          type: 'provider_call',
          ref: 'c_9',
          ts: '2026-12-15T12:42:03Z',
          provider_call: {
            ...AUDIT.items[0]!.provider_call!,
            id: 'c_9',
            kind: 'incident_analysis',
            model: 'kubepulse-llm-stub-not-a-model',
            suggestion_id: null,
            analysis_id: analysis,
          },
        },
        {
          type: 'action',
          ref: '9',
          ts: '2026-12-15T12:42:00Z',
          action: {
            id: 9,
            ts: '2026-12-15T12:42:00Z',
            action: 'incident.analysis.request',
            actor: 'token',
            target: 'Incident/i_a14e1d2c3b4f5061',
            detail: { analysis_id: analysis, reused: false, provider: 'openai-compatible' },
          },
        },
        ...AUDIT.items,
      ],
    };
    renderRoute(`/audit?analysis=${analysis}`, { api: { 'GET /api/v1/audit': { body: withAnalysis } } });
    const list = await screen.findByRole('list', { name: 'Audit entries' });
    expect(within(list).getAllByRole('listitem')).toHaveLength(2);
    expect(within(list).getByText('incident.analysis.request')).toBeInTheDocument();
    expect(within(list).getAllByText(analysis).length).toBeGreaterThan(0);
    expect(within(list).queryByText(/qwen2.5-coder/)).not.toBeInTheDocument();
    expect(screen.getByText(/requests for incident analysis/)).toBeInTheDocument();
  });

  it('sends the type and time window and pages with the cursor', async () => {
    const { api, user } = renderRoute('/audit', {
      api: {
        'GET /api/v1/audit': ({ query }) =>
          query.get('cursor') ? { body: { items: [], next_cursor: null } } : { body: { ...AUDIT, next_cursor: 'next-1' } },
      },
    });
    await screen.findByRole('list', { name: 'Audit entries' });
    const first = api.callsTo('GET', '/api/v1/audit')[0]!;
    expect(first.searchParams.get('type')).toBe('provider_call,action');
    expect(first.searchParams.get('from')).not.toBeNull();
    await user.click(screen.getByRole('button', { name: 'Load older entries' }));
    // The page heading (the side nav has an "Audit log" entry too).
    await screen.findByRole('heading', { level: 1, name: 'Audit log' });
    expect(api.callsTo('GET', '/api/v1/audit').some((u) => u.searchParams.get('cursor') === 'next-1')).toBe(true);
  });

  it('shows an empty state and an error', async () => {
    renderRoute('/audit', { api: { 'GET /api/v1/audit': { body: { items: [], next_cursor: null } } } });
    expect(await screen.findByText('Nothing in the audit log')).toBeInTheDocument();
  });

  it('shows an error notice when the audit log cannot load', async () => {
    renderRoute('/audit', { api: { 'GET /api/v1/audit': problem(500, null, 'boom', 'Internal Server Error') } });
    expect(await screen.findByText('Could not load the audit log')).toBeInTheDocument();
  });
});
