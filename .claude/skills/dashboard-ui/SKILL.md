---
name: dashboard-ui
description: How to build KubePulse's dashboard - React + TypeScript + Vite on IBM Carbon with the g100 dark theme by default, a light theme and a system option, the blue-first palette and KubePulse tokens, borderless notification wrappers (notice, toast, banner, notification panel), severity and state labels, Carbon Charts settings, the ten views and their routes (including the cluster map, incidents and change history), motion, the generated OpenAPI client with TanStack Query, SSE live updates, auth modes, accessibility, and the lint, contrast, computed-style and screenshot tests. Use when working in ui/.
---

# Dashboard

- Visual contract: `docs/specs/ui-design.md`. Read it before any UI work.
- API contract: `docs/specs/api.md`.
- Decisions: ADR-0006 (stack) and ADR-0007 (name and design language).

## Setup

- Vite, React 18 and TypeScript in strict mode, managed with pnpm.
- `@carbon/react`, `@carbon/styles`, `@carbon/icons-react`, `@carbon/colors` and `@carbon/charts-react`.
- IBM Plex fonts from npm (`@ibm/plex`, or the split `@ibm/plex-sans` and `@ibm/plex-mono` packages, depending on version), bundled by Vite.
- TanStack Query for data, React Router for routes.
- **API types:** `pnpm gen:api` runs `openapi-typescript` on `/api/openapi.json` and writes `src/api/schema.d.ts`, with a thin fetch client around it. Never hand-write API types.
- **Development:** `pnpm dev` proxies `/api` to `localhost:8080`, which is core port-forwarded from kind. **Production:** core serves `dist/` at `/`.
- **Mock mode:** `pnpm dev:mock` (Vite mode `mock`) answers `/api/` from `src/mock/demoData.ts` (a three-node kind cluster assessed for 1.34, over the test fixtures' routes) instead of a core, behaving like auth mode `none`; the SSE stream sends keep-alives only. `pnpm preview:mock` answers the same for a finished build; measure layout shift and speed there. The cluster map has seven demo clusters, chosen by opening `/api/mock/map?show=upgrade|s1|quiet|lost|full|nodes|groups` (`lost`: the API server does not answer) (`src/mock/mapDemo.ts`), and approved fixes have five scenes, `/api/mock/fixes?show=read-only|approve|all|paused|off` (`all`: one fix in every state, with a failed undo; `approve`: writes are possible) (`src/mock/fixDemo.ts`). Use it for layout work and screenshots without a cluster or token. `scripts/mockApiPlugin.ts` loads the data through the dev and preview servers only (`apply: 'serve'`); ESLint blocks imports of `src/mock/` and `src/test/` from app code, and `check-dist.mjs` fails the build if the mock's sentinel or fixture data reaches `dist/`.

## Source layout

```
ui/src/
  theme/            ThemeProvider, themes.scss, tokens.ts (--kp-* from @carbon/colors), palette.ts, overrides.scss, reduced-motion.scss, carbon.scss (the styles of the Carbon components we use; a new component needs its line there, carbon.test.ts says which and where)
  motion/           the only place besides theme/ that writes a transition or an animation (a test scans the sources): play.ts (DURATION, CURVE, play, whenStill, tint), usePresence, useLeaving, useGlide, LiveValue, mixins in _motion.scss
  components/
    feedback/       Notice (`action` for a button such as "Try again"), Toast, ToastRegion (in AppShell), Banner, notify() store (NotificationProvider), NotificationPanel (loaded when first opened)
    status/         SeverityLabel, StateLabel (icon shape + text + colour)
    data/           KpTable (sortable Carbon table; cards below md, expandable rows), KeyValueList, Section, Timestamp, DataNotices (error, stale, offline), skeletons and empty states, text.tsx (EmptyValue "—", Mono and Breakable for ids that wrap at separators, ClampedText, Disclosure), ResponsiveFilters, StatList, AdviceNote ("KubePulse changes nothing", one wording everywhere), ShowOnMap (link from a detail page to its part of the map), states.tsx `Loads` (the skeleton while pending, then the content, faded in once; wrap every query's result in it), LiveList (rows that come and go: KpTable's `live={{noun, view}}`; new rows wait behind a button while the reader is busy in the list), viewOf (the `view` of a list with filters or pages, so a filter change does not count as news), `Num` (a number that shows when it changes)
    charts/         SeriesPanel (one card: states, table toggle, step and threshold lines, area option), SeriesCharts, ChartCanvas (lazy Carbon Charts chunk); the rollout views build the cohort and risk charts on SeriesPanel
    shell/          AppShell (nav modes, focus trap), AppHeader (HeaderName prefix=""), AppSideNav, nav.ts (groups, NavMode), ThemeMenu, LiveIndicator, BehindBanner (core has lost the API server; every page but the map, which says it itself), FixBanner (a failed undo that nobody has confirmed), FixingIndicator (header: on, paused, how many wait; one click to pause), ResumeFixing (the dialog that asks first), PageHeader, Dialog (every confirm dialog), usePageArrival (scroll position and focus after a link)
  views/            one folder per route (`events/` holds the shared Recent events list and `eventModel.ts`, used by the node and workload pages); untyped API fields (node facts and report, coverage) are read by small narrowing readers next to the view
  api/              schema.d.ts (generated), types.ts (aliases only), client.ts (apiGet, apiPost, apiPut), queryKeys.ts, access.ts, hooks/ (settings.ts, workloads.ts, fixes.ts, ...; known.ts reads an item's title from the lists that are loaded already, so its page opens with the real title)
  sse/              stream client and parser, event → query invalidation, LiveStreamProvider, event → notification rules (rules.ts), fixNews.ts (`fix.updated` also comes without a new state; only a new state is news)
  lib/              formatting, object keys, links, useNow, breakpoints.ts (Carbon breakpoints from @carbon/layout, useBreakpoint), blank.ts, behind.ts (the words for core's `behind`: what core cannot follow, and since when)
  mock/             dev-only demo data and mock API for `pnpm dev:mock` (never imported by app code)
  test/             fetch mock with typed fixtures (settingsFixtures.ts: `/about`, `/settings` and a stateful `tokenModeSettingsRoutes`; workloadFixtures.ts: the six workload kinds incl. S14's shop/web; fixFixtures.ts: `buildFix(state)` for every state and a stateful `fixRoutes(() => world)`) (routes.ts holds the Vitest-free route matching the mock shares), fake live stream, renderRoute(), matchMedia stub with setViewportWidth() and setReducedMotion(), renderWritable() (a core that allows writes), stubAnimations(), stubMapLayout() (gives jsdom a layout for the map)
```

## Shell and responsive rules

Follow `docs/specs/ui-design.md` ("UI shell", "Responsive layout", "Presenting data"). In short:

- The side nav is expanded at `lg` (collapsible to a rail, remembered in `localStorage`), a rail with tooltips at `md` (opens over the content), and a hamburger drawer below `md`. Overlay modes are a modal dialog (page behind `inert`), trap focus, close on Escape (both stand down while another modal is open), scrim click or navigation, and return focus. Entries are grouped (Monitor, Upgrade, Investigate, System); unbuilt pages are muted with a "Soon" tag; counts are badges described to screen readers.
- Read the breakpoint with `useBreakpoint()` (never hard-code pixel widths); in Sass use Carbon's `breakpoint()` mixin.
- Tables that matter on a phone pass `cardsBelowMd` to `KpTable`; toolbars collapse into a Filters disclosure below `md` on their own. Page-level filter rows use `ResponsiveFilters`.
- Empty values use `EmptyValue` ("—"); unknown values stay "Not reported yet". Ids and paths use `Mono`. Raw data (conditions, notes) goes behind a `Disclosure`, after human text.
- No Carbon `Toggle` for options: its on state is green. Use a `Checkbox`.
- Views are files of their own, listed once in `VIEWS` (`src/routes.ts`) and fetched in the background after the first page. While one loads, the shell stays.
- Tests: `setViewportWidth(360)` (from `src/test/matchMedia.ts`) before `renderRoute()` to test small-screen layouts; the default width is 1280 (`lg`).

## Theme implementation

- **Themes in SCSS.** Compile Carbon's `g100` as the default and `g10` behind a selector, then switch with an attribute on `<html>`:

  ```scss
  // themes.scss: check module paths and mixin names against the pinned @carbon/styles version
  @use '@carbon/styles/scss/themes';
  @use '@carbon/styles/scss/theme';
  :root { @include theme.theme(themes.$g100); }
  :root[data-kp-theme='light'] { @include theme.theme(themes.$g10); }
  ```

  Carbon's `Theme` and `GlobalTheme` React components are an alternative. Pick one approach and use only that.
- **`ThemeProvider`:**
  - Resolves Dark, Light or System (through `matchMedia('(prefers-color-scheme: dark)')`).
  - Sets `data-kp-theme` and the matching `--kp-*` custom properties.
  - Gives charts the Carbon theme name (`g100` or `g10`).
  - Stores the choice in `localStorage` inside try/catch.
- **Fonts.** Turn off Carbon's CDN font loading (find the `@carbon/styles` option for the pinned version) and declare the Plex `@font-face` rules from the bundled files. Verify in the network tab that the dashboard makes no external requests.
- **Header.** `<HeaderName prefix="">KubePulse</HeaderName>`. Global actions: `LiveIndicator`, notifications (bell with the unread dot), `ThemeMenu`, token or user.

## Notification wrappers (no borders)

- **Wrap, don't restyle.** Views never import Carbon notifications directly (an ESLint rule enforces this). Each wrapper renders Carbon's component with `lowContrast` and adds the class `kp-notice kp-notice--<kind>`. Carbon's toast and inline notifications throw on interactive children, so `Toast` and `Banner` take an `action` prop and render `ActionableNotification` for it (role of the kind, `hasFocus={false}`, no close on Escape); never pass links or buttons as children.
- **`overrides.scss`:**
  - Removes the start-side stripe and the outline on the element and on its `::before` and `::after`.
  - Sets the background: `--kp-accent-subtle` for info and success; `$layer-01` or `$layer-02` for the rest.
  - Keeps square corners. Spacing follows `docs/specs/ui-design.md`: padding `spacing-05`, a `spacing-04` gap between icon and text, and a 20 px icon (not yet implemented; Phase 4, checked by the computed-style test).
  - Under `forced-colors: active` only, keeps Carbon's transparent outline (the spec's single exception).
  - Every selector there carries a comment naming the Carbon class it targets. If Carbon renames classes, the computed-style test fails.
- **`notify({kind, title, body, actions, surface})`.** One store feeds the toast region, banners and the panel. It applies the timing rules (6 s for info and success, with pause on hover and focus; persistent for warning and error) and caps visible toasts at 3.
- **`sse/rules.ts`.** Encodes the "What raises what" table from the spec. Unit-test each row. The `recommendation.changed`, `incident.*` and `analysis.updated` rows are in (a finished analysis: info toast for `ok` and `insufficient_context`, warning for `rejected` and `failed`, each with "View analysis" to `/incidents/:id#explain`); the rest arrive with the notification panel. A notification with `quietOn` raises no toast on that path (the rollout page shows a banner instead; an incident's own page updates in place). Late detections (`detection.created` with `late: true`) are grouped in `sse/lateDetections.ts`, not `rules.ts`: a burst raises one info toast. In tables a late detection keeps its `ts` and carries a "Late" tag with the scoring delay (`views/detections/lateModel.ts`); a signal with `source: "nodereport"` gets a short note.

## Charts

- Set `options.theme` from `ThemeProvider` and `options.color.scale` from `palette.ts` (slots by series name).
- Cohort chart: upgraded in slot 1, pending in the context colour. Step markers come from the rollout's steps, with the active step in `--kp-accent`.
- Risk chart: an area in slot 1. Thresholds are labelled context lines.
- Every chart has a title, a legend or direct labels, and a "View as table" toggle.
- Use at most 4 series; split larger sets into small multiples.

## Motion

- Follow `docs/specs/ui-design.md` ("Motion"). Only `transform` and `opacity` move, and nothing under the pointer or with focus. Data never waits for an animation.
- Styles use the mixins of `motion/_motion.scss`; script uses `play()`, which does nothing when the reader asked for less motion. No animation library.
- A place that script writes (`style.transform`) must be right in the same frame as the layout it belongs to. Read all sizes first, then write.

## Views and routes

| Route | View | Content |
|---|---|---|
| `/` | Cluster overview | Tiles: version, node readiness, open incidents, findings by severity, active rollouts with their recommendation, silent agents, last assessment. Primary action: Run assessment |
| `/map` | Cluster map | `views/map/`, from `GET /map` every 5 s while visible (`useClusterMap`; an unchanged `revision` is the same answer, so nothing is worked out or drawn again). `mapModel.ts` arranges the answer into boxes, blocks and the left lane, `mapWords.ts` gives each state a word and a shape, `mapRelations.ts` says what is connected and which lines to draw, `MapCanvas` places it (CSS layout; lines measured from it; `mapMotion.ts` glides), `useZoomPan` writes the transform, `MapDetails` is the panel, `MapList` the page below `md`. Core's `attention` alone decides what counts as a problem. A state core has not read is never drawn as healthy or as empty (`podsRead`, `nodesRead`, way and guard state `unknown`: "not read", "Not known"). `mapHref`/`mapPartOf` (`lib/links.ts`) make links to a part. The sizes in `map.scss` and `SIZES` must be equal (tested) |
| `/readiness` | Upgrade readiness | Pick the target version, then run or show the assessment. Findings table (severity, KB id, object, field, message) with filters (severity, category, namespace, kind). Coverage note: applicable KB entries and how many are `manual` |
| `/incidents`, `/incidents/:id` | Incidents | List (`views/incidents/`): open first, then resolved, as two cursor-paged tables (one for an explicit State filter); severity, type and entity, likely cause, rule-based confidence, opened and last-signal times, affected, a During rollout tag; filters (state, type, severity, namespace, entity kind) applied by core and kept in the URL. Detail: summary (state and times, entity and rollout links), the likely-cause panel (rule, confidence "rule-based, not calibrated", trigger change), **Last words before the restart** (`LastLogs.tsx`, `last_logs`: masked log patterns as plain text, only when there are any), the incident's own timeline (triggers in words), linked changes with their diffs and **rollback proposals** (JSON Patch in a copyable code block, or core's refusal reason; never an apply control), the missing-changes notice (an `event` trigger is resolved through `GET /events/{ref}` in the timeline, read as "reason (n times), note" with type, object and first and last seen; a 404 reads "no longer stored (removed by retention)", never an error notice), affected pods, nodes and workloads, linked findings. **Explain with AI** (`ExplainWithAI.tsx`, `AnalysisCard.tsx`; spec "Explain with AI"): a primary "Explain with AI" / "Explain again" button under the same auth model as Suggest a fix (off once writes are known disabled, after a 403 `analysis-disabled` or `remediation-disabled`, while the shown job runs, during a `Retry-After` wait); POST `{}`, then follow the job (202 new, 200 `reused: true` with a "same evidence" notice, 409 follows `analysis_id`) through SSE `analysis.updated` and polling (3 s while the stream is not Live, 15 s while it is); every problem type in words (`analysisErrors.ts`). The latest analysis shows advise-only first, the state and outcome, a gray "Stand-in provider, not an AI model" tag for `kubepulse-llm-stub-not-a-model`, the probable cause, the confidence as "model's estimate, not calibrated", citation chips (a change item links to its Linked changes entry), flags, each action (risk, undo, notes, unsafe flags, a copyable patch block that scrolls inside itself, seven validation steps with the sandbox note; "Computed from change record ‹id›" for computed rollbacks, "Patch written by the model" otherwise, "Text only: not validated" for manual), dropped actions, the answer checks, provider and models, the evidence items and `/audit?analysis=<id>`; earlier analyses behind "Show earlier analysis". No apply control anywhere. Side-nav entry with an open-incidents badge. **Planned maintenance:** a gray "Planned maintenance" tag (wrench icon) in the list and the detail header, a line on the detail page (node, who cordoned it, when, until, rollout, "Cordon change record" link), and a Maintenance filter (`maintenance=true|false` in the URL, all/only/exclude); fixtures: `buildIncidents(..., {maintenance: true})` adds a node-down incident during the cordon of worker-1 (`INCIDENTS_WITH_MAINTENANCE`; the default set stays four). Fixtures: `src/test/incidentFixtures.ts` (S14, S15, a refused env rollback, a resolved incident, and one analysis each: the S14 stand-in answer, an `insufficient_context`, a running one for the 409 case, a rejected one; `tokenModeAnalysisRoutes` answers the POST as token-mode core; `src/test/eventFixtures.ts` holds the Kubernetes Events (S14 `Failed`, `BackOff` and `Pulling`, an `Unhealthy` probe, a `FailedScheduling`, `NodeNotReady`) and `eventRoutes`, answering `/events` and `/events/{id}` as core does; the S14 incident's two `event` triggers name Events from it), shared with mock mode, where the POST answers 403 `writes-disabled` like every write |
| `/fixes`, `/fixes/:id` | Fixes | `views/fixes/` (ADR-0011; spec "Fixes"). List: waiting for a person (a failed undo first), in progress, history. Detail: the five stages, one panel per state (`FixPanels.tsx`), what else was considered, evidence, patches, history; `fixModel.ts` holds every word and state as pure functions. **`ApprovalPanel.tsx` is the only place that approves:** the computed change first, the model's words second; a name and a tick that belong to the plan and the choice on the screen; off for a second after either changes; never focused by the page; one request per decision; the hash sent is the hash shown. When fixing is off, paused, blocked by a failed undo or read-only, the reason replaces only the controls. `FindAFix.tsx` is the section on incident and finding pages (latest fix, "Find a fix"); it shows nothing while the feature is off. `fixErrors.ts` puts every refusal in words |
| `/rollouts` | Rollouts | The watched rollout first (versions, recommendation, cohort progress, current step), then a rollout table with a phase filter (default: ended) and cursor paging; links to each monitor. Empty state explains auto-detection and the RolloutMonitor resource. Side-nav entry |
| `/rollouts/:id` | Rollout monitor | Banner while pause is recommended. Summary. Recommendation (action, risk, since, clearing or rising, reason detections; "Not evaluated" before the first scored window). Step timeline (per node, to scale, current step highlighted). Cohort chart (feature from the top reason, step markers, at most 240 points; the metrics store failing shows a notice). Risk over time (area, threshold lines). Detections with mode and step filters |
| `/detections` | Detections | What the detectors flagged (rules, Holt-Winters), newest first: time, node, detector, risk band (`RiskLabel`), explanation, contributing signals. Filters: risk, detector, node, window; cursor paging. Side-nav entry. Node detail has the same list for one node, and charts mark detections by `series_feature` |
| `/nodes`, `/nodes/:name` | Nodes | Node table (version, cohort, ready, risk, open incidents, facts summary, report freshness). Node detail: facts, a "Recent events" list (`views/events/RecentEvents.tsx`, Kubernetes Events for `object=/Node//<name>`), probes (probe success, probe failure rate, and failure reasons per probe from `probe_failure_rate:*`), feature series, log-template trends (new and error templates), findings, open incidents, recent changes (labels, taints, cordon) |
| `/workloads` | Workloads | `views/workloads/WorkloadsView.tsx`: table of core's `GET /workloads` (workload linking to its page, status `StateLabel`, replicas or job counters, pods ready, restarts, first image, open findings and incidents, created) with namespace and kind filters sent to core, a status filter on the loaded rows (no core filter), all in the URL, cursor paging, cards below `md`. Side-nav entry (built) |
| `/workloads/:ns/:kind/:name` | Workload detail | `views/workloads/` from `GET /workloads/{ns}/{kind}/{name}` (`useWorkload`; 404 reads "Not in core's cluster cache" and the history sections stay): summary (status, owner, created, replicas or job counters, pods and restarts, images with init tags, selector, open findings and incidents), **Pods** table (waiting reason as a state label, node links), **Conditions**, open incidents (`entity=<group>/<Kind>/<ns>/<name>`), recent changes (`views/changes/RecentChanges.tsx`, 7 days, `user,unknown` by default and a checkbox for controllers, rows expand to the diff), **Recent events** (the namespace's Events; the listed pods and their ReplicaSet or Job names are matched exactly, replaced pods by the name prefix minus longer-named siblings, `eventModel.aboutWorkload`), findings (the namespace's findings of that kind, filtered by name), and a "Risk and log templates" notice (core serves neither yet) |
| `/timeline` | Timeline | Warning Events (type "Events": a row shows the Warning label, core's `<reason> on <object>: <note> (n times)` title linking to a node or workload page, and the count and reporting controller from `GET /events` over the same window), changes (live from the change journal; each shows its summary, tool and diff), findings, detections, incidents, steps and remediations on one time axis, with type filters and zoom |
| `/findings` | Findings | Findings table across assessments and detections (severity, source, KB id or detector, object, state) with filters. Side-nav entry |
| `/findings/:id` | Finding detail | Evidence (selector before and after with the node sets; contributing signals). KB entry with source links and quotes. Suggestions with the validation report (step by step, using `StateLabel`), unsafe flags and the patch diff. Actions: Request suggestion; Open pull request (`PullRequestSection.tsx`, `pullRequestErrors.ts`, `api/hooks/pullRequests.ts`; only when the suggestion is valid and `/about` says `remediation.mode: pull-request`, or `/about` is unknown; confirm dialog, then a PR card with state, link, file, mapping, formatting and notes; live from SSE `remediation.updated` plus a 60 s re-read while open; every problem in words; no merge or apply control; fixtures in `src/test/pullRequestFixtures.ts`) |
| `/settings` | Settings | `views/settings/`: **System health** (`/readyz` through `apiGetReadiness`, which treats a 503 body as a result; `useReadiness` polls every 10 s; `healthModel.ts` reads the generated `ReadinessChecks` types, a check core omits reads "Not reported"); **Settings** (`SettingsSection.tsx`, `SettingField.tsx`, `settingsModel.ts`, `settingsErrors.ts`: an editor over `GET`/`PUT /settings`. Controls come from `value_schema` (enum select, number input with bounds, `Checkbox`, checkbox group for enum lists, JSON text otherwise); edits are batched, reviewed ("Review n changes", restart keys flagged) and sent as one PUT; per-field reset; `invalid-settings` and `setting-not-writable` shown at their keys; redaction masks add-only with the chart's locked; "Restart pending" badges, rejected overrides; the AI endpoint and key never editable; SSE `settings.changed` refreshes and toasts for another operator's change via `sse/ownWrites.ts`; disabled under the write gate, which `writes_enabled` from `/settings` and `/about` also sets); **Appearance** (theme, audit log link); **About** (`GET /about`: version, commit, auth mode and writes, store, leader, remediation mode, provider and model, endpoint host, key Secret name and mount state, redaction). In dev, Vite proxies `/readyz` as well as `/api/`, and mock mode answers it |
| `/__design` (dev builds only) | Design reference | Tokens, palette, status labels and every notification surface, in both themes |

## Data and state

- Each view uses query hooks with a sensible `staleTime`. SSE events invalidate the matching queries: `finding.*` invalidates the findings lists and the overview; `recommendation.changed` and `rollout.updated` invalidate the rollouts (lists, the watched one, details, their detections) and the overview, and `rollout.updated` the timeline too (steps), never the cohort series (under `series`, polled while watched); `incident.*` invalidates the incidents lists (the node page's too), the incident, the overview and the timeline, and `analysis.updated` that analysis job (`analyses.detail(id)`; every job when the event names none), the incidents and the overview; `change.recorded` invalidates the timeline, the changes and workloads queries and the affected node; `finding.*` and `incident.*` also invalidate `workloads`; `settings.changed` invalidates the settings view and About; `detection.created` invalidates the detections, the detection list of the rollout named by `rollout_id` (none when it is null), the overview, the timeline, the nodes list and that node, never the series queries. Invalidations are coalesced per query key: the first event naming a key starts a 1 s timer, and the key is invalidated once when it fires, so a burst of events gives one refetch per key (`createInvalidationBatcher` in `src/sse/invalidation.ts`). Kubernetes Events have no SSE type, so the `events` queries (`api/hooks/events.ts`) poll every 30 s and are refetched after a reconnect; no event invalidates them.
- One stream connection per app (`src/sse/stream.ts`), with reconnect, exponential backoff with jitter (base: core's `retry:`), and `Last-Event-ID`. It reads `/api/v1/stream` with `fetch`, not the browser's `EventSource`, because `EventSource` can't send `Last-Event-ID` after a manual reconnect or `Authorization` in `token` mode. After every reconnect all queries are invalidated, in case the replay buffer missed events. A stream that stays silent for 40 s is dropped and opened again, and a GET without an answer after 30 s fails (`src/api/client.ts`); writes have no limit. `LiveIndicator` shows Live, Connecting, Reconnecting or Offline (after 10 s down).
- Every view handles loading (Carbon skeletons), empty (empty-state text), error (`Notice`) and stale (`Notice` warning with the last update time, also shown while the stream is offline).
- Core serves `dist/` under a strict CSP (`script-src 'self'`, `font-src 'self'`, `connect-src 'self'`): no inline scripts, no data: fonts (Vite never inlines fonts), no other origins. `scripts/check-dist.mjs` checks the static part.

## Auth

- `GET /api/v1/overview` should return the auth mode and capabilities, so write controls render only when allowed. The UI reads `writes_enabled` from `/about` (`useWriteAccess`): `false`, or a 403 `writes-disabled` on a write, disables the write controls for the session and shows the kubectl alternative.
- `token` mode prompts for the token (dialog with a masked field and "Keep me signed in on this browser", checked by default). Decision 2026-12-16 (the user's choice): it persists in memory plus `localStorage` (try/catch) so refreshes and restarts stay signed in; unchecked, memory only. Never in a URL or a log. It is cleared on Sign out, on any 401 (API or SSE) and when a different token is entered. Risk: a script on core's origin can read `localStorage`; mitigations: strict CSP, no third-party origins, a dashboard bearer token only (never a cluster credential), clearing on 401. See `docs/specs/ui-design.md`, "Sign-in".
- `oidc` mode relies on the proxy session.

## Testing

- **Unit:** Vitest and React Testing Library, with MSW mocks generated from OpenAPI examples. Includes the `sse/rules.ts` table tests and the contrast test for `tokens.ts` and `palette.ts`.
- **e2e:** Playwright against the mocked API:
  - a smoke test per route
  - the computed-style test for every notification surface × kind × theme
  - screenshots of every route in dark and light
  - a header-text assertion ("KubePulse")

  Plus one nightly run against core on kind.
- **A browser sees what jsdom cannot:** class names are global, so a new block needs a name nobody uses (`kp-live` was both the header's indicator and the live list, and the button for new rows pushed the table aside; every unit test passed). Look at a changed page in `pnpm dev:mock`.
- **Lint:** ESLint (restricted notification imports) and Stylelint (no hex or `!important` outside `theme/`; no coloured start or top borders).
- **Bundle budget:** `scripts/check-dist.mjs` fails the build above 200 kB for the main script, 70 kB for the main CSS, 30 kB for the map and 25 kB for the fixes (gzip).
