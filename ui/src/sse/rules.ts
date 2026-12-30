/**
 * Which SSE events raise which notification (docs/specs/ui-design.md, "What raises what"). The
 * `recommendation.changed` rows are in place, with the rollout monitor:
 *
 * | to            | kind    | surface                                                    |
 * |---------------|---------|------------------------------------------------------------|
 * | `pause`       | error   | toast (none on that rollout's page: it shows a banner) + panel |
 * | `investigate` | warning | toast + panel                                              |
 * | `continue`    | info    | panel                                                      |
 *
 * The `incident.*` rows, with the incidents view:
 *
 * | event               | severity        | kind    | surface                                                     |
 * |---------------------|-----------------|---------|-------------------------------------------------------------|
 * | `incident.opened`   | critical, high  | error   | toast with "View incident" (none on that incident's page) + panel |
 * | `incident.opened`   | medium          | warning | toast with "View incident" (none on that incident's page) + panel |
 * | `incident.opened`   | low             | warning | panel                                                       |
 * | `incident.resolved` | any             | info    | panel                                                       |
 *
 * `incident.updated` raises nothing. The `analysis.updated` rows, with Explain with AI:
 *
 * | state       | outcome                          | kind    | surface                                                     |
 * |-------------|----------------------------------|---------|-------------------------------------------------------------|
 * | `completed` | `ok`, `insufficient_context`     | info    | toast with "View analysis" (none on that incident's page) + panel |
 * | `completed` | `rejected`                       | warning | toast with "View analysis" (none on that incident's page) + panel |
 * | `failed`    |                                  | warning | toast with "View analysis" (none on that incident's page) + panel |
 * | `queued`, `running` |                          | none    | the incident page updates in place                          |
 *
 * The `settings.changed` row, with the editable settings:
 *
 * | event              | kind | surface                                                        |
 * |--------------------|------|----------------------------------------------------------------|
 * | `settings.changed` | info | toast with "View settings" (none on /settings, none for this tab's own write) + panel |
 *
 * The `assessment.updated` and `remediation.updated` rows, for work a person started and may have
 * walked away from:
 *
 * | event                 | condition                          | kind    | surface                                          |
 * |-----------------------|------------------------------------|---------|--------------------------------------------------|
 * | `assessment.updated`  | `Completed`                        | info    | toast with "View findings" (none on /readiness) + panel |
 * | `assessment.updated`  | `Failed`                           | error   | the same                                         |
 * | `remediation.updated` | `completed`, valid                 | info    | toast with "View suggestion" (none on that finding's page) + panel |
 * | `remediation.updated` | `completed`, not valid; `failed`   | warning | the same                                         |
 *
 * The `fix.updated` rows, once for each new state (fixNews.ts):
 *
 * | state                   | kind    | surface                                                     |
 * |-------------------------|---------|-------------------------------------------------------------|
 * | `awaiting_approval`     | info    | toast with "Review fix" (none on that fix's page) + panel   |
 * | `fixed`, `superseded`   | info    | toast with "View fix" (none on that fix's page) + panel     |
 * | `undone`, `partly_works` | warning | the same                                                   |
 * | `undo_failed`           | error   | panel; a banner on every page follows the stored state      |
 * | any other               | none    | the fix's page updates in place                             |
 *
 * The rows that go to the panel alone:
 *
 * | event                              | condition                   | kind    |
 * |------------------------------------|-----------------------------|---------|
 * | `finding.created`                  | medium, low, info           | info    |
 * | `finding.resolved`                 | any                         | info    |
 * | `detection.created`                | not late, risk 0.6 or above | warning |
 * | `agent.silent` / `agent.recovered` | any                         | warning / info |
 *
 * New critical and high findings arrive in a burst and share one toast (newFindings.ts), and so do
 * late detections (lateDetections.ts). Event data is untrusted input, read defensively.
 */
import type { NotifyInput } from '../components/feedback';
import { SEVERITIES } from '../components/status/severity';
import { formatRisk, INVESTIGATE_RISK, RISK_BAND_LABEL, riskBand } from '../lib/risk';
import { assessmentHref, findingHref, fixHref, incidentHref, nodeHref, rolloutHref } from '../lib/links';
import { objectKeyLabel } from '../lib/objects';
import { formatDuration, formatTimestamp } from '../lib/format';
import { isOwnSettingsWrite } from './ownWrites';
import { entityPhrase, EXPLAIN_ANCHOR, INCIDENT_TYPE_LABEL, isIncidentSeverity, isIncidentType } from '../views/incidents/incidentModel';
import type { StreamEvent } from './stream';

type Action = 'continue' | 'investigate' | 'pause';

const ACTION_LABEL: Readonly<Record<Action, string>> = {
  continue: 'Continue',
  investigate: 'Investigate',
  pause: 'Pause rollout',
};

function record(data: unknown): Record<string, unknown> {
  return typeof data === 'object' && data !== null ? (data as Record<string, unknown>) : {};
}

function asAction(value: unknown): Action | null {
  return value === 'continue' || value === 'investigate' || value === 'pause' ? value : null;
}

function recommendationChanged(data: unknown): NotifyInput | null {
  const d = record(data);
  const action = asAction(d.action);
  if (!action) return null;
  const id = typeof d.rollout_id === 'string' && d.rollout_id !== '' ? d.rollout_id : null;
  const previous = asAction(d.previous);
  const risk = typeof d.risk === 'number' && Number.isFinite(d.risk) ? `Risk ${formatRisk(d.risk)}` : null;
  const was = previous ? `was ${ACTION_LABEL[previous]}` : null;
  const facts = [risk, was].filter(Boolean).join(', ');
  const link = id ? { to: rolloutHref(id), label: 'Open rollout monitor' } : undefined;
  const about = { topic: 'rollout' } as const;

  switch (action) {
    case 'pause':
      return {
        about,
        kind: 'error',
        surface: 'toast',
        title: 'Rollout: pause recommended',
        body: `${facts ? `${facts}. ` : ''}KubePulse never pauses a rollout itself: pause it with your upgrade tool and look at the reasons.`,
        link,
        quietOn: id ? rolloutHref(id) : undefined,
      };
    case 'investigate':
      return {
        about,
        kind: 'warning',
        surface: 'toast',
        title: 'Rollout: investigate',
        body: `${facts ? `${facts}. ` : ''}Upgraded nodes behave unlike the rest; check the reasons before the next step.`,
        link,
      };
    case 'continue':
      return {
        about,
        kind: 'info',
        surface: 'panel',
        title: 'Rollout: continue',
        body: facts ? `${facts}.` : undefined,
        link,
      };
  }
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

/** `Image pull failure on Deployment shop/web`; null when the event names neither type nor entity. */
function incidentSubject(d: Record<string, unknown>): string | null {
  const kind = d.entity_kind === 'workload' || d.entity_kind === 'node' || d.entity_kind === 'cluster' ? d.entity_kind : null;
  const key = text(d.entity);
  const what = isIncidentType(d.type) ? INCIDENT_TYPE_LABEL[d.type] : null;
  if (kind && key) return `${what ?? 'Incident'} on ${entityPhrase({ kind, key })}`;
  return what;
}

function incidentOpened(data: unknown): NotifyInput {
  const d = record(data);
  const id = text(d.id);
  const severity = isIncidentSeverity(d.severity) ? d.severity : null;
  const reopened = d.reopened === true;
  const href = id ? incidentHref(id) : undefined;
  const opened = formatTimestamp(text(d.opened_at));
  const toast = severity === 'critical' || severity === 'high' || severity === 'medium';
  const level = severity ? `${severity.charAt(0).toUpperCase()}${severity.slice(1)} incident` : 'Incident';
  const head = reopened ? `${level} re-opened` : severity ? level : 'Incident opened';
  const subject = incidentSubject(d);
  return {
    kind: severity === 'critical' || severity === 'high' ? 'error' : 'warning',
    surface: toast ? 'toast' : 'panel',
    title: subject ? `${head}: ${subject}` : head,
    body: reopened
      ? 'It had resolved, and its signals came back. The incident page names the likely cause and the changes made just before.'
      : `${opened ? `Opened ${opened}. ` : ''}The incident page names the likely cause and the changes made just before.`,
    link: href ? { to: href, label: 'View incident' } : undefined,
    quietOn: href,
    about: { topic: 'incident', id: id ?? undefined },
  };
}

function incidentResolved(data: unknown): NotifyInput {
  const d = record(data);
  const id = text(d.id);
  const resolved = formatTimestamp(text(d.resolved_at));
  const subject = incidentSubject(d);
  return {
    kind: 'info',
    surface: 'panel',
    title: subject ? `Incident resolved: ${subject}` : 'Incident resolved',
    body: resolved ? `Resolved ${resolved}.` : undefined,
    link: id ? { to: incidentHref(id), label: 'View incident' } : undefined,
    about: { topic: 'incident', id: id ?? undefined },
  };
}

const ANALYSIS_TEXT = {
  ok: {
    kind: 'info',
    title: 'Incident explanation ready',
    body: 'The model named a probable cause with its evidence, and KubePulse checked every suggested action. It is advice only: nothing was changed.',
  },
  insufficient_context: {
    kind: 'info',
    title: 'Incident explanation: not enough evidence',
    body: 'The model said the evidence sent to it does not support an explanation. The incident page says what the evidence pack lacked.',
  },
  rejected: {
    kind: 'warning',
    title: 'Incident explanation rejected',
    body: "The model's answer failed KubePulse's checks, so no explanation is shown. The incident page lists the checks.",
  },
  failed: {
    kind: 'warning',
    title: 'Incident explanation failed',
    body: 'No usable answer came back from the provider. The incident page shows why.',
  },
} as const;

/** A finished incident analysis job: a toast with a link to it, quiet on its own incident's page. */
function analysisUpdated(data: unknown): NotifyInput | null {
  const d = record(data);
  let key: keyof typeof ANALYSIS_TEXT;
  if (d.state === 'failed') key = 'failed';
  else if (d.state !== 'completed') return null;
  else if (d.outcome === 'ok' || d.outcome === 'insufficient_context' || d.outcome === 'rejected') key = d.outcome;
  else return null;
  const incident = text(d.incident_id);
  const { kind, title, body } = ANALYSIS_TEXT[key];
  return {
    kind,
    surface: 'toast',
    title,
    body,
    link: incident ? { to: incidentHref(incident, EXPLAIN_ANCHOR), label: 'View analysis' } : undefined,
    quietOn: incident ? incidentHref(incident) : undefined,
    about: { topic: 'suggestion' },
  };
}

/** `3 findings: 1 critical, 2 high.` from an assessment's severity counts; null unless every count is there. */
function findingsSentence(summary: unknown): string | null {
  const counts = record(summary);
  const parts: string[] = [];
  let total = 0;
  for (const severity of SEVERITIES) {
    const n = counts[severity];
    if (typeof n !== 'number' || !Number.isInteger(n) || n < 0) return null;
    total += n;
    if (n > 0) parts.push(`${n} ${severity}`);
  }
  if (total === 0) return 'No findings. The readiness page says what the assessment covered.';
  return `${total} ${total === 1 ? 'finding' : 'findings'}: ${parts.join(', ')}.`;
}

/** An assessment ended: a toast with a link to its findings, quiet on the readiness page. */
function assessmentUpdated(data: unknown): NotifyInput | null {
  const d = record(data);
  const id = text(d.id);
  const link = id ? { to: assessmentHref(id), label: 'View findings' } : undefined;
  if (d.phase === 'Completed') {
    return {
      kind: 'info',
      surface: 'toast',
      title: 'Upgrade assessment finished',
      body: findingsSentence(d.summary) ?? undefined,
      link,
      quietOn: '/readiness',
      about: { topic: 'finding' },
    };
  }
  if (d.phase === 'Failed') {
    const reason = text(d.reason);
    return {
      kind: 'error',
      surface: 'toast',
      title: 'Upgrade assessment failed',
      body: `${reason ? `Core's reason: ${reason}. ` : ''}The readiness page has the details.`,
      link: link ? { ...link, label: 'View assessment' } : undefined,
      quietOn: '/readiness',
      about: { topic: 'finding' },
    };
  }
  return null;
}

/**
 * A suggestion job ended: a toast with a link to it, quiet on its own finding's page. The event says
 * `valid`, not why: the finding's page has the checks and any unsafe flag. Pull-request changes
 * arrive as the same event and raise nothing.
 */
function remediationUpdated(data: unknown): NotifyInput | null {
  const d = record(data);
  if (text(d.pull_request_state)) return null;
  const finding = text(d.finding_id);
  const link = finding ? { to: `${findingHref(finding)}#suggestions`, label: 'View suggestion' } : undefined;
  const quietOn = finding ? findingHref(finding) : undefined;
  const about = { topic: 'suggestion', id: text(d.id) ?? undefined } as const;
  if (d.state === 'failed') {
    return {
      about,
      kind: 'warning',
      surface: 'toast',
      title: 'Suggested fix failed',
      body: 'No usable answer came back from the model. The finding page shows why.',
      link,
      quietOn,
    };
  }
  if (d.state !== 'completed') return null;
  return d.valid === true
    ? {
        about,
        kind: 'info',
        surface: 'toast',
        title: 'Suggested fix ready to review',
        body: 'The finding page says which checks ran. It is advice only: nothing was changed.',
        link,
        quietOn,
      }
    : {
        about,
        kind: 'warning',
        surface: 'toast',
        title: 'No usable fix suggested',
        body: 'The model proposed no patch, or its patch failed a check. The finding page says which.',
        link,
        quietOn,
      };
}

const FIX_TEXT = {
  awaiting_approval: { kind: 'info', title: 'A fix waits for your approval', body: 'Nothing has changed yet.' },
  fixed: { kind: 'info', title: 'A fix worked', body: 'The change stays.' },
  superseded: { kind: 'info', title: 'Someone else changed what a fix had changed', body: 'Their change stays.' },
  undone: { kind: 'warning', title: 'A fix was undone', body: 'The old values are back, and the problem is still open.' },
  partly_works: { kind: 'warning', title: 'A fix works only partly', body: 'Keep the change, or undo it.' },
  undo_failed: { kind: 'error', title: 'The undo of a fix failed', body: 'The change may still be there. The page of the fix says what to do.' },
} as const;

/** A fix came into a state that a person should know about. */
function fixUpdated(data: unknown): NotifyInput | null {
  const d = record(data);
  const id = text(d.id);
  if (!id || typeof d.state !== 'string' || !Object.hasOwn(FIX_TEXT, d.state)) return null;
  const words = FIX_TEXT[d.state as keyof typeof FIX_TEXT];
  return {
    ...words,
    surface: d.state === 'undo_failed' ? 'panel' : 'toast',
    link: { to: fixHref(id), label: d.state === 'awaiting_approval' ? 'Review fix' : 'View fix' },
    quietOn: fixHref(id),
    about: { topic: 'fix', id },
  };
}

/** Someone else changed runtime settings: a toast that links to Settings, quiet there (the page refreshes in place). */
function settingsChanged(data: unknown): NotifyInput | null {
  // The event also follows this tab's own PUT; that one has its own success toast.
  if (isOwnSettingsWrite()) return null;
  const d = record(data);
  const keys = Array.isArray(d.keys) ? d.keys.filter((k): k is string => typeof k === 'string') : [];
  const pending = Array.isArray(d.pending_restart) ? d.pending_restart.length : 0;
  const what = keys.length === 0 ? 'A setting' : keys.length === 1 ? keys[0] : `${keys.length} settings`;
  return {
    kind: 'info',
    surface: 'toast',
    title: 'Settings changed',
    body: `${what} ${keys.length > 1 ? 'were' : 'was'} changed by someone else.${pending > 0 ? ` ${pending} ${pending === 1 ? 'setting is' : 'settings are'} waiting for a core restart.` : ''}`,
    link: { to: '/settings#configuration', label: 'View settings' },
    quietOn: '/settings',
  };
}

/** A new medium, low or info finding. Critical and high ones are grouped before they get here (newFindings.ts). */
function findingCreated(data: unknown): NotifyInput | null {
  const d = record(data);
  if (d.severity !== 'medium' && d.severity !== 'low' && d.severity !== 'info') return null;
  const id = text(d.id);
  const object = text(d.object);
  const kb = text(d.kb_id);
  return {
    kind: 'info',
    surface: 'panel',
    title: `New ${d.severity} finding${object ? ` on ${objectKeyLabel(object)}` : ''}`,
    body: kb ? `Knowledge base entry ${kb}.` : undefined,
    link: id ? { to: findingHref(id), label: 'View finding' } : undefined,
    about: { topic: 'finding', id: id ?? undefined },
  };
}

function findingResolved(data: unknown): NotifyInput {
  const d = record(data);
  const id = text(d.id);
  const kb = text(d.kb_id);
  return {
    kind: 'info',
    surface: 'panel',
    title: 'Finding resolved',
    body: kb ? `Knowledge base entry ${kb} no longer applies.` : undefined,
    link: id ? { to: findingHref(id), label: 'View finding' } : undefined,
    about: { topic: 'finding', id: id ?? undefined },
  };
}

function detectionCreated(data: unknown): NotifyInput | null {
  const d = record(data);
  if (d.late === true || typeof d.risk !== 'number' || !(d.risk >= INVESTIGATE_RISK)) return null;
  const id = text(d.id);
  const node = d.entity_kind === 'node' ? text(d.entity) : null;
  const detector = text(d.detector);
  return {
    kind: 'warning',
    surface: 'panel',
    title: `Unusual behaviour ${node ? `on node ${node}` : 'in the cluster'}`,
    body: `${detector ? `Detector ${detector}, risk` : 'Risk'} ${formatRisk(d.risk)} (${RISK_BAND_LABEL[riskBand(d.risk)]}).`,
    link: { to: node ? nodeHref(node, 'detections') : '/detections', label: 'View detections' },
    about: { topic: 'detection', id: id ?? undefined },
  };
}

function agentChanged(data: unknown, silent: boolean): NotifyInput {
  const d = record(data);
  const node = text(d.node);
  const on = node ? ` on ${node}` : '';
  const age = typeof d.lease_age_seconds === 'number' && Number.isFinite(d.lease_age_seconds) ? formatDuration(d.lease_age_seconds) : null;
  return {
    kind: silent ? 'warning' : 'info',
    surface: 'panel',
    title: silent ? `The agent${on} went silent` : `The agent${on} reports again`,
    body: silent ? `${age ? `Last heartbeat ${age} ago. ` : ''}Its node, the network or the agent itself may be down.` : undefined,
    link: node ? { to: nodeHref(node), label: 'View node' } : undefined,
    about: { topic: 'other' },
  };
}

/** The notification an event raises, or null when it raises none. */
export function notificationFor(event: StreamEvent): NotifyInput | null {
  switch (event.type) {
    case 'recommendation.changed':
      return recommendationChanged(event.data);
    case 'incident.opened':
      return incidentOpened(event.data);
    case 'incident.resolved':
      return incidentResolved(event.data);
    case 'analysis.updated':
      return analysisUpdated(event.data);
    case 'assessment.updated':
      return assessmentUpdated(event.data);
    case 'remediation.updated':
      return remediationUpdated(event.data);
    case 'fix.updated':
      return fixUpdated(event.data);
    case 'settings.changed':
      return settingsChanged(event.data);
    case 'finding.created':
      return findingCreated(event.data);
    case 'finding.resolved':
      return findingResolved(event.data);
    case 'detection.created':
      return detectionCreated(event.data);
    case 'agent.silent':
      return agentChanged(event.data, true);
    case 'agent.recovered':
      return agentChanged(event.data, false);
    default:
      return null;
  }
}
