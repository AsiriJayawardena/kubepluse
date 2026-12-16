/**
 * Detections (docs/specs/api.md, "Detections"). `Detection` and its list are read through the
 * generated types once core's OpenAPI document has them; the fields core adds to existing
 * resources (`Node.detections`, `Node.detections_24h`, `Overview.detections`) are untyped there
 * until then, so the UI narrows them at runtime and treats anything missing as unknown.
 */
import type { components } from './schema';

type Schemas = components['schemas'];

export type Detector = 'rules' | 'holt-winters';
export type EntityKind = 'node' | 'cluster';

export interface ContributingSignal {
  feature: string;
  entity: string;
  delta: number;
  weight: number;
  /** The series-catalogue feature to chart, or null for node_ready, agent_silent, pending_pods. */
  series_feature: string | null;
}

export interface Detection {
  id: string;
  ts: string;
  detector: Detector;
  mode: string;
  entity_kind: EntityKind;
  entity: string;
  risk: number;
  contributing_signals: ContributingSignal[];
  explanation: string;
  rollout_id: string | null;
  step_id: string | null;
}

export type DetectionList = { items: Detection[]; next_cursor?: string | null };

export interface DetectionSummary {
  count: number;
  max_risk: number | null;
}

export interface OverviewDetections {
  last_24h: number;
  investigate: number;
  pause: number;
}

// Referenced so a schema that gains these types is noticed at the next regeneration.
export type GeneratedSchemas = Schemas;

function obj(value: unknown): Record<string, unknown> | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function num(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function str(value: unknown): string | null {
  return typeof value === 'string' ? value : null;
}

function readSignal(value: unknown): ContributingSignal | null {
  const v = obj(value);
  const feature = str(v?.feature);
  if (!v || feature === null) return null;
  return {
    feature,
    entity: str(v.entity) ?? '',
    delta: num(v.delta) ?? 0,
    weight: num(v.weight) ?? 0,
    series_feature: str(v.series_feature),
  };
}

export function readDetection(value: unknown): Detection | null {
  const v = obj(value);
  const id = str(v?.id);
  const ts = str(v?.ts);
  const risk = num(v?.risk);
  if (!v || id === null || ts === null || risk === null) return null;
  const signals = Array.isArray(v.contributing_signals) ? v.contributing_signals : [];
  return {
    id,
    ts,
    detector: str(v.detector) === 'rules' ? 'rules' : 'holt-winters',
    mode: str(v.mode) ?? 'baseline',
    entity_kind: str(v.entity_kind) === 'cluster' ? 'cluster' : 'node',
    entity: str(v.entity) ?? '',
    risk,
    contributing_signals: signals.map(readSignal).filter((s): s is ContributingSignal => s !== null),
    explanation: str(v.explanation) ?? '',
    rollout_id: str(v.rollout_id),
    step_id: str(v.step_id),
  };
}

/** A detections array from an untyped field; null when the field is absent (an older core). */
export function readDetections(value: unknown): Detection[] | null {
  if (!Array.isArray(value)) return null;
  return value.map(readDetection).filter((d): d is Detection => d !== null);
}

export function readDetectionSummary(value: unknown): DetectionSummary | null {
  const v = obj(value);
  const count = num(v?.count);
  if (!v || count === null) return null;
  return { count, max_risk: num(v.max_risk) };
}

export function readOverviewDetections(value: unknown): OverviewDetections | null {
  const v = obj(value);
  const last = num(v?.last_24h);
  if (!v || last === null) return null;
  return { last_24h: last, investigate: num(v.investigate) ?? 0, pause: num(v.pause) ?? 0 };
}
