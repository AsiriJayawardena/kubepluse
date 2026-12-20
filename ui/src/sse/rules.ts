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
 * The other rows (findings, assessments, detections, remediations, agents) join with the
 * notification panel in Phase 4. Event data is untrusted input, read defensively.
 */
import type { NotifyInput } from '../components/feedback';
import { formatRisk } from '../lib/risk';
import { incidentHref, rolloutHref } from '../lib/links';
import { formatTimestamp } from '../lib/format';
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

  switch (action) {
    case 'pause':
      return {
        kind: 'error',
        surface: 'toast',
        title: 'Rollout: pause recommended',
        body: `${facts ? `${facts}. ` : ''}KubePulse never pauses a rollout itself: pause it with your upgrade tool and look at the reasons.`,
        link,
        quietOn: id ? rolloutHref(id) : undefined,
      };
    case 'investigate':
      return {
        kind: 'warning',
        surface: 'toast',
        title: 'Rollout: investigate',
        body: `${facts ? `${facts}. ` : ''}Upgraded nodes behave unlike the rest; check the reasons before the next step.`,
        link,
      };
    case 'continue':
      return {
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
  };
}

const ANALYSIS_TEXT = {
  ok: {
    kind: 'info',
    title: 'Incident explanation ready',
    body: 'The model named a probable cause with its evidence, and KubePulse checked every suggested action. Advise only: nothing is applied.',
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
    case 'settings.changed':
      return settingsChanged(event.data);
    default:
      return null;
  }
}
