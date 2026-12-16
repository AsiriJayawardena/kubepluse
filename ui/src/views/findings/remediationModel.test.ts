import { describe, expect, it } from 'vitest';

import { ApiError } from '../../api/client';
import type { Problem } from '../../api/types';
import { validationFixture } from '../../test/fixtures';
import { describeRefusal } from './remediationErrors';
import { summarizeValidation } from './ValidationReportView';

function refused(status: number, type: string, extensions: Record<string, unknown> = {}, retryAfter: number | null = null): ApiError {
  const problem = { type: `https://kubepulse.example.io/problems/${type}`, title: 't', status, detail: 'd' } as Problem;
  return new ApiError(status, problem, `${status}`, { retryAfterSeconds: retryAfter, extensions: { ...problem, ...extensions } });
}

describe('summarizeValidation', () => {
  it('never reads as a bare "Valid" while checks were skipped', () => {
    expect(summarizeValidation(validationFixture)).toEqual({ state: 'ok', text: 'Schema and Evidence checks passed; 4 checks skipped' });
  });

  it('says so when nothing was skipped, and counts one skipped check', () => {
    const allPass = { ...validationFixture, steps: validationFixture.steps.map((s) => ({ ...s, status: 'pass' as const })) };
    expect(summarizeValidation(allPass).text).toBe('Schema, Evidence, Kubeconform, Server dry run, Policy and Sandbox checks passed');
    const one = { ...allPass, steps: allPass.steps.map((s) => (s.name === 'sandbox' ? { ...s, status: 'skipped' as const } : s)) };
    expect(summarizeValidation(one).text).toMatch(/; 1 check skipped$/);
  });

  it('names the failed step when not valid', () => {
    const failed = {
      ...validationFixture,
      valid: false,
      steps: validationFixture.steps.map((s) => (s.name === 'schema' ? { ...s, status: 'fail' as const } : s)),
    };
    expect(summarizeValidation(failed)).toEqual({ state: 'failed', text: 'Not valid: the schema check failed' });
  });
});

describe('describeRefusal', () => {
  it('maps each refusal', () => {
    expect(describeRefusal(refused(403, 'writes-disabled')).kind).toBe('writes-disabled');
    expect(describeRefusal(refused(403, 'remediation-disabled')).kind).toBe('remediation-disabled');
    expect(describeRefusal(refused(409, 'remediation-in-progress', { remediation_id: 's_1' }))).toMatchObject({
      kind: 'in-progress',
      remediationId: 's_1',
    });
    expect(describeRefusal(refused(429, 'too-many-jobs', {}, 25))).toMatchObject({ kind: 'too-many-jobs', retryAfterSeconds: 25 });
    expect(describeRefusal(refused(503, 'cache-not-synced'))).toMatchObject({ kind: 'cache-not-synced', retryAfterSeconds: 10 });
  });

  it('falls back to a generic error', () => {
    expect(describeRefusal(new Error('boom'))).toMatchObject({ kind: 'other', notice: 'error', body: 'boom' });
    expect(describeRefusal(new ApiError(404, null, 'nope')).kind).toBe('not-found');
  });
});
