/**
 * The dev-only mock API behind `pnpm dev:mock`. scripts/mockApiPlugin.ts loads this module through
 * the Vite dev server (ssrLoadModule) and hands it every `/api/` request except the SSE stream.
 * Nothing in the app imports it, so it never reaches the production bundle (ESLint blocks imports
 * of src/mock/ from app code, and scripts/check-dist.mjs checks dist/ for MOCK_SENTINEL).
 *
 * It behaves like core in auth mode `none`: reads answer from the demo data, writes answer 403
 * `writes-disabled`.
 */
import { answer, compileRoutes } from '../test/routes';
import { demoRoutes, MOCK_SENTINEL } from './demoData';

export interface MockResponse {
  status: number;
  headers: Record<string, string>;
  body: string | null;
}

const compiled = compileRoutes(demoRoutes());

export async function handle(method: string, href: string, bodyText: string, headers: Record<string, string>): Promise<MockResponse> {
  const url = new URL(href, 'http://localhost');
  let body: unknown;
  try {
    body = bodyText ? (JSON.parse(bodyText) as unknown) : undefined;
  } catch {
    body = undefined;
  }
  const reply = await answer(compiled, method.toUpperCase(), url, body, new Headers(headers));
  const status = reply.status ?? 200;
  return {
    status,
    headers: {
      'Content-Type': status >= 400 ? 'application/problem+json' : 'application/json',
      'X-KubePulse-Mock': MOCK_SENTINEL,
      ...reply.headers,
    },
    body: reply.body === undefined ? null : JSON.stringify(reply.body),
  };
}
