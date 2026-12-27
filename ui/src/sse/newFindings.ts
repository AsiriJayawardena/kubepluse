/**
 * New critical and high findings (docs/specs/ui-design.md, "What raises what"). An assessment reports
 * all of its findings in a burst, right before the event that says it finished, so one notification
 * covers them: that event's own, which then takes their kind and stays until it is dismissed, or,
 * when no such event follows within `quietMs`, one of their own.
 */
import type { NotifyInput } from '../components/feedback';
import { findingHref } from '../lib/links';
import { objectKeyLabel } from '../lib/objects';
import { notificationFor } from './rules';
import type { StreamEvent } from './stream';

export const FINDING_GROUP_QUIET_MS = 3_000;

interface NewFinding {
  id: string | null;
  severity: 'critical' | 'high';
  kb: string | null;
  object: string | null;
  assessment: string | null;
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

function read(event: StreamEvent): NewFinding | null {
  if (event.type !== 'finding.created' || typeof event.data !== 'object' || event.data === null) return null;
  const d = event.data as Record<string, unknown>;
  if (d.severity !== 'critical' && d.severity !== 'high') return null;
  return { id: text(d.id), severity: d.severity, kb: text(d.kb_id), object: text(d.object), assessment: text(d.assessment_id) };
}

/** `2 critical, 3 high`. */
function counts(found: readonly NewFinding[]): string {
  const critical = found.filter((f) => f.severity === 'critical').length;
  const high = found.length - critical;
  return [critical > 0 ? `${critical} critical` : null, high > 0 ? `${high} high` : null].filter(Boolean).join(', ');
}

function kindOf(found: readonly NewFinding[]): 'error' | 'warning' {
  return found.some((f) => f.severity === 'critical') ? 'error' : 'warning';
}

export function newFindingsNotification(found: readonly NewFinding[]): NotifyInput {
  const [only] = found;
  if (only && found.length === 1) {
    const href = only.id ? findingHref(only.id) : null;
    return {
      kind: kindOf(found),
      surface: 'toast',
      title: `New ${only.severity} finding${only.object ? ` on ${objectKeyLabel(only.object)}` : ''}`,
      body: only.kb ? `Knowledge base entry ${only.kb}.` : undefined,
      link: { to: href ?? '/findings', label: href ? 'View finding' : 'View findings' },
      quietOn: href ?? undefined,
      about: { topic: 'finding', id: only.id ?? undefined },
    };
  }
  return {
    kind: kindOf(found),
    surface: 'toast',
    title: `${found.length} new critical or high findings`,
    body: `${counts(found)}.`,
    link: { to: '/findings', label: 'View findings' },
    about: { topic: 'finding' },
  };
}

export interface NewFindingGrouper {
  /** Feeds every stream event. True when the event is taken care of here. */
  push(event: StreamEvent): boolean;
  cancel(): void;
}

export function createNewFindingGrouper(notify: (n: NotifyInput) => void, quietMs = FINDING_GROUP_QUIET_MS): NewFindingGrouper {
  let found: NewFinding[] = [];
  let timer: ReturnType<typeof setTimeout> | null = null;

  function take(): NewFinding[] {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    const batch = found;
    found = [];
    return batch;
  }

  return {
    push(event) {
      const finding = read(event);
      if (finding) {
        found.push(finding);
        if (timer !== null) clearTimeout(timer);
        timer = setTimeout(() => notify(newFindingsNotification(take())), quietMs);
        return true;
      }
      if (event.type !== 'assessment.updated' || found.length === 0) return false;
      const d = event.data as Record<string, unknown> | null;
      const finished = notificationFor(event);
      if (!finished || d?.phase !== 'Completed' || found.some((f) => f.assessment !== text(d.id))) return false;
      const batch = take();
      notify({ ...finished, kind: kindOf(batch), body: `${finished.body ? `${finished.body} ` : ''}New: ${counts(batch)}.` });
      return true;
    },
    cancel() {
      take();
    },
  };
}
