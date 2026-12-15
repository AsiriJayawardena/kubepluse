import type { Finding, KbEntrySummary, Severity } from '../../api/types';
import { severityRank } from '../../components/status/severity';
import { minorOf } from '../../lib/format';

/** The UpgradeAssessment CRD's API version (docs/specs/crds.md). Not part of the REST API. */
export const UPGRADE_ASSESSMENT_API_VERSION = 'kubepulse.example.io/v1alpha1';

/** core's AssessmentCreate.target_version pattern. */
export const TARGET_VERSION_PATTERN = /^1\.[0-9]{1,2}$/;

/**
 * Target versions to offer: newer than the cluster's minor, from the versions the KB has entries
 * for, plus the next minor and any target already assessed. Ascending.
 */
export function targetVersionOptions(
  clusterVersion: string | null | undefined,
  kbEntries: readonly KbEntrySummary[] | undefined,
  assessedTargets: readonly string[],
): string[] {
  const current = minorOf(clusterVersion);
  const minors = new Set<number>();
  for (const entry of kbEntries ?? []) {
    const minor = minorOf(entry.version);
    if (minor !== null) minors.add(minor);
  }
  for (const target of assessedTargets) {
    const minor = minorOf(target);
    if (minor !== null) minors.add(minor);
  }
  if (current !== null) minors.add(current + 1);
  return [...minors]
    .filter((minor) => current === null || minor > current)
    .sort((a, b) => a - b)
    .map((minor) => `1.${minor}`);
}

/** `1.24` → `to-1-24`, the naming used in docs/specs/crds.md. */
export function assessmentName(target: string): string {
  return `to-${target.replace(/\./g, '-')}`;
}

/** The kubectl alternative to POST /assessments when the auth mode refuses writes. */
export function kubectlManifest(target: string): string {
  return [
    "kubectl apply -f - <<'EOF'",
    `apiVersion: ${UPGRADE_ASSESSMENT_API_VERSION}`,
    'kind: UpgradeAssessment',
    'metadata:',
    `  name: ${assessmentName(target)}`,
    'spec:',
    `  targetVersion: "${target}"`,
    '  scope: cluster',
    '  includeReadiness: true',
    'EOF',
  ].join('\n');
}

// ------------------------------------------------------------------ coverage and errors

type Dict = Record<string, unknown>;

function isDict(value: unknown): value is Dict {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function count(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function text(value: unknown): string | null {
  return typeof value === 'string' && value !== '' ? value : null;
}

function objectText(value: unknown): string | null {
  if (typeof value === 'string') return value || null;
  if (!isDict(value)) return null;
  const kind = text(value.kind);
  const name = text(value.name);
  const namespace = text(value.namespace);
  if (!kind || !name) return null;
  return namespace ? `${kind} ${namespace}/${name}` : `${kind} ${name}`;
}

export interface CoverageView {
  applicable: number | null;
  evaluated: number | null;
  fired: number | null;
  manual: number | null;
  skipped: number | null;
  manualIds: string[];
  notEvaluated: { kbId: string; object: string | null; field: string | null; reason: string | null }[];
  notApplicable: { kbId: string; reason: string | null }[];
}

/** Reads the analyzer's coverage block (data-formats §4), which OpenAPI types as a free-form object. */
export function readCoverage(coverage: unknown): CoverageView | null {
  if (!isDict(coverage)) return null;
  const list = (value: unknown) => (Array.isArray(value) ? value : []);
  return {
    applicable: count(coverage.applicable_entries),
    evaluated: count(coverage.evaluated_entries),
    fired: count(coverage.fired_entries),
    manual: count(coverage.manual_entries),
    skipped: count(coverage.skipped_entries),
    manualIds: list(coverage.manual)
      .map((item) => (typeof item === 'string' ? item : isDict(item) ? text(item.kb_id) : null))
      .filter((id): id is string => id !== null),
    notEvaluated: list(coverage.not_evaluated)
      .filter(isDict)
      .map((item) => ({
        kbId: text(item.kb_id) ?? 'unknown',
        object: objectText(item.object),
        field: text(item.field),
        reason: text(item.reason),
      })),
    notApplicable: list(coverage.not_applicable)
      .filter(isDict)
      .map((item) => ({ kbId: text(item.kb_id) ?? 'unknown', reason: text(item.reason) })),
  };
}

export interface AnalyzerErrorView {
  error: string;
  kbId: string | null;
  object: string | null;
  /** The node name when the object is a Node, for a link. */
  node: string | null;
  field: string | null;
  detail: string | null;
}

/** Reads `errors` ({object, error, field?, kb_id?, detail}, data-formats §4). */
export function readAnalyzerErrors(errors: readonly Record<string, unknown>[]): AnalyzerErrorView[] {
  return errors.map((item) => {
    const object = item.object;
    const node = isDict(object) && object.kind === 'Node' ? text(object.name) : null;
    return {
      error: text(item.error) ?? 'error',
      kbId: text(item.kb_id),
      object: objectText(object),
      node,
      field: text(item.field),
      detail: text(item.detail),
    };
  });
}

// ------------------------------------------------------------------ finding filters

/** `""` for cluster-scoped objects. */
export const CLUSTER_SCOPED = '';

export interface FindingFilters {
  /** Lowest severity shown, or `all`. */
  minSeverity: Severity | 'all';
  /** A namespace, CLUSTER_SCOPED, or `all`. */
  namespace: string;
  kind: string;
  status: 'open' | 'all';
}

export const DEFAULT_FILTERS: FindingFilters = { minSeverity: 'all', namespace: 'all', kind: 'all', status: 'open' };

export function filterFindings(findings: readonly Finding[], filters: FindingFilters): Finding[] {
  return findings.filter(
    (f) =>
      (filters.minSeverity === 'all' || severityRank(f.severity) >= severityRank(filters.minSeverity)) &&
      (filters.namespace === 'all' || (f.object.namespace ?? CLUSTER_SCOPED) === filters.namespace) &&
      (filters.kind === 'all' || f.object.kind === filters.kind) &&
      (filters.status === 'all' || f.status === 'open'),
  );
}

/** Distinct namespaces (CLUSTER_SCOPED first when present) and kinds, for the filter menus. */
export function filterChoices(findings: readonly Finding[]): { namespaces: string[]; kinds: string[] } {
  const namespaces = new Set(findings.map((f) => f.object.namespace ?? CLUSTER_SCOPED));
  const kinds = new Set(findings.map((f) => f.object.kind));
  const sortedNs = [...namespaces].filter((ns) => ns !== CLUSTER_SCOPED).sort();
  return {
    namespaces: namespaces.has(CLUSTER_SCOPED) ? [CLUSTER_SCOPED, ...sortedNs] : sortedNs,
    kinds: [...kinds].sort(),
  };
}
