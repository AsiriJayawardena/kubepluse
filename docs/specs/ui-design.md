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
| Partly done | `$icon-secondary` | Circle with − | "2 passed, 5 not run", Partly works |
| Waiting for a person | `--kp-accent` | Circle with dots | Waiting for your approval |
| Undone | `$support-caution-minor` | Return arrow | Undone |

- `StateLabel` renders these nine states; the text is always shown, so the label can name the specific condition ("Canary mesh down: Unreachable").
- **A checkmark is a claim.** A set of checks gets one only when every check ran and passed; with any check not run it is "Partly done" and the text counts both. A finished job gets one only when its result is usable: a job whose answer was rejected is "Failed: rejected by the schema check", not "Completed". A fix gets one only when every signal was measured and met, or a person kept it.
- **Model text** carries a plain gray `Tag` "AI". Carbon's own AI label is not used, because it is drawn with gradients (principle 5).
- A value core hasn't reported is shown as "Not reported yet" (or "Not available yet" for features core doesn't serve), never as a default or zero.

- A severity renders as icon plus text (`SeverityLabel`), never as a coloured badge alone.
- **Diffs:** added lines get a `+` marker on `--kp-accent-subtle`; removed lines get a `−` marker in `$text-secondary` on `$layer-02`.

## Layout

- **Content** sits on the Carbon 16-column grid. Usable from 360 px (`sm`); designed for `lg` and wider. Breakpoints are Carbon's (`@carbon/layout`, and the Sass `breakpoint()` mixins): `sm` below 672 px, `md` from 672 px, `lg` from 1056 px. The page never scrolls sideways at 360 px.
- **Page header:** breadcrumb, title (`productive-heading-04`, `productive-heading-03` below `md`; long names wrap), at most one primary (blue) button on the right (below the title on small screens), and secondary actions as ghost or tertiary buttons.
- **Overview tiles:** Carbon `Tile` on `$layer-01` with no border. The value is in Plex Sans Light at `productive-heading-05` (words such as "Not available yet" at `productive-heading-03`); the label in `$text-secondary` at `label-01`. Each tile has a title, one number, a line of context and, where there is one, a link. Carbon grid: one column below `md`, two at `md`, four at `lg`.
- **Tables:** Carbon `DataTable` (compact or short rows), with a toolbar search, filters and sortable headers. Selected rows get `--kp-accent-subtle`.

### UI shell

- **Header** with global actions: the fixing indicator (only while fixing is on, "Fixes" below), live-status indicator, notifications, theme, and the token or user. The live-status indicator is a `StateLabel` in a polite status region: Live, Connecting, Reconnecting, or Offline once the stream has been down for over 10 s. Below `md` it shows its icon shape only (the label stays for screen readers and in its tooltip); every global action stays in the header at 360 px.
- **SideNav** (Carbon `SideNav`; Carbon's own hover and focus expansion is off, so it opens only on request):

  | Width | Default | On request |
  |---|---|---|
  | `lg` and wider | Expanded (256 px) beside the content | A toggle at the foot collapses it to a 48 px icon rail. The choice is kept per browser (`localStorage` key `kubepulse.sideNav`, in try/catch) |
  | `md` | Icon rail; each icon has a Carbon tooltip with its label | The toggle opens it full width over the content, with a scrim |
  | Below `md` | Hidden; a `HeaderMenuButton` (hamburger) in the header | Opens it as a drawer over the content, with a scrim |

  Over the content (`md` overlay, small-screen drawer) it traps focus, closes on Escape, a scrim click or a followed link, and returns focus to the control that opened it (after a followed link the title of the new page takes it). The rail keeps the room of each group heading, so no icon moves when the nav opens or closes. While open it is a modal dialog (`role="dialog"`, `aria-modal`, labelled "Navigation") and the header and page behind it are `inert`. A modal opened over it (the sign-in dialog after a 401) owns the keyboard: the nav's Tab trap and Escape handling stand down, the nav is `inert` meanwhile, and Escape closes only the topmost layer. The nav is pinned to the viewport (below the header, one viewport tall), so its foot control stays visible on long pages. A skip-to-content link comes first in the header.
- **Entries, grouped** under small headings (`label-01`, `$text-helper`), separated by space, not lines:
  - **Monitor:** Overview, Map, Nodes, Detections, Timeline
  - **Upgrade:** Upgrade readiness, Findings, Rollouts
  - **Investigate:** Incidents, Fixes, Workloads
  - **System:** Settings, Audit log
- **Not built yet** (a placeholder page): the entry stays, with its label in `$text-helper` and a gray "Soon" `Tag`. Its page says so plainly, lists what it will show and links to what works today, so it never looks broken.
- **Badges:** a count beside an entry when it is non-zero: open findings on Upgrade readiness, detections in the last 24 h at investigate or above on Detections, open incidents on Incidents, fixes waiting for approval on Fixes (all from the overview). Visual only; screen readers get the count as the link's description, so the link's name stays its label. In the rail the count sits on the icon's corner.
- **Active entry:** Carbon's selected style (`$background-selected` and the 3 px `$border-interactive` indicator, a functional indicator per principle 5) and `aria-current="page"`.

### Responsive layout

- **Tables** below `md`: the findings, detections, nodes, assessments and report-conditions tables become stacked cards (the row's main value as the card title, then label and value rows) with a "Sort by" menu. The findings and nodes tables, too wide for a tablet, stay cards at `md` (two per row). Other tables scroll inside their own container, never the page.
- **Filters** collapse behind a "Filters" disclosure below `md` (with the number of filters set); from `md` they show inline.
- **Key-value lists** stack the label above the value below `md`.
- **Charts** are full width on small screens and keep their redraw rules (memoized; never redrawn on clock ticks). Legends keep the end of a long series name, where node names differ.
- **Long values** (ids, field paths, object keys, URLs, regexes) wrap at their separators (`.`, `/`, `_`, `=`, `:`, `,`, `@`, and hyphens), and only break inside a word when one word alone is wider than its box.

### Presenting data

- **Empty values** show as an em dash "—" (`EmptyValue`, with a screen-reader label such as "No field"), never as the word "None". A value core hasn't reported is still "Not reported yet" (see above): unknown is not empty. A count of zero is "0".
- **Human text before raw data:** a not-applicable KB entry reads as its title and a sentence built from its condition ("Not applicable: Calico isn't detected (no calico-node DaemonSet found)"); the raw condition is behind "Show condition", in Plex Mono.
- **Coverage** is a row of counts (Applicable, Evaluated, Fired, Manual, Skipped; non-zero Fired, Manual and Skipped tinted `--kp-accent-subtle`), with the same information as one sentence for screen readers.
- **Findings tables:** the KB entry's title is the main text with its id below in small Plex Mono; messages show two lines with "More". Findings with the same KB entry, severity, status, field and message (apart from the object's name) are one row, "Affects 3 nodes", that expands to each object's finding; the message shows the name as "‹name›". A "Group similar findings" checkbox turns grouping off.
- **Finding detail** leads with the plain message and "What to do" (on `--kp-accent-subtle`), then the summary, the evidence, and the KB entry: its sources with quotes first, then what it checks. The review state is a quiet gray `Tag` ("Draft: not yet verified by the author"). The curator's research notes are for KB reviewers: collapsed at the end under "Curator notes (for KB reviewers)".
- **Open a pull request** (Finding detail, in each suggestion card; api.md "Pull requests"). Only in pull-request mode: the button shows when the suggestion is valid and `GET /about` says `remediation.mode` is `pull-request` (when `/about` is not available it shows and `pull-request-disabled` is handled in words). It is disabled once writes are known off (auth mode `none`) and while a request runs. No merge control exists anywhere, and nothing on this card changes the cluster. A confirmation dialog states: "Open a pull request in ‹repo› on branch `kubepulse/fix-‹id›`. KubePulse never merges it and never changes the cluster." (core does not expose the repository before a request, so the dialog says "your GitOps repository"; the card shows the real one). The result is a PR card: a `StateLabel` (Opening, Open, Merged, Closed, Failed; Merged is `ok`, Closed `unknown`, Failed `failed`), a link to the request (opens a new tab), repository, base and branch, the file path with the mapping method (Argo CD, Flux, path mapping) and its detail, formatting ("Comments and layout kept" or "Rewritten: the file lost its comments, so review the whole diff"), the notes, and "Found on its branch after an earlier attempt" for `adopted`. The card follows SSE `remediation.updated` (`pull_request_state`) and re-reads while open (once a minute, as core re-reads the host); a `check_error` shows as a warning that the state may be stale. Every problem has words: 403 `writes-disabled`, 422 `pull-request-disabled`, `gitops-not-configured`, `suggestion-not-eligible`, `no-file-mapping`, `patch-not-applicable` (with core's reason and notes), 409 `pull-request-exists` (a link) , `pull-request-in-progress`, `branch-exists`, 502 `git-host-error`, 503 `git-host-unavailable` (wait `Retry-After`) and 500.
- **Overview** order: "Needs attention" first, then health (nodes ready, node agents, metrics store, detections, open findings, incidents, rollouts), then the charts, then the upgrade context (Kubernetes version, last assessment).
  - **Needs attention** lists what a person has to act on, the most urgent first: a failed undo, a rollout on `pause`, open incidents (severity, then age; at most five and a link to the rest), fixes waiting for approval, and failing health checks. Each is one line with its `StateLabel` or `SeverityLabel` and one link. With nothing to report it is one line: "Nothing needs attention", with the time of the last answer from core.
  - Health tiles are quiet while healthy: the value and its context, no emphasis. The rollouts tile names the watched rollout's versions and recommendation and links to its monitor.
- **Recommendations** render as `StateLabel`s: Continue, Investigate, Pause rollout, each with the risk. A rollout with no recommendation yet (no metrics store, or no scored window) shows "Not evaluated" (outline circle), never Continue. When `hysteresis.state` is below the action the label adds "clearing" ("Pause rollout, clearing: this window alone gives Continue"); when above it, "rising".
- **Rollouts** (`/rollouts`): the watched rollout first, on a `$layer-01` panel: versions, kind, recommendation, cohort progress (a Carbon `ProgressBar`, upgraded nodes out of all) and the current step. Then a table of rollouts (cards below `md`) with a phase filter (default: ended) and cursor paging. With no rollout at all, the empty state explains auto-detection and the RolloutMonitor resource.
- **Rollout monitor** (`/rollouts/:id`), in this order: a `Banner` (error) while the action is `pause` and the rollout is watched; the summary (versions, phase and reason, origin, kind, duration); the recommendation (action, risk, since, and each reason detection with its explanation and node); the step timeline; the cohort chart; risk over time; the rollout's detections with mode and step filters.
- **Step timeline:** one row per node, nodes with steps in the order of their first step, then the pending nodes ("Not started"). Each row draws its steps to scale over the rollout's span (finished steps in `--kp-context`, the current step in `--kp-accent`; decorative and `aria-hidden`), above the same steps as text (kind, start, duration, "In progress"). The current step's row is tinted `--kp-accent-subtle`. The track shrinks with the page; it never scrolls sideways.
- **Incidents** (`/incidents`): the default view lists open incidents first, then resolved ones, as two tables (newest opened first, each with its own cursor paging); the State filter (Open first, Open, Resolved, All) shows one list instead. The filters (state, type, severity at or above, namespace with "No namespace: nodes and the cluster", entity kind) are applied by core and kept in the URL, so the overview tile can link to a filtered list. A row shows the severity, the type and entity (linking to the incident), the likely cause (two lines with More), the cause confidence marked "rule-based", when it opened (and "re-opened" when it was), the last signal, the affected pods and nodes, a "During rollout" tag and a "Planned maintenance" tag (a gray `Tag` with the wrench icon, so the label is not colour alone; the severity shown is core's, already one level lower). A **Maintenance** filter (All, Only planned maintenance, Exclude planned maintenance) maps to `maintenance=` and is kept in the URL. Cards below `lg`. The empty state says what opens an incident. Node detail lists the node's own open incidents the same way.
- **Incident detail** (`/incidents/:id`), in this order:
  - the header: severity, type, the entity linked to its Node or Workload page, the state with its times (opened, re-opened, resolved, last signal), and the rollout it happened during, linked to its monitor. An incident with `during_maintenance` carries the "Planned maintenance" tag and one line under the header: "Started during planned maintenance on ‹node›: cordoned by ‹manager› at ‹since›" (and "until ‹until›" or "still in progress", and "during rollout ‹id›" linked to its monitor when there is one), followed by a "Cordon change record" link to its entry under Linked changes (or just the change id when the incident does not list it). It is reported, never hidden; the likely cause already ends in "(during planned maintenance on ‹node›)";
  - the **likely cause** panel on `--kp-accent-subtle`: the rule's sentence, the rule id, the confidence labelled "rule-based, not calibrated", and the likely trigger change, linked to its entry under Linked changes;
  - **Last words before the restart** (`last_logs`, data-formats §9), only when there are any: per restart, newest first, the container, its pod, when the node agent saw the restart, and the last log patterns, each with its level in words. The section says that they are masked patterns and that the lines themselves never leave the node. The text comes from the application: plain text, never markup or links;
  - **Explain with AI** (api.md "Incident analyses"; data-formats §9 "IncidentAnalysis"), described below;
  - the incident's timeline, oldest first: opened, re-opened, resolved, each trigger in words, and each linked change (the first 25, then "Show all");
  - **linked changes**, each with its summary, tool, actor and time, the diff behind "Show details and diff", and its **rollback proposal**. When core offers one: "Proposal only: nothing on this page changes the cluster", the description, the steps, the change before and after, the JSON Patch in a copyable code block that scrolls inside itself, the notes and the undo. When core refuses: "No rollback offered" and core's reason in plain words. **No approval exists on this page:** with fixing on, "Find a fix" leads to the fix page, the only place that has one ("Fixes" below). A notice names linked changes the change journal no longer holds;
  - the affected pods, nodes (linked) and workloads (linked), and the linked findings (linked to Finding detail).
- **Explain with AI** (a section after the likely cause, anchor `#explain`). Advise only: "Advice only: nothing here changes the cluster" leads the section, and **no approval exists** in it.
  - **The action:** one primary button, "Explain with AI", or "Explain again" once the incident has an analysis. Like Suggest a fix it follows the auth model: once the session knows writes are off (a 403 `writes-disabled`, auth mode `none`) it is disabled and the section says how to turn on token mode (and offers Sign in). It is also disabled after a 403 `analysis-disabled` or `remediation-disabled` (said in words), while the shown analysis is queued or running, and while a `Retry-After` wait runs (the seconds left are shown).
  - **Following the job:** the POST answers 202 `{id, reused: false}` (a new job) or 200 `{id, reused: true}`; both are followed through `GET /analyses/{id}`. A reused answer adds an info notice: core already analysed this exact evidence with the same provider and model, so it answered with that analysis and called no model. A 409 `analysis-in-progress` follows its `analysis_id` instead. SSE `analysis.updated` refetches the job; while it is queued or running it also polls, every 3 s while the live stream is not Live and every 15 s while it is. Queued and running show Carbon `InlineLoading` ("Waiting to start", "Building the evidence pack and asking the model").
  - **Refusals in words:** 403 `writes-disabled`, `analysis-disabled` (`incidents.explain: off`) and `remediation-disabled` (`remediation.mode: none`); 401 (sign in); 404 (the incident is gone); 422 (a malformed id); 429 `too-many-jobs` and 503 `cache-not-synced` with the `Retry-After` wait (10 s when core sends none); 500 `pack-failed`; anything else as core's detail.
  - **Which analysis:** the latest id in `analyses` (or the one just requested or followed); earlier ones are listed newest first, each behind "Show earlier analysis", fetched when opened.
  - **The job:** its state as a `StateLabel`, the outcome, when it was requested, and the model and provider shown plainly: provider, the model asked for, the model the answer named (when different), the prompt version, manual or automatic (`trigger`), who asked, and the evidence hash. Either model being `kubepulse-llm-stub-not-a-model` adds a gray `Tag` "Stand-in provider, not an AI model". The provider calls link to their audit entries (`/audit?analysis=<id>`).
  - **The result** (`ok`): the probable cause; the confidence, labelled "model's estimate, not calibrated"; citations as chips linked to the pack items (each item's id, kind and source are listed under "Evidence sent to the model"), and a change item's chip links to its entry under Linked changes; the flags as warnings. Then each action, on `$layer-01`, separated by space: its kind and description, citations, risk and undo, notes, unsafe flags as notices, the patch in a copyable code block that scrolls inside itself (never the page), and the seven validation steps (pass, fail or skipped, with each detail; six for an answer stored before the step `effect` existed). A rollback says "Computed from change record ‹id›" (linked) because KubePulse computes its patch, never the model; a patch or scale says "Patch written by the model"; a manual action says "Text only: not validated". The sandbox step is always skipped for incident actions, and the section says why: there is no scenario harness that can replay an arbitrary incident. Dropped actions follow, each with its reason, then the answer checks.
  - **Other outcomes:** `insufficient_context` is an info notice and what the pack lacked, from `pack.metadata` (`missing`, `dropped`, the log-template note), or that it names nothing; `rejected` is a warning notice and the answer checks (schema, citations) with their details; `failed` is an error notice with core's `error`. An analysis core no longer holds (404, deleted `audit.retentionDays` after it completed) says so.
- **Kubernetes Events** (api.md "Events"; data-formats §10). Shown as stored: one row per episode, with its count, first and latest occurrence and the redacted note. There is no SSE type for Events, so the views poll every 30 seconds (a reconnect refetches them too) and never claim to be live.
  - **Timeline:** "Events" is a type in the filter, on by default. Core returns Warning rows only, at `first_seen`. A row shows the type "Event", the Warning `StateLabel`, the title core wrote (`<reason> on <object>: <note> (n times)`), the object (a node links to its page, a workload kind to its workload page, a pod is plain Plex Mono because pods have no page), the count and the reporting controller. Count and controller come from `GET /events` over the same window (like the change records); until that loads, the title's own "(n times)" is the count.
  - **Incident detail:** a trigger of kind `event` is resolved through `GET /events/{ref}` and read as "‹reason› (n times), ‹note›" with its type, object, and first and last seen, in the timeline item and in the Signals summary. While it loads the item shows "Event ‹id›"; when core answers 404 (the Event was removed by `collection.events.retentionDays`) it reads "Event ‹id›: no longer stored (removed by retention)" in words, as a muted line, never as an error notice, and the incident stays fully usable. Any other failure shows one inline "Could not load this Event" line with the problem's detail.
  - **Node detail and Workload detail:** a "Recent events" section: Warning rows first, then Normal, newest first within each, up to 8; the type, reason, message (two lines with More), count, latest occurrence and reporting controller. "Show all events" loads the rest of the object's events in place with cursor paging (the timeline has no object filter, so there is no deep link). A node asks `object=/Node//<name>`. A workload asks the namespace's events and keeps those about the workload itself and about pods and ReplicaSets whose names begin with `<workload>-`: core has no owner relation on Events, so this is a name heuristic and the section says so. Cards below `md`; an error is a `Notice`; the empty state says no Events are stored (they are kept for `collection.events.retentionDays`).
  - **System health:** `/readyz` `checks.events` is shown with the other readiness checks on Settings ("Settings", below): rows, buffer, last write, and the informer's list failure with a plain explanation.
- **Cohort chart feature:** a menu of catalogue features, defaulting to the top reason detection's `series_feature`, else `probe_success:cross_node_pod`. Requests ask for at most 240 points over the rollout's span. When the metrics store is down the chart shows its notice and the rest of the page stays.
- **Toggles:** Carbon's `Toggle` draws its on state in `$support-success` (green), so binary view options use a `Checkbox` instead.

### Cluster map (`/map`)

The tenth view (api.md "Map"). It shows where things run, what reaches them, and what can hold up an upgrade. It is for looking only: nothing on the page changes the cluster.

**The page** fills the window below the header: the title with one status line ("Upgrade to 1.35: 2 of 4 nodes done. 2 pods need attention."), a toolbar, the map, and a key that names each sign in use.

- **Status line:** the upgrade, what needs attention now, and what could hold up or break an upgrade ("1 part could hold up or break an upgrade."). The numbers are core's own (`totals.attention`), so they also count what a large cluster's map leaves out. "Nothing on the map needs attention now." is said only when core has read everything, follows it, and has no open incident about the whole cluster. When a filter hides parts that need attention, it says how many.
- **Toolbar:** By node or By app (Carbon `ContentSwitcher`), the namespace, three checkboxes (System parts, on; Only problems, off; All connections, off), a search, and zoom out, Fit and zoom in. It takes a second line where the window is too narrow for one. Below `md` the checkboxes and the namespace collapse behind "Filters". "System parts" off hides no part that needs attention now.
- **Search** lights the parts it finds; Enter opens the first.
- **Left lane**, with a small heading each: From outside (Ingress, shown by its host names), Services, Guards (budgets and webhooks), Settings that pick nodes. A heading holds 40 cards at most: what needs attention, belongs to the picked part or was found comes first, then what has the most pods. The key says how many more there are.
- **The rest:** by node, one box per node; by app, one box per namespace. A box holds blocks, one per app, each with the app's name and its pods as squares. System parts come last in a box, under their own heading. Pods without a node have a box of their own, "Waiting for a node", and so have apps that need attention and have no pods, "Apps without pods". A node that core no longer lists and that still has pods says "No longer in the cluster"; where core has not read the nodes at all, it says "KubePulse has not read this node". The box of the pods without a node says "No node fits these pods yet" only when the scheduler found none for one of them.

**Signs.** Every state has a shape, a word and a colour; the word is in the tooltip, the panel, the key and the button's name.

| Part | State | Look |
|---|---|---|
| Pod (26 px square) | Ready | Filled `--kp-accent`, no icon |
| | Starting | Outline in `--kp-accent`, half-filled circle |
| | Failing, Not ready, No node found | Filled `$support-error`, × |
| | Cannot be moved | Filled `$support-caution-minor`, ! |
| | Leaving | Outline in `$icon-secondary`, no icon |
| Node, app, service, guard | | Its `StateLabel` beside the name, only where there is something to say. Node: Not ready, Memory pressure, Disk pressure, Too many processes, Network unavailable, Cordoned, Draining, Upgrading, Upgraded, Waiting. App: Failed, Pods are missing, Open incident. Service: Nothing answers, Its service is missing, Starting; an Ingress with several services: A service does not answer. Guard: Holds up worker-2, Would hold up a drain, Nothing answers, Only one pod answers, Answers from one node |
| Any part with an open finding of severity medium or higher | Next upgrade | The `SeverityLabel` icon of its worst finding |

- A failing pod's word comes from its reason: "Image cannot be pulled", "Keeps crashing", "Ran out of memory", "A setting it needs is missing or wrong", else "Failing" with the reason in Plex Mono.
- **Lines** are quiet curves behind the labels, so no line crosses a word. They are drawn for problems (nothing answers behind a service, a budget holds a node, a setting would lose nodes) and for the picked part. "All connections" adds the rest, faint. It is off by default, because on a small cluster it is already a tangle.
- **A setting that picks nodes** draws a line to each node it would lose, dashed and ending in ×; when it is picked, also to the nodes it keeps. The panel says it in words: "Picks 1 node today, none after the upgrade to 1.24."

**Picking a part** (a click, or Enter on it) opens the details and lights up what it is connected to. The others step back: squares and lines go to 30% opacity, icons to `$icon-disabled`, names to `$text-helper`, which still reads at 4.5:1. Escape, the same part again or an empty place ends it. Escape works wherever the focus is on the page; in a search field that holds text it empties the field first.

**Details** (a panel on the right, 340 px; a bottom sheet below `md`): name, kind, `StateLabel`; what is wrong, from the stored incident ("likely cause", linked) or finding (its message, linked), fetched when the panel opens; the facts; "Connected to", where each entry picks that part; and a link to the part's own page. A pod has no page, so its panel links to its app. When nothing is stored about a failing pod, the panel says "No incident yet" and never guesses a cause. No text in the panel names a Secret: for a configuration error it gives the cause without Kubernetes' message, and any other stored text loses the names of Secrets. The incident's own page has the whole text. When the pods of a large cluster's node or app, or the nodes of a group, cannot be loaded, the panel says so with "Try again"; when there are more than 500 of them, it says that these are the first 500.

**The address holds the view:** `?by=app&ns=shop&problems=1&pick=app:apps/Deployment/shop/web`. Node, workload, incident and finding pages have "Show on the map", which links to that part. `system=0` and `connections=1` hold the other two checkboxes. A change of these replaces the entry in the browser's history, so Back leaves the page. A workload that the map does not list by itself (a Deployment of an operator, a Job of a CronJob; `workloads` in api.md) picks the app it belongs to. A picked part that has gone says "No longer in the cluster", but only when core would list it: for a part that core has not read yet, could not read, cannot follow or left out, the panel says that instead, and of a pod or Job it says that it "has finished or was deleted", because the map draws only what runs. When the filters hide the picked part, the panel offers "Clear the filters".

**Live.** The page asks core every 5 s while it is visible, and at once after an incident, finding or rollout event. The status line shows the time of the last answer ("Updated 10:52:07 UTC"); while Kubernetes does not answer core it shows since when the picture is out of date instead ("As of 10:52:07 UTC"). An answer that did not change moves nothing. The box under the pointer, or with focus in it, never moves: the rest of the map moves around it. Changes in it wait until the pointer leaves or has rested for 10 s.

**Large clusters.** At level `nodes` a node is one square of 34 px in a box per zone and pool; at level `groups` a box shows the group's counts and opens into its nodes, once they have come. An upgraded node has a tick, a cordoned one a grey outline. By app, an app is one square in the box of its namespace. A list "Needs attention" (20 at most) stands first in the left lane, and the other headings hold only what is picked, found or in the way of the next upgrade. Picking a node opens its pods in the panel. What core left out is said in words ("1,240 more apps: open Workloads"), never silently.

**Keyboard and screen readers.** The map is one tab stop. Arrow keys move between parts, Home and End to the first and last of a box, Enter picks, Escape ends, `+`, `-` and `0` zoom and fit. Every part is a real button whose name says what it is, where and in which state ("Pod of checkout on worker-1: image cannot be pulled"). The lines are hidden from screen readers; "Connected to" carries the same information.

**Zoom and move.** The wheel and a pinch zoom at the pointer, dragging moves, from 30% to 240%. Fit goes from 30% to 120%. The map chooses how many boxes stand side by side, and in how many columns (up to four) the lane stands, so that Fit shows as much as possible; what does not fit continues downwards, never sideways. Below 60% app names hide, and the names of nodes and of the lane grow. The page itself never scrolls sideways.

**Below `md`** there is no canvas: the same parts are a list, problems first, then one expandable row per node or namespace, and one for each heading of the left lane. The details sheet takes the focus and gives it back to the row it came from.

**States.** Loading is a skeleton with four boxes. While core is still reading the cluster a notice says so. Resources core could not list are named in a notice ("Ingresses could not be read, so ways from outside may be missing"), and nothing that depends on them is called wrong or missing: a service says "Pods not read", never "no pods". While core cannot follow the cluster (`behind` in api.md), a notice says since when the map is out of date, and for which kinds of part. The reader can close it, because it covers a corner of the map; the status line keeps saying it ("Pods: as of 10:52:07 UTC."). An error and a stale answer keep the last map with the usual notices. When the filters leave no box, the page says "Nothing here needs attention" only if that is so: with cards left in the lane it points to them, and with something unread it says that parts may be missing. The key ends with "Not drawn: Secrets, volumes, network policies, traffic".

### Workloads (`/workloads`)

A table of core's top-level workloads (`GET /workloads`): the workload (name linking to its page, kind and namespace below), a status `StateLabel` (icon shape and word: Available, Progressing, Degraded, Failed, Complete, Scheduled, Suspended, Scaled down, Unknown), replicas (available of desired) or a Job's counters, pods ready of total, restarts, the first image (without its digest, or with the start of the digest when it has no tag) and "and n more", open findings, open incidents and the creation time. Cards below `md`. Filters: namespace (exact, applied on Enter or blur) and kind, both sent to core and kept in the URL; status, applied to the rows already loaded because core has no status filter (said under the menu). Cursor paging ("Load more workloads", 50 a page). It has loading, empty (no workloads, or none matching the filters), error and stale states. The side-nav entry is built.

### Workload detail (`/workloads/:ns/:kind/:name`)

Built from core's `GET /workloads/{ns}/{kind}/{name}` and the stores around it. A workload the cache does not hold (404: deleted, or not watched; 422 for a kind that is not a workload) shows an info notice "Not in core's cluster cache" and still lists its history. Sections, in order, each a landmark with its own loading, empty and error state:

- **Summary:** kind, namespace, name, status label, owner (linked when it is a workload kind), created, replicas (`1 of 3 available (1 ready, 3 updated)`) or the Job's counters, schedule and last schedule or success, pods ready of total with restarts, the images (container, image in Plex Mono, an "Init container" tag), the selector, and the counts of open findings and incidents (core's, else the page's own).
- **Pods:** the workload's current pods (at most 100): name, a state label (the waiting reason such as `ImagePullBackOff`, else Ready, Pending, Succeeded, Failed or Not ready), phase, restarts and the node (linked). Replaced pods are not listed.
- **Conditions:** type, status, reason, message (two lines with More) and since.
- **Open incidents:** `GET /incidents?state=open&entity_kind=workload&entity=<group>/<Kind>/<ns>/<name>` (the entity column is hidden); a link to the namespace's open incidents when there are more than the page shows.
- **Recent changes:** `GET /changes?namespace=&kind=&name=` over the last 7 days, newest first, `actor=user,unknown` by default and a "Include changes made by controllers" checkbox for `all`. A row shows the time, the summary, the tool (`manager`) and the actor, and expands to the record's fields and redacted diff (`ChangeDetails`). Cards below `md`. `change.recorded` refreshes it.
- **Recent events:** as in "Kubernetes Events" above. The pods core lists, and the ReplicaSets or Jobs their names derive from, are matched exactly; a replaced pod is matched by the `<workload>-` name prefix unless a longer-named sibling workload in the namespace owns the name. The section says so.
- **Findings:** the namespace's findings of the workload's kind (`status=all`, every page) filtered to this name, in the findings table.
- **Risk and log templates:** an info notice "Not available yet": core scores nodes, not workloads, and does not read log templates yet.

### Fixes (`/fixes`, `/fixes/:id`)

The ninth view (ADR-0011; api.md "Fixes"; states and fields in data-formats §11). `/fixes` lists fixes: waiting for a person (a failed undo first), in progress, then history with cursor paging. `/fixes/:id` shows one. Finding and incident pages show a one-line summary of their latest fix that links there, and the button "Find a fix".

**Approval exists only on `/fixes/:id`.** The page reads, top to bottom:

1. Title (the candidate's title), the state, where it comes from (linked), and when the plan expires.
2. The stages Evidence, Model, Checks, Approval, Watching, each with its duration once it has ended.
3. The panel for the current state (table below).
4. The other candidates and what was left out, each with its reason.
5. Evidence sent to the model, the checks, the exact patch (copyable), and the history from `timeline`.

**The approval panel** (`awaiting_approval`) shows the computed change first and the model's words second, because an explanation can hold a wrong detail while the pick is right:

| Line | Content |
|---|---|
| Lead | "Nothing has changed yet. If you approve, KubePulse changes one object." |
| Object | Kind, name, namespace and cluster name |
| Change | Each `diff` entry: path, the old value with `−`, the new value with `+`. A hidden value reads "hidden: KubePulse does not store it" |
| Effect | "Restarts the pods of this workload" when `restarts_pods`, and `effect.detail` |
| Works when | `works_when`, held for `hold_s`, decided within `wait_s` |
| If it does not | "KubePulse puts the old values back by itself", with `undo_summary` |
| Warnings | Every `borderline` flag, and "Cannot tell" with the reason when `effect.result` is `unknown` |
| Why | `choice.explanation` as plain text with the tag "AI", its citations with title and source, the model's name and "runs in your cluster" when `/about` says so. With `by: rules`: "Chosen by fixed rules, because the model gave no answer" and the reason. With "none": "The model found no action that fits", and nothing is preselected |
| Another fix | The other candidates as a radio group. One that cannot be approved is disabled and says why |
| Your name | Required, at most 80 characters, "stored as you type it, not verified" |

Guards against an accidental approval:

- The button reads "Approve and change ‹Kind› ‹name›". It is inactive until the box "I have read this change to ‹Kind› ‹name› in ‹namespace›" is ticked and a name is given, and for one second after the panel appears or its content changes.
- Focus is never placed on it. Opening the page focuses the title; when the state arrives live, focus stays where it is and a polite message announces it. The button is not a submit button and has no shortcut, so Enter works only when the button itself has focus. Tab order: the choice, the name, the box, Decline, Approve.
- A double click sends one request, and the request carries the `plan_hash` that is on the screen. When the plan or the choice changes, the tick clears and the panel says what changed. 409 `plan-changed` shows the new plan and never repeats the request.
- The panel never animates, and nothing above it changes height, so it cannot move under the pointer.
- Decline is always active, the same size, and takes an optional reason.

**What each state shows** (every time stamp is absolute, with the age beside it):

| State | Panel |
|---|---|
| `planning`, `choosing`, `checking` | The active stage, the elapsed time, "usually about 3 min" from `typical_choice_seconds`, Cancel, and "You can leave this page. Fixes shows a number when it is ready." |
| `awaiting_approval` | The approval panel |
| `applying` | "Changing ‹Kind› ‹name›", approved by and at |
| `verifying` | One row per signal: label, source, before, target, now, `StateLabel`; the time by which it is decided; "Undo now" |
| `partly_works` | "Partly works" with the signals, "Keep this change" and "Undo" |
| `undoing` | "Putting the old values back", and why |
| `fixed` | "Worked", by which signals and when, or "Kept by ‹name›" |
| `undone` | "Undone: the old values are back", and why. The incident or finding stays open |
| `undo_failed` | See below |
| `superseded` | "Someone else changed the same field", who and when. Their change stays |
| `no_action` | "No fix to offer", what was left out and why, and the candidates that are advice only |
| `refused`, `failed` | "Nothing was changed", with `error` and "Try again" |
| `rejected`, `expired` | "Declined" or "Expired": nothing was changed, with "Ask again" |

- **"No fix to offer" is the program's answer, "Declined" a person's.** The two never share a word.
- **A failed undo** raises an error `Banner` on every page until a person confirms it. It leads to the fix, whose page says which values are live now (`remaining`), why the undo failed, and the command to run. The banner follows the stored state, not the event, so a tab opened later shows it too.
- **When the fixer does not answer** (`fixer.ready` is false while fixing is on), the page of a fix that has not ended says so: a plan is not checked, a change is not made, and nothing is undone until it runs again.
- **When fixing is not possible,** the page stays readable and only the controls that approve are replaced by the reason (Decline stays): off in the chart (which value to set), paused (who, when, Resume), a failed undo that waits for confirmation, a read-only dashboard, not signed in, or not approvable (core's reason). "Copy patch" stays, and "Open a pull request" where that mode is on.
- **The fixing indicator** in the header: "Fixing on" with the number waiting (icon only below `md`), or "Fixing paused". Its menu says since when and by whom, and has "Pause fixing": one click, no dialog. Resuming goes through a dialog that says what it allows and focuses Cancel. A pause stops new approvals at once; a change that is being watched is still judged and, if needed, undone.
- Below `md` the approval panel stacks label above value; the buttons are full width, Decline first.

### Settings (`/settings`)

Four sections: System health, Settings, Appearance and About.

- **System health.** Core's `/readyz` checks, re-read every 10 seconds (a 503 body is a result, not an error), read through the generated `ReadinessChecks` types. A verdict notice leads: error when core says it is not ready (naming the failing checks), warning when it is ready but a check is degraded (these never take core out of service), success otherwise. One card per check (two columns from `md`): the title, a `StateLabel` (icon, word and colour), one plain line, an explanation when the check is not healthy (what it affects and what to look at), and its key numbers as a list. Informers, store and a stopped loop are failures; the metrics store, a failing loop, the detectors (skipped windows, errors, left-out features), incident detection and the Events store are warnings, because core stays ready; a standby leader is healthy. Below the cards: the detector costs as a table (cards below `md`), the feature queries that failed in the last window when there are any, and the raw answer behind a disclosure. A check core leaves out reads "Not reported". A failed refresh keeps the last cards under the stale notice.
- **Settings** (editable; `GET` and `PUT /settings`, api.md "Settings").
  - **Fields** are grouped (Incident analysis, AI provider, Evidence and redaction, Job limits, Approved fixes, Runtime detection, Incident timers). Each is a card on `$layer-01` whose control comes from the key's `value_schema`: an enum is a select, a number a number input with its minimum and maximum (a nullable one may be left empty), a boolean a `Checkbox` (never a `Toggle`), a list of enum values a checkbox group, and anything else (the detector list) JSON text with a parse check. Under the control: what it does, the key in Plex Mono, "Applies live" or "Applies on restart", where the value comes from ("Chart or config file" or "Runtime override" with its author and time and the config value) and a "Restart pending" `StateLabel` when a restart key's stored value is not yet in effect.
  - **Editing** is batched. "Review n changes" opens the review step: the keys that will change with old and new values, restart keys flagged "Applies on restart" with the restart command, then "Save n changes" (one `PUT {set, reset}`) or "Back to editing". Controls are off while reviewing or saving. A value outside its bounds is flagged at its field and blocks the review; "Discard changes" drops every edit.
  - **Reset** per field: "Reset to config value" (shown when an override is stored) queues `reset`; the field says it will go back to the config value, with "Keep the override" to undo.
  - **Refusals** are shown per field: 422 `invalid-settings` `errors[{key, message}]` and 400 `setting-not-writable` `keys` under their keys, with a summary notice; a key with no field is listed under it. Editing a field clears its message. 403 `writes-disabled` turns the write gate on (below); 401 opens the sign-in dialog.
  - **Redaction masks** can only grow: the chart's masks are shown checked and locked ("Set by the chart: locked") with a note that removing one needs a chart change.
  - **The AI endpoint and API key are never editable** (core exposes no such key): the note under the form points to About, where they are shown read-only.
  - **Pending restart** and **rejected overrides** (`rejected[]`, with a button to remove the stored override) get their own warning notices; the restart command is a copyable snippet.
  - **Live updates:** SSE `settings.changed` refreshes the view and About, and raises an info toast "Settings changed" for another operator's change (not for this tab's own save). A successful save shows a success toast and a notice.
  - The configuration in effect (secrets as names only) is behind "Show the configuration in effect".
  - **Write gate:** when `writes_enabled` is false (auth mode `none`) or a write was refused, every control is disabled, the review button is absent, and "Changing settings" shows the token-mode install command. Otherwise it offers "Sign in with the token" until the user is signed in.
- **Appearance.** The theme (Dark, Light, System) as a radio group, and a link to the audit log.
- **About** (`GET /about`): core version and short commit, Kubernetes version, cluster name, auth mode with "Writes allowed" or "Read-only", the findings store, leader or standby and start time, remediation mode in words, the Explain-with-AI mode, the AI provider and model, the endpoint (scheme, host and port, tagged "Stays in the cluster" or "Outside the cluster"), the API key as the Secret's name, the file path and whether it is mounted (the key itself is never returned), the redaction masks, and incident detection. Nothing here is editable; `writes_enabled` also feeds the write gate.

### Node detail probes

Besides probe success and latency, the Metrics section draws **Probe failure rate** (`probe_failure_rate:<probe>`, the four probes as four series) and, under a "Failure reasons for" probe menu, **Failure reasons** (timeout, DNS error, connection refused, HTTP status) and **Other failures** (`probe_failure_rate:<probe>:<reason>`), split in two so no chart has more than four series. The rollout feature picker groups the catalogue: Probe success, Probe failure rate, Probe failure reasons, Probe latency, Node resources.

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
  - actions as ghost or tertiary blue buttons. Carbon's toast and inline notifications take no interactive content, so a toast or banner with an action renders Carbon's `ActionableNotification` (toast or inline form) instead. It keeps the role of its kind (not `alertdialog`), never takes focus when it appears, and does not close on Escape
- **Shape:** square corners. Padding `spacing-05`; gap `spacing-04` between icon and text.
- **Toasts:**
  - top right, below the header, stacked with `spacing-03`, at most 3 visible (1 below `md`), oldest first, the rest behind "2 more"; they keep Carbon's overlay elevation
  - info and success dismiss themselves after 6 s, pausing while the pointer is over the stack or focus is in it, so nothing moves under the reader's hand
  - warning and error stay until dismissed
- **Banner:** spans the content width at the top of the page body, and can't be dismissed while its condition holds.
- **Notification panel:**
  - Carbon `HeaderPanel` with SSE events from this session plus the last 24 h of `/api/v1/timeline` items (finding, incident, detection at investigate or above, remediation), grouped by UTC day. What an event and the timeline both report is listed once. The panel reads up to five pages of the timeline until it has 20 entries to show, because low-risk detections, which it leaves out, can fill the first ones; when more is left, it says so beside the link to the timeline
  - items separated by spacing, not divider lines; hover uses `$layer-hover-01`; each item links to its page
  - an unread dot in `--kp-accent` on the bell and on each new item; filters by kind and severity
  - not a modal: Escape, a click elsewhere, focus that moves on or a followed link closes it. Opening it clears the toasts, and none is raised while it is open
- **Screen readers:** info and success use `role="status"`; warnings and errors use `role="alert"`.

### What raises what

| SSE event | Condition | Kind | Surface |
|---|---|---|---|
| `finding.created` | critical or high | error or warning | Toast + panel. All that arrive within 3 s of each other share one, "5 new critical or high findings" with "View findings"; when their assessment ends in that time, its toast says so instead ("New: 2 critical, 3 high.") and takes their kind |
| `finding.created` | medium, low or info | info | Panel |
| `finding.resolved` | any | info | Panel |
| `assessment.updated` | phase `Completed` or `Failed` | info or error | Toast with "View findings" (none on Upgrade readiness, which updates in place) + panel |
| `recommendation.changed` | to `pause` | error | Banner on that rollout's page, toast elsewhere, panel |
| `recommendation.changed` | to `investigate` | warning | Toast + panel |
| `recommendation.changed` | to `continue` | info | Panel |
| `detection.created` | risk ≥ `investigate` | warning | Panel |
| `detection.created` | `late: true` (data-formats §5 "Late windows"); every late event arriving within 3 s of the previous one joins one group | info | One toast per group with "View detections", for example "6 detections for 10:52–10:57 UTC arrived late" (the metrics store was unreachable; they stay at their own times) |
| `remediation.updated` | `completed` with `valid: true` | info | Toast with "View suggestion" (none on that finding's page, which updates in place) + panel |
| `remediation.updated` | `completed` with `valid: false`, or `failed` | warning | The same. The event does not say whether a patch is flagged unsafe; the finding's page does |
| `remediation.updated` | `queued`, `running`, or a pull request changed (`pull_request_state` is set) | none | The finding's page updates in place |
| `agent.silent` / `agent.recovered` | any | warning / info | Panel; overview tile |
| `incident.opened` | high or critical | error | Toast with "View incident" (none on that incident's page) + panel; overview tile |
| `incident.opened` | medium | warning | Toast with "View incident" (none on that incident's page) + panel; overview tile |
| `incident.opened` | low | warning | Panel; overview tile |
| `incident.resolved` | any | info | Panel |
| `analysis.updated` | `completed` with outcome `ok` or `insufficient_context` | info | Toast with "View analysis" (none on that incident's page, which updates in place) + panel |
| `analysis.updated` | `completed` with outcome `rejected`, or `failed` | warning | Toast with "View analysis" (none on that incident's page) + panel |
| `analysis.updated` | `queued` or `running` | none | The incident page updates in place; no notification |
| `settings.changed` | another operator changed a runtime setting (none for this tab's own save, which has its own "Settings saved" toast) | info | Toast with "View settings" (none on Settings, which refreshes in place) + panel |
| `fix.updated` | `awaiting_approval` | info | Toast with "Review fix" (none on that fix's page) + panel; the badge on Fixes |
| `fix.updated` | `fixed`, `undone`, `partly_works`, `superseded` | info, warning, warning, info | Toast with "View fix" (none on that fix's page) + panel |
| `fix.updated` | `undo_failed` | error | Banner on every page until acknowledged + panel |
| `fix.updated` | any other state | none | The fix page updates in place |
| `change.recorded` | any | none | Timeline and workload pages update live; no notification |
| Stream disconnected for over 10 s | | warning | Header live indicator; inline notice on live views |
| none (`behind` of `GET /overview`) | Kubernetes does not answer core, or core cannot follow a part of the cluster | warning | Banner on every page while it lasts: "Kubernetes does not answer", since when, and that the dashboard shows the cluster as it was then. It stands right below the header, over the whole width. The cluster map has its own notice instead |

## Charts

- **Library:** Carbon Charts. Set `theme` to the active Carbon theme, and map series to palette slots through `color.scale`. Turn on the toolbar's CSV and PNG export.
- **Cohort chart:** upgraded in slot 1, solid; pending in the context colour, dashed where the library supports it, otherwise labelled directly. Rollout steps are vertical context-coloured lines with labels, and the active step uses `--kp-accent`. At most 16 step lines (the newest, the active one always kept); a text note under the chart names how many are marked and the current step.
- **Risk over time:** slot 1 area. The `investigate` and `pause` thresholds are labelled horizontal context lines, not coloured bands.
- **Forecast intervals:** `--kp-band`.
- **No data:** show a Carbon empty-state message, never an empty axis.
- **Detection markers:** a detection is drawn on the chart whose catalogue feature equals a contributing signal's `series_feature` (never for `null`), as a vertical line coloured by risk band (low, investigate, high; `riskColors` in `palette.ts`, warm hues, 3:1 contrast tested) and labelled with detector, band and risk; the tooltip carries the explanation, and a text note repeats the count and the highest risk. Risk bands: 0.3 to 0.6 low, 0.6 to 0.8 investigate, 0.8 and above high. Markers are memoized with the series data and never rebuilt on clock ticks.

## Sign-in (auth mode `token`)

**Decision (2026-12-16, the user's choice):** the dashboard token persists across page refreshes and browser restarts, so it is kept in memory and in `localStorage` (wrapped in try/catch). This replaces the earlier rule "memory only".

- **Dialog:** a header action opens a modal with a masked token field and a "Keep me signed in on this browser" checkbox, checked by default. Unchecked, the token stays in memory for this page only and nothing is written to storage.
- **Sending:** `Authorization: Bearer` on every API call and on the SSE fetch; never in a URL, never logged.
- **Clearing:** the stored token is removed on Sign out, on any 401 from the API or the SSE fetch (a stale or rotated token), and when the user signs in with a different token. Signing out (or removing the stored token) in one tab signs out the other tabs too, through the `storage` event; a different token stored by another tab replaces this tab's.
- **Risk:** any script running on core's origin can read `localStorage`, so an XSS bug would expose the token.
- **Mitigations:** the strict CSP (`script-src 'self'`, no inline scripts, `connect-src 'self'`); no third-party origins or scripts; the token is a dashboard bearer token only, never a cluster credential; clearing on 401 and sign-out. A leaked token is rotated by the operator in the chart values.

## Type

Carbon productive type tokens. Ids, YAML and metric names use `code-01` / `code-02` in Plex Mono.

## Motion

Motion shows what changed and where it went. It never delays data and never decorates. Durations and curves are Carbon's motion tokens, always the productive curves, except for the verdict of a fix (expressive). There is no animation library: CSS transitions and animations, and the browser's own Web Animations. React Router's view transitions are not used: it replays them on back and forward, and while one runs the page is a picture that takes no clicks.

| Where | Behaviour | Duration |
|---|---|---|
| Page change | The new page takes the old one's place at once and fades in, in the content region only; header and nav stay still. Back and forward do not animate | `$duration-moderate-01` (150 ms) |
| Loading | A skeleton with the layout of the page it stands for, shown only after 150 ms; the content fades in. A page keeps its real title while it loads when the link already knew it. Everything is asked for at once, and a section appears when the one above it has its content or its error, so nothing moves down while it is read | `$duration-moderate-01` |
| Live rows | Up to five new rows fade in with a `--kp-accent-subtle` tint, removed rows fade out, neighbours slide. While the reader has scrolled into the list, or points at it or has focus in it, new rows wait behind a button "3 new incidents" | `$duration-fast-02` (110 ms), the tint `$duration-slow-02` (700 ms) |
| Numbers, badges, states | The new value shows at once and its tint fades. Nothing counts up | `$duration-slow-02` |
| Charts | The library's animation stays off; the first drawing fades in once | `$duration-moderate-01` |
| Nav, panels, drawers, modals | Slide and fade with `transform` and `opacity`, in and out | `$duration-moderate-02` (240 ms) |
| Map: other view or filter | Each square glides from its old place to its new one, then the lines fade in. With more than 300 squares in view, the new arrangement fades in as one | `$duration-slow-01` (400 ms) |
| Map: live change | A new pod fades in, one that left fades out, its neighbours glide; when more than 300 parts would move, they stand in their new place at once. Zoom buttons and Fit glide too; wheel, pinch and drag follow the hand directly | `$duration-moderate-02` (240 ms) |
| Toasts | Slide in, fade out, neighbours slide. More than three collapse into "2 more", which opens the panel | `$duration-moderate-02` |
| Long jobs | The text of the stage cross-fades when the stage changes; only the active stage's spinner loops | `$duration-fast-02` |
| Verdict of a fix | "Worked" and "Undone" fade in once. "Undo failed" appears at once | `$duration-slow-01` (400 ms) |

- **Never animated:** what is under the pointer or has focus, the approval panel, errors, clock ticks, a poll that returned the same data, hidden tabs, and layout properties (`width`, `height`, `margin`, `top`), except a small disclosure the reader opened.
- **Long jobs** (a suggestion, an explanation, a fix being planned) show the stage, the elapsed time, the usual time when core reports one, and that the reader may leave. When one ends elsewhere, a toast says so.
- **Reduced motion** (`prefers-reduced-motion: reduce`): the same content in the same order, without movement and without fades. A global rule covers Carbon's components too. It sets 0.01 ms instead of none, so that end events still fire, and adds no transition to a part that has none of its own.
- **Budget** (to be measured in the browser tests, on demo data with a 4x CPU slowdown): 95% of frames within 16.7 ms, no animation task over 50 ms, layout shift at most 0.1.

## Moving between pages

- A followed link opens at the top of its page and moves focus to the title; back and forward return to the old position. A link to a section scrolls to it and focuses its heading.
- A load error offers "Try again". When the file of a page cannot be loaded, the page asks core whether it answers: if it does, core was upgraded and the file is gone, so the page says "KubePulse was updated" and offers "Reload"; if it does not, the page says "KubePulse does not answer" and offers "Try again".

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
| Visual regressions | Playwright screenshots of every route, dark and light, at 360, 768, 1280 and 1920 px, against the mocked API; reviewed on change. `pnpm dev:mock` serves the same demo data for manual checks |
| No sideways scroll | The Playwright screenshot run (Phase 4) fails a route whose page is wider than a 360 px viewport; until then the manual screenshot check reports it. Unit tests cover the shell modes and the table card layout by stubbing `matchMedia` widths |
| Approval guards | Unit tests: never focused by the app, Enter elsewhere sends nothing, the tick clears on a new plan, the one-second guard, one request per double click, the hash sent is the hash shown, no approval on any other route or while fixing is off or paused |
| Checkmarks are honest | A unit test over every combination of check results: a checkmark appears only when all ran and passed |
| The map never guesses | Unit tests of its model: every pod state has a word and a shape, lines are drawn only for problems and the picked part unless asked for, and a part without a stored incident or finding shows no cause |
| Motion lives in one place | A unit test reads the sources: `transition`, `animation` and `@keyframes` appear only in `ui/src/motion/` and `ui/src/theme/` |
| Reduced motion | Unit tests with `matchMedia` answering "reduce": no page transition and no scripted animation runs. Playwright reads computed styles |
| Bundle size | The shell and the overview are the main script; every other view is a file of its own, fetched in the background once the first page is up. `scripts/check-dist.mjs` fails the build above 200 kB for the main script, 70 kB for the main CSS, 25 kB for the fixes chunk or 30 kB for the map chunk (gzip). `theme/carbon.scss` loads the styles of the Carbon components we use, not all of Carbon; a test fails when one is missing or out of order |
| Mock API never shipped | `src/mock/` and `src/test/` are dev and test only: ESLint blocks imports of them from app code, and `scripts/check-dist.mjs` fails the build if the mock's sentinel or fixture data reaches `dist/` |
| Reference page | A dev-only `/__design` route shows tokens, the palette, status labels and every notification surface in both themes |
