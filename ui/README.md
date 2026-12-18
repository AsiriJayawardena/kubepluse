# KubePulse UI

The KubePulse dashboard: React 18, TypeScript (strict), Vite, TanStack Query, React Router and IBM's Carbon Design System. It is dark (`g100`) by default and blue-first, and its notifications have no borders.

- Visual contract: [`docs/specs/ui-design.md`](../docs/specs/ui-design.md). Read it before UI work, and change it first when the design changes.
- API contract: [`docs/specs/api.md`](../docs/specs/api.md).
- Decisions: ADR-0006 (stack) and ADR-0007 (design language).

Built so far: the shell, the theme system, the `Notice` wrapper, status labels, live updates over SSE, metric charts (Carbon Charts, lazy-loaded; a shared time-window picker; Overview and node detail), and the views against core's current API: Cluster overview, Nodes (list and detail), Detections, Timeline, Upgrade readiness, Findings (list and detail, with suggestions), Rollouts (list and monitor), Incidents (list and detail, with rollback proposals) and the Audit log. Workloads and Settings are placeholders until core serves their endpoints (docs/specs/api.md, "Phasing"); Explain with AI on an incident waits for core's incident analyses.

## Commands

Requires Node 22.13 or newer (tested on 24.12) and pnpm 9.10.0 (`corepack enable` picks it up from `packageManager`).

| Task | Command |
|---|---|
| Install | `pnpm install --frozen-lockfile` |
| Dev server on :5173 (proxies `/api/` to `localhost:8080`) | `pnpm dev` |
| Dev server with the demo API, no core or cluster needed (`src/mock/`, dev only, never built) | `pnpm dev:mock` (add `--port 5180` if 5173 is taken) |
| Lint (ESLint) | `pnpm lint` |
| Unit tests (Vitest, React Testing Library) | `pnpm test` |
| Type check, production build, `dist/` checks | `pnpm build` |
| Regenerate API types | `pnpm gen:api` (offline, through `kubepulse openapi`; needs `uv`, see below) |

`make test-ui` runs `pnpm install --frozen-lockfile && pnpm lint && pnpm test && pnpm build`.

**Development against core.** The dev server proxies `/api/` (REST, the SSE stream and `/api/openapi.json`) to `http://localhost:8080`. Run core locally (`kubepulse serve`; see AGENTS.md "Commands") or `kubectl port-forward` core's Service on a kind cluster. When 8080 is taken, forward another port and point the proxy at it with `KUBEPULSE_CORE_URL`:

```bash
kubectl --context kind-kubepulse-default -n kubepulse-system port-forward svc/kubepulse-core 28080:8080
KUBEPULSE_CORE_URL=http://localhost:28080 pnpm dev
```

In production, core serves `dist/` at `/` with a strict Content-Security-Policy (`script-src 'self'`, `font-src 'self'`, `connect-src 'self'`, no other origins). The bundle has no inline scripts and Vite never inlines fonts as data: URLs; `scripts/check-dist.mjs` fails the build otherwise.

## API types

`pnpm gen:api` needs no running core or cluster. It runs `cd ../core && uv run kubepulse openapi --out ../ui/node_modules/.openapi.json` (core's OpenAPI document, built offline with stub dependencies, sorted keys) and then `openapi-typescript` on that file. It writes `src/api/schema.d.ts`. Never hand-write API types: regenerate them whenever the API changes, and commit the generated file so builds don't need a running core. Run it with `VIRTUAL_ENV=` set empty when another virtualenv is active. `src/api/client.ts` is a typed fetch client over the generated `paths` (a request that doesn't match the OpenAPI document fails to compile), `src/api/types.ts` only aliases generated types, and `src/api/hooks/` holds the TanStack Query hooks. SSE payloads and the free-form fields (`Node.facts`, `Node.report`, `Assessment.coverage`, `Finding.evidence`) aren't typed in OpenAPI, so the UI narrows them at runtime and treats anything missing as unknown.

## Layout

```
src/
  main.tsx, App.tsx, AppProviders.tsx, routes.ts    entry, providers, route table
  main.scss                                         the one Sass entry (Carbon config, Carbon, fonts, themes, overrides)
  theme/        ThemeProvider, theme.ts, tokens.ts (--kp-*), palette.ts, contrast.ts,
                themes.scss, fonts.scss, overrides.scss, favicon.svg
  components/
    feedback/   Notice (Toast, Banner, NotificationPanel and notify() later)
    status/     SeverityLabel, StateLabel (icon shape + text + colour), status.scss
    data/       KpTable, KeyValueList, Section, Timestamp, DataNotices (error, stale, offline), skeletons, empty states
    shell/      AppShell, AppHeader, AppSideNav, ThemeMenu, LiveIndicator, PageHeader, PlaceholderPage
  views/        one folder per route (views.scss); design/ is the dev-only /__design page
  api/          schema.d.ts (generated), types.ts, client.ts, queryClient.ts, queryKeys.ts, access.ts, hooks/
  sse/          parser.ts, stream.ts (fetch-based, reconnect, Last-Event-ID), invalidation.ts, LiveStreamProvider
  lib/          format.ts, objects.ts, links.ts, useNow.ts, breakpoints.ts (Carbon breakpoints), blank.ts
  mock/         dev-only demo data and mock API for `pnpm dev:mock`
  test/         Vitest setup, fetch mock (api.ts, routes.ts), typed fixtures, fake stream, renderRoute(), matchMedia stub, the ESLint rule test
scripts/check-dist.mjs     post-build checks on dist/ (also: no mock API or fixtures shipped)
scripts/mockApiPlugin.ts   the Vite plugin behind `pnpm dev:mock`
```

Routes: `/`, `/readiness`, `/nodes`, `/nodes/:name`, `/detections`, `/timeline`, `/findings`, `/findings/:id`, `/rollouts`, `/rollouts/:id`, `/incidents`, `/incidents/:id` and `/audit` are built. `/workloads`, `/workloads/:ns/:kind/:name` and `/settings` are placeholders. `/__design` exists in dev builds only.

**Live updates.** One stream connection per app reads `/api/v1/stream` with `fetch` (so it can send `Last-Event-ID` after any reconnect, and `Authorization` in auth mode `token`), reconnects with exponential backoff and jitter, and invalidates the matching queries per event (`src/sse/invalidation.ts`). The header's live indicator shows Live, Connecting, Reconnecting or Offline (down for over 10 s); views then show a "Live updates paused" notice.

**Auth.** Core doesn't report its auth mode yet, so the UI learns it from the first refused write: a 403 `writes-disabled` (auth mode `none`, the kind default) disables write controls for the session, and Upgrade readiness shows the `kubectl apply` alternative. A bearer token (auth mode `token`) is kept in memory and, unless "Keep me signed in on this browser" is unticked in the sign-in dialog, in `localStorage`; it is cleared on sign-out and on any 401.

**Tests.** View and hook tests render the whole app with `renderRoute()` against a fetch mock (`src/test/api.ts`) answering from fixtures typed with the generated API types (`src/test/fixtures.ts`), and a fake live stream (`src/test/stream.ts`).

## Rules this scaffold enforces

- **Themes.** `themes.scss` compiles Carbon `g100` on `:root` and `g10` under `[data-kp-theme='light']`. `ThemeProvider` resolves Dark, Light or System, sets `data-kp-theme` on `<html>` and writes the `--kp-*` tokens. The choice lives in `localStorage` (try/catch), never on the server.
- **Colours.** Only `src/theme/` chooses colours, from named `@carbon/colors` values. There is no hex anywhere else. `contrast.test.ts` checks the tokens and palette against WCAG AA in both themes.
- **Notifications.** Views use the wrappers in `src/components/feedback/`. ESLint blocks Carbon's notification components (`InlineNotification`, `ToastNotification`, `ActionableNotification`, `Callout`, `StaticNotification` and the notification buttons) everywhere else, plus deep `@carbon/react/*` imports. `src/test/lint-rules.test.ts` proves the rule fires. `overrides.scss` removes Carbon's stripe and outline, and each of its selectors names the Carbon class it targets.
- **Branding.** `HeaderName prefix=""`. A test asserts that the header text is exactly "KubePulse".
- **No external requests.** IBM Plex comes from `@ibm/plex-sans` and `@ibm/plex-mono`, bundled by Vite through Carbon's per-family font mixins. Carbon's own `@font-face` output and its CDN option are off. `scripts/check-dist.mjs` fails the build on any off-origin URL in CSS or HTML, on missing Plex `@font-face` rules, on known CDN hosts in JS, or if `/__design` leaks into the production bundle. It also prints bundle sizes.

## Dependencies

- Every version is pinned exactly (`.npmrc` sets `save-exact`).
- `pnpm.onlyBuiltDependencies` is an empty list, so no dependency runs install scripts. That blocks the `ibmtelemetry` postinstall that Carbon and Plex packages ship. If a future dependency really needs a build step, add it to the list by name.
- `sass-embedded` compiles Carbon about 4x faster than `sass` (CSS transform: 9 s instead of 36 s). `sass` stays because it satisfies `@carbon/react`'s peer dependency.
- `@carbon/themes` is a dev dependency, used only by the contrast test.

## Not yet (later phases)

Stylelint (no hex or `!important` outside `src/theme/`, no coloured start or top borders), Playwright (route smoke tests, the computed-style test for every notification surface × kind × theme, screenshots in both themes, a network check), MSW mocks from the OpenAPI examples (a small fetch mock stands in for now), Carbon Charts, toasts, banners, the notification panel and the SSE event-to-notification rules, the token prompt and OIDC, a rail SideNav below `lg`, and a trimmed Carbon CSS import list. All of these are Phase 4, except where Phase 2 needs them earlier.
