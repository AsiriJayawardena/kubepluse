import { describe, expect, it } from 'vitest';

import { ApiError } from '../../api/client';
import type { Problem } from '../../api/types';
import { describeSeriesError } from './seriesErrors';

function apiError(status: number, type: string | null, detail: string): ApiError {
  const problem = {
    type: type ? `https://kubepulse.example.io/problems/${type}` : 'about:blank',
    title: `HTTP ${status}`,
    status,
    detail,
  } as Problem;
  return new ApiError(status, problem, `${status}`);
}

describe('describeSeriesError', () => {
  it('maps 501 metrics-store-not-configured to an informational notice', () => {
    const p = describeSeriesError(apiError(501, 'metrics-store-not-configured', 'no prometheusUrl'));
    expect(p).toMatchObject({ kind: 'not-configured', notice: 'info', title: 'Metrics store not configured' });
    expect(p.body).toContain('collection.prometheusUrl');
    expect(p.body).toContain('rest of the dashboard is unaffected');
  });

  it('maps 503 metrics-store-unavailable to a warning', () => {
    expect(describeSeriesError(apiError(503, 'metrics-store-unavailable', 'timeout'))).toMatchObject({
      kind: 'unavailable',
      notice: 'warning',
      title: 'Metrics store unavailable',
    });
  });

  it('maps 502 metrics-store-error to an error that carries the store message', () => {
    const p = describeSeriesError(apiError(502, 'metrics-store-error', 'parse error at char 5'));
    expect(p).toMatchObject({ kind: 'store-error', notice: 'error' });
    expect(p.body).toContain('parse error at char 5');
  });

  it('maps 400, 404 and an unreachable core', () => {
    expect(describeSeriesError(apiError(400, 'invalid-parameter', 'unknown feature x'))).toMatchObject({
      kind: 'bad-request',
      body: 'unknown feature x',
    });
    expect(describeSeriesError(apiError(404, 'not-found', 'node not found')).kind).toBe('not-found');
    // A core without the series endpoints answers FastAPI's generic 404.
    expect(describeSeriesError(apiError(404, null, 'no such resource'))).toMatchObject({
      kind: 'unsupported',
      notice: 'info',
    });
    expect(describeSeriesError(new ApiError(0, null, 'down')).kind).toBe('unreachable');
  });

  it('describes anything else as a generic error', () => {
    expect(describeSeriesError(new Error('boom'))).toMatchObject({ kind: 'other', notice: 'error', body: 'boom' });
  });
});
