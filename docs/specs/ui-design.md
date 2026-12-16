# Spec: KubePulse UI design

This is the visual contract for `ui/`. The dashboard follows IBM's Carbon Design System. It is **dark by default** and **blue-first**: blue carries the brand and the data, and other hues appear only where they carry meaning. Notifications have **no borders or accent stripes**. The `dashboard-ui` skill says how to build it, and ADR-0007 records the decision.

## Principles

1. **Carbon first.** Use Carbon components, tokens, the 2x grid, IBM Plex type and Carbon motion. Custom styling exists only where this spec defines it.
2. **Dark by default.** The Carbon `g100` theme, with light (`g10`) available.
3. **Blue-first.** Interactive elements, data series, information, healthy and passed states are blue. Warm hues (yellow, orange, red) mean "needs attention". The UI uses no green.
4. **Meaning never rests on colour alone.** Every status has an icon shape, a text label and a colour.
5. **No decorative borders.** No accent stripe on any side of a notification, tile, card, table row or panel. No outline around notifications. No coloured top bars, gradients, rounded "cards" or emoji. The only shadows are Carbon's own elevation for overlays (toasts, menus, modals, panels). Carbon's functional indicators stay: the selected tab, the active side-nav item, the focus ring and input underlines.
6. **Quiet and dense.** The data is the interface. One primary (blue) action per page.

## Identity

- **Name:** KubePulse, in the UI shell `HeaderName`. Carbon's `HeaderName` defaults its `prefix` to "IBM", so set `prefix=""`. KubePulse is not an IBM product: no IBM logo, 8-bar mark or "IBM" text anywhere.
- **Wordmark:** "KubePulse" set in IBM Plex Sans SemiBold. **Favicon:** one pulse line in Blue 50 on Gray 100 (SVG).
- **Fonts:** IBM Plex Sans for UI and IBM Plex Mono for ids, YAML, flags and metric names. Both are **bundled locally**; the dashboard makes no font or CDN requests, because clusters may be air-gapped.

## Themes

| Choice | Carbon theme | Notes |
|---|---|---|
| Dark (default) | `g100` | The whole app, UI shell included |
| Light | `g10` | |
| System | `g100` or `g10` from `prefers-color-scheme` | |

- **Toggle:** a header global action (moon and sun icons) opens a menu with Dark, Light and System. The choice is stored per browser (`localStorage`, wrapped in try/catch) and never on the server.
- **Scope:** the theme drives Carbon components, Carbon Charts (`theme` option), code viewers and the `--kp-*` tokens below.

## Colour

### Carbon tokens come first

| Need | Token |
|---|---|
| Surfaces | `$background`, `$layer-01`, `$layer-02`, `$layer-hover-01` |
| Text | `$text-primary`, `$text-secondary`, `$text-helper` |
| Actions and links | `$button-primary` (Blue 60), `$link-primary`, `$focus` |
| Status | `$support-error`, `$support-caution-major`, `$support-caution-minor`, `$support-info` |

### KubePulse tokens (`ui/src/theme/`, built from `@carbon/colors`, exposed as CSS custom properties)

| Token | Dark (`g100`) | Light (`g10`) | Use |
|---|---|---|---|
| `--kp-accent` | Blue 40 `#78a9ff` | Blue 60 `#0f62fe` | Primary series, active step, healthy, passed and continue states |
| `--kp-accent-strong` | Blue 50 `#4589ff` | Blue 70 `#0043ce` | Hover and selected emphasis in charts |
| `--kp-accent-subtle` | Blue 90 `#001d6c` | Blue 10 `#edf5ff` | Background of info notices, selected-row tint, added diff lines |
| `--kp-context` | Gray 50 `#8d8d8d` | Gray 60 `#6f6f6f` | Baselines, pending cohort, step markers, thresholds |
| `--kp-band` | Blue 40 at 24% opacity | Blue 60 at 16% opacity | Forecast and prediction intervals |

The hex values are for reference. Code imports the named colours from `@carbon/colors` and never hard-codes hex outside `ui/src/theme/`.

### Data palette (charts)

| Slot | Dark | Light |
|---|---|---|
| 1 | Blue 40 `#78a9ff` | Blue 60 `#0f62fe` |
| 2 | Cyan 40 `#33b1ff` | Cyan 60 `#0072c3` |
| 3 | Teal 40 `#08bdba` | Teal 60 `#007d79` |
| 4 | Purple 40 `#be95ff` | Purple 60 `#8a3ffc` |
| Context | Gray 50 | Gray 60 |

- Prefer one or two series. Use at most four per chart; split anything more into small multiples.
- Every chart has a legend or direct labels.
- **Sequential scale** (heatmaps, risk): dark runs Blue 90 → Blue 30 in seven steps (low values sit close to the background); light runs Blue 10 → Blue 70.

### Status and severity

Each level has a distinct icon **shape** (pick the matching icons from Carbon's status-indicator set in `@carbon/icons-react` at the pinned version).

| Level | Colour | Shape | Label |
|---|---|---|---|
| Critical | `$support-error` | Filled circle with × | Critical |
| High | `$support-caution-major` | Filled diamond with ! | High |
| Medium | `$support-caution-minor` | Filled triangle with ! | Medium |
| Low | `--kp-accent` | Filled square with i | Low |
| Info | `$icon-secondary` | Outline circle with i | Info |

| State | Colour | Icon | Label |
|---|---|---|---|
| Continue / healthy / passed | `--kp-accent` | Checkmark | Continue, Healthy, Passed, Ready, Reporting, Live |
| Investigate (needs attention) | `$support-caution-minor` | Triangle | Investigate, Silent, Cordoned, Offline, a `False` report condition |
| Pause | `$support-error` | Pause | Pause rollout |
| Unsafe or failed | `$support-error` | Outline circle with × | Unsafe: reason, Failed, Not ready |
| In progress | `$icon-secondary` | In-progress (half-filled) circle | Pending, Running, Connecting, Reconnecting |
| Skipped or unknown | `$icon-secondary` | Outline circle | Skipped, Unknown, Missing |

- `StateLabel` renders these six states; the text is always shown, so the label can name the specific condition ("Canary mesh down: Unreachable").
- A value core hasn't reported is shown as "Not reported yet" (or "Not available yet" for features core doesn't serve), never as a default or zero.

- A severity renders as icon plus text (`SeverityLabel`), never as a coloured badge alone.
- **Diffs:** added lines get a `+` marker on `--kp-accent-subtle`; removed lines get a `−` marker in `$text-secondary` on `$layer-02`.

## Layout

- **UI shell:**
  - `Header` with global actions: live-status indicator, notifications, theme, and the token or user. The live-status indicator is a `StateLabel` in a polite status region: Live, Connecting, Reconnecting, or Offline once the stream has been down for over 10 s.
  - `SideNav`, collapsing to a rail below `lg`, with entries Overview, Upgrade readiness, Rollouts, Incidents, Nodes, Detections, Workloads, Timeline, Findings and Settings.
- **Content** sits on the Carbon 16-column grid. Usable from `md` (672 px); designed for `lg` and wider.
- **Page header:** breadcrumb, title (`productive-heading-04`), at most one primary (blue) button on the right, and secondary actions as ghost or tertiary buttons.
- **Overview tiles:** Carbon `Tile` on `$layer-01` with no border. The value is in Plex Sans Light at `productive-heading-05`; the label in `$text-secondary` at `label-01`.
- **Tables:** Carbon `DataTable` (compact or short rows), with a toolbar search, filters and sortable headers. Selected rows get `--kp-accent-subtle`.

## Notifications

There are four surfaces, all built on Carbon notification components wrapped in `ui/src/components/feedback/`:

| Surface | Component | Use |
|---|---|---|
| Inline notice | `Notice` | In-page messages, such as a load error or a stale-data warning |
| Toast | `Toast` | Transient events |
| Banner | `Banner` | Page-level conditions that persist (a rollout paused, the agent connection lost) |
| Notification panel | `NotificationPanel` | History, opened from the header bell |

### Visual rules (every surface)

- **No border on any side and no outline.** Carbon's low-contrast notifications draw a 3 px start-side stripe and a 1 px outline (through borders or pseudo-elements, depending on the version); both are removed. No accent bar of any kind replaces them.
  - **The one exception, forced colours only:** under `@media (forced-colors: active)` (Windows High Contrast), notifications keep Carbon's `1px solid transparent` outline. The system drops backgrounds in that mode and paints the transparent outline in a system colour, so it is the only visible boundary. It has no effect in normal rendering, where the computed-style test still requires `outline-style: none`.
- **Backgrounds:** info and success use `--kp-accent-subtle`. Warning, caution and error use `$layer-01`, or `$layer-02` when the surface already sits on a layer.
- **Content:**
  - leading status icon, 20 px, in the status colour
  - title in `$text-primary` (`heading-compact-01`)
  - body in `$text-secondary` (`body-compact-01`)
  - actions as ghost or tertiary blue buttons
- **Shape:** square corners. Padding `spacing-05`; gap `spacing-04` between icon and text.
- **Toasts:**
  - top right, below the header, stacked with `spacing-03`, at most 3 visible; they keep Carbon's overlay elevation
  - info and success dismiss themselves after 6 s, pausing on hover or focus
  - warning and error stay until dismissed
- **Banner:** spans the content width at the top of the page body, and can't be dismissed while its condition holds.
- **Notification panel:**
  - Carbon `HeaderPanel` with SSE events from this session plus the last 24 h of `/api/v1/timeline` items (finding, detection, remediation), grouped by day
  - items separated by spacing, not divider lines; hover uses `$layer-hover-01`
  - an unread dot in `--kp-accent`; filters by kind and severity
- **Screen readers:** info and success use `role="status"`; warnings and errors use `role="alert"`.

### What raises what

| SSE event | Condition | Kind | Surface |
|---|---|---|---|
| `finding.created` | critical or high | error or warning | Toast + panel |
| `finding.created` | medium, low or info | info | Panel |
| `finding.resolved` | any | info | Panel |
| `assessment.updated` | phase `Completed` or `Failed` | info or error | Toast + panel |
| `recommendation.changed` | to `pause` | error | Banner on that rollout's page, toast elsewhere, panel |
| `recommendation.changed` | to `investigate` | warning | Toast + panel |
| `recommendation.changed` | to `continue` | info | Panel |
| `detection.created` | risk ≥ `investigate` | warning | Panel |
| `remediation.updated` | validated, failed or unsafe | info, warning or error | Toast + panel |
| `agent.silent` / `agent.recovered` | any | warning / info | Panel; overview tile |
| `incident.opened` | high or critical | error | Toast + panel; overview tile |
| `incident.opened` | low or medium | warning | Panel; overview tile |
| `incident.resolved` | any | info | Panel |
| `analysis.updated` | ready, or ready with failed checks | info or warning | Toast + panel |
| `change.recorded` | any | none | Timeline and workload pages update live; no notification |
| Stream disconnected for over 10 s | | warning | Header live indicator; inline notice on live views |

## Charts

- **Library:** Carbon Charts. Set `theme` to the active Carbon theme, and map series to palette slots through `color.scale`. Turn on the toolbar's CSV and PNG export.
- **Cohort chart:** upgraded in slot 1, solid; pending in the context colour, dashed where the library supports it, otherwise labelled directly. Rollout steps are vertical context-coloured lines with labels, and the active step uses `--kp-accent`.
- **Risk over time:** slot 1 area. The `investigate` and `pause` thresholds are labelled horizontal context lines, not coloured bands.
- **Forecast intervals:** `--kp-band`.
- **No data:** show a Carbon empty-state message, never an empty axis.
- **Detection markers:** a detection is drawn on the chart whose catalogue feature equals a contributing signal's `series_feature` (never for `null`), as a vertical line coloured by risk band (low, investigate, high; `riskColors` in `palette.ts`, warm hues, 3:1 contrast tested) and labelled with detector, band and risk; the tooltip carries the explanation, and a text note repeats the count and the highest risk. Risk bands: 0.3 to 0.6 low, 0.6 to 0.8 investigate, 0.8 and above high. Markers are memoized with the series data and never rebuilt on clock ticks.

## Sign-in (auth mode `token`)

**Decision (2026-12-16, the user's choice):** the dashboard token persists across page refreshes and browser restarts, so it is kept in memory and in `localStorage` (wrapped in try/catch). This replaces the earlier rule "memory only".

- **Dialog:** a header action opens a modal with a masked token field and a "Keep me signed in on this browser" checkbox, checked by default. Unchecked, the token stays in memory for this page only and nothing is written to storage.
- **Sending:** `Authorization: Bearer` on every API call and on the SSE fetch; never in a URL, never logged.
- **Clearing:** the stored token is removed on Sign out, on any 401 from the API or the SSE fetch (a stale or rotated token), and when the user signs in with a different token.
- **Risk:** any script running on core's origin can read `localStorage`, so an XSS bug would expose the token.
- **Mitigations:** the strict CSP (`script-src 'self'`, no inline scripts, `connect-src 'self'`); no third-party origins or scripts; the token is a dashboard bearer token only, never a cluster credential; clearing on 401 and sign-out. A leaked token is rotated by the operator in the chart values.

## Type and motion

- Carbon productive type tokens. Ids, YAML and metric names use `code-01` / `code-02` in Plex Mono.
- Carbon productive motion. Under `prefers-reduced-motion`, there are no transitions; live updates swap content in place.

## Accessibility

- WCAG 2.1 AA in both themes: text at least 4.5:1, and graphics (series, icons, thresholds) at least 3:1 against their background.
- Keyboard access for everything, with Carbon's visible `$focus`.
- Every chart has a data-table alternative.

## Enforcement

| Rule | How it is checked |
|---|---|
| No borders or outlines on notification surfaces | A Playwright test reads computed styles for every surface × kind × theme. Border widths on all four sides of the element and of its `::before` and `::after` are 0 px, and `outline-style` is `none` |
| Contrast | A unit test computes WCAG contrast for every `--kp-*` token and palette slot against `$background`, `$layer-01` and `--kp-accent-subtle` where it is used |
| Carbon notifications used only in wrappers | ESLint `no-restricted-imports` blocks `InlineNotification`, `ToastNotification`, `ActionableNotification` and `Callout` outside `ui/src/components/feedback/`, plus `StaticNotification` (Carbon's deprecated alias for `Callout`), `NotificationActionButton`, `NotificationButton`, and any deep `@carbon/react/*` import that could reach them |
| No stray colours | Stylelint blocks hex colours and `!important` outside `ui/src/theme/`, and blocks `border-left`, `border-inline-start` and `border-top` with a colour value in component styles |
| No IBM branding | A test asserts that the rendered header text is exactly "KubePulse" |
| Visual regressions | Playwright screenshots of every route, dark and light, against the mocked API; reviewed on change |
| Reference page | A dev-only `/__design` route shows tokens, the palette, status labels and every notification surface in both themes |
