# KubePulse UI

The KubePulse dashboard: React 18, TypeScript (strict), Vite, TanStack Query, React Router and IBM's Carbon Design System. It is dark (`g100`) by default and blue-first, and its notifications have no borders.

- Visual contract: [`docs/specs/ui-design.md`](../docs/specs/ui-design.md). Read it before UI work, and change it first when the design changes.
- API contract: [`docs/specs/api.md`](../docs/specs/api.md).
- Decisions: ADR-0006 (stack) and ADR-0007 (design language).

Phase 0 is the scaffold: the shell, the theme system, placeholder routes and the `Notice` wrapper. The seven views are built in Phase 4.

## Commands

Requires Node 22.13 or newer (tested on 24.12) and pnpm 9.10.0 (`corepack enable` picks it up from `packageManager`).

| Task | Command |
|---|---|
| Install | `pnpm install --frozen-lockfile` |
| Dev server on :5173 (proxies `/api/` to `localhost:8080`) | `pnpm dev` |
| Lint (ESLint) | `pnpm lint` |
| Unit tests (Vitest, React Testing Library) | `pnpm test` |
| Type check, production build, `dist/` checks | `pnpm build` |
| Regenerate API types | `pnpm gen:api` (offline, through `kubepulse openapi`; needs `uv`, see below) |

`make test-ui` runs `pnpm install --frozen-lockfile && pnpm lint && pnpm test && pnpm build`.

**Development against core.** The dev server proxies `/api/` (REST, the SSE stream and `/api/openapi.json`) to `http://localhost:8080`. Run core locally (`kubepulse serve`; see AGENTS.md "Commands") or `kubectl port-forward` core's Service on a kind cluster. In production, core serves `dist/` at `/`.

## API types

`pnpm gen:api` needs no running core or cluster. It runs `cd ../core && uv run kubepulse openapi --out ../ui/node_modules/.openapi.json` (core's OpenAPI document, built offline with stub dependencies, sorted keys) and then `openapi-typescript` on that file. It writes `src/api/schema.d.ts`. Never hand-write API types: regenerate them whenever the API changes, and commit the generated file so builds don't need a running core. Phase 0 has no API yet, so the file does not exist. The typed fetch client and the TanStack Query hooks land with it (Phases 2 and 4).

## Layout

```
src/
  main.tsx, App.tsx, AppProviders.tsx, routes.ts    entry, providers, route table
  main.scss                                         the one Sass entry (Carbon config, Carbon, fonts, themes, overrides)
  theme/        ThemeProvider, theme.ts, tokens.ts (--kp-*), palette.ts, contrast.ts,
                themes.scss, fonts.scss, overrides.scss, favicon.svg
  components/
    feedback/   Notice (Toast, Banner, NotificationPanel and notify() in Phase 4)
    shell/      AppShell, AppHeader, AppSideNav, ThemeMenu, PageHeader, PlaceholderPage
  views/        one folder per route; design/ is the dev-only /__design page
  api/          queryClient.ts; schema.d.ts (generated)
  test/         Vitest setup, matchMedia stub, renderRoute(), the ESLint rule test
scripts/check-dist.mjs   post-build checks on dist/
```

Routes: `/`, `/readiness`, `/rollouts/:id`, `/nodes`, `/nodes/:name`, `/workloads/:ns/:kind/:name`, `/timeline`, `/findings/:id` and `/settings`, plus `/__design` in dev builds only. `/rollouts`, `/workloads` and `/findings` are provisional list routes that give the side-nav entries in the spec a target.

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

Stylelint (no hex or `!important` outside `src/theme/`, no coloured start or top borders), Playwright (route smoke tests, the computed-style test for every notification surface × kind × theme, screenshots in both themes, a network check), MSW mocks from the OpenAPI examples, Carbon Charts, SSE live updates, auth modes, a rail SideNav below `lg`, and a trimmed Carbon CSS import list. All of these are Phase 4, except where Phase 2 needs them earlier.
