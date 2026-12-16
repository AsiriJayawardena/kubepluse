/**
 * Maps a failed series request to a notice (docs/specs/api.md, "Series catalogue"):
 *
 * - 501 `metrics-store-not-configured`: no `collection.prometheusUrl`; informational.
 * - 503 `metrics-store-unavailable`: core couldn't reach the store; a warning, charts keep retrying.
 * - 502 `metrics-store-error`: the store answered with an error; an error.
 * - 400: the request itself was rejected; 404: unknown node.
 *
 * The metrics store never gates readiness, so none of these mean the dashboard is broken: the notice
 * says so.
 */
import { describeError, isApiError } from '../../api/client';
import type { FeedbackKind } from '../feedback';

export type SeriesProblemKind =
  | 'not-configured'
  | 'unavailable'
  | 'store-error'
  | 'bad-request'
  | 'not-found'
  | 'unsupported'
  | 'unreachable'
  | 'other';

export interface SeriesProblem {
  kind: SeriesProblemKind;
  notice: FeedbackKind;
  title: string;
  body: string;
}

const REST_OF_DASHBOARD = 'The rest of the dashboard is unaffected.';

export function describeSeriesError(error: unknown): SeriesProblem {
  if (isApiError(error)) {
    const detail = error.problem?.detail ?? error.problem?.title ?? error.message;
    switch (error.status) {
      case 0:
        return {
          kind: 'unreachable',
          notice: 'error',
          title: 'Could not load chart data',
          body: 'KubePulse core could not be reached. Check that core is running and reachable.',
        };
      case 501:
        return {
          kind: 'not-configured',
          notice: 'info',
          title: 'Metrics store not configured',
          body: `Charts need a metrics store: enable the bundled VictoriaMetrics or set collection.prometheusUrl. ${REST_OF_DASHBOARD}`,
        };
      case 503:
        return {
          kind: 'unavailable',
          notice: 'warning',
          title: 'Metrics store unavailable',
          body: `Core could not reach the metrics store. Charts retry automatically. ${REST_OF_DASHBOARD}`,
        };
      case 502:
        return {
          kind: 'store-error',
          notice: 'error',
          title: 'Metrics store returned an error',
          body: `${detail} ${REST_OF_DASHBOARD}`,
        };
      case 400:
        return { kind: 'bad-request', notice: 'error', title: 'Chart request rejected', body: detail };
      case 404:
        // FastAPI's own 404 for a path it doesn't have: a core older than the series endpoints.
        if (error.problem?.detail === 'no such resource') {
          return {
            kind: 'unsupported',
            notice: 'info',
            title: 'Charts need a newer core',
            body: `This core does not serve metric series yet. Upgrade KubePulse core to see charts. ${REST_OF_DASHBOARD}`,
          };
        }
        return { kind: 'not-found', notice: 'error', title: 'Nothing to chart', body: detail };
      default:
        break;
    }
  }
  return { kind: 'other', notice: 'error', title: 'Could not load chart data', body: describeError(error) };
}
