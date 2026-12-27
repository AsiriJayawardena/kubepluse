import { describe, expect, it } from 'vitest';

import { ApiError } from '../../api/client';
import type { Problem } from '../../api/types';
import { describeRefusal } from './remediationErrors';

function refused(status: number, type: string, extensions: Record<string, unknown> = {}, retryAfter: number | null = null): ApiError {
  const problem = { type: `https://kubepulse.example.io/problems/${type}`, title: 't', status, detail: 'd' } as Problem;
  return new ApiError(status, problem, `${status}`, { retryAfterSeconds: retryAfter, extensions: { ...problem, ...extensions } });
}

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
