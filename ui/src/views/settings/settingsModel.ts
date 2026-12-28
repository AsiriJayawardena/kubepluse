/**
 * The settings editor's model: how a field's JSON Schema (`value_schema`) becomes a control, how a
 * control's value becomes the JSON core stores, and how fields are grouped and worded. Pure, so it
 * is tested without rendering. Core stays the authority: this validation only saves a round trip,
 * and every refusal core sends is shown at its field (settingsErrors.ts).
 */
import type { SettingField } from '../../api/types';

type Schema = Record<string, unknown>;

export type Control =
  | { kind: 'enum'; options: readonly string[] }
  | { kind: 'number'; integer: boolean; nullable: boolean; min: number | null; max: number | null }
  | { kind: 'boolean' }
  | { kind: 'multi'; options: readonly string[] }
  | { kind: 'text'; nullable: boolean }
  /** A value with no simple control (a list of objects): edited as JSON text. */
  | { kind: 'json' };

/** What a control holds while the user edits (before it is turned into the stored value). */
export type EditValue = string | number | boolean | readonly string[];

function asSchema(value: unknown): Schema | null {
  return typeof value === 'object' && value !== null && !Array.isArray(value) ? (value as Schema) : null;
}

function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function enumOf(schema: Schema): readonly string[] | null {
  return Array.isArray(schema.enum) && schema.enum.every((v) => typeof v === 'string') ? (schema.enum as string[]) : null;
}

/** `{anyOf: [X, {type: null}]}` or `{type: [X, 'null']}` read as X, nullable. */
function unwrapNullable(schema: Schema): { schema: Schema; nullable: boolean } {
  if (Array.isArray(schema.anyOf)) {
    const parts = schema.anyOf.map(asSchema).filter((s): s is Schema => s !== null);
    const rest = parts.filter((s) => s.type !== 'null');
    if (rest.length === 1 && rest.length < parts.length) return { schema: { ...schema, ...rest[0], anyOf: undefined }, nullable: true };
  }
  if (Array.isArray(schema.type)) {
    const rest = schema.type.filter((t) => t !== 'null');
    if (rest.length === 1) return { schema: { ...schema, type: rest[0] }, nullable: rest.length < schema.type.length };
  }
  return { schema, nullable: false };
}

/** Which control edits a field with this schema. Anything unrecognised is JSON text. */
export function controlFor(valueSchema: Schema): Control {
  const { schema, nullable } = unwrapNullable(valueSchema);
  const options = enumOf(schema);
  if (options) return { kind: 'enum', options };
  switch (schema.type) {
    case 'boolean':
      return { kind: 'boolean' };
    case 'integer':
    case 'number':
      return {
        kind: 'number',
        integer: schema.type === 'integer',
        nullable,
        min: numberOrNull(schema.minimum) ?? numberOrNull(schema.exclusiveMinimum),
        max: numberOrNull(schema.maximum) ?? numberOrNull(schema.exclusiveMaximum),
      };
    case 'string':
      return { kind: 'text', nullable };
    case 'array': {
      const items = asSchema(schema.items);
      const itemOptions = items ? enumOf(items) : null;
      return itemOptions ? { kind: 'multi', options: itemOptions } : { kind: 'json' };
    }
    default:
      return { kind: 'json' };
  }
}

/** The control's starting value for the value in effect. */
export function toEdit(control: Control, value: unknown): EditValue {
  switch (control.kind) {
    case 'enum':
    case 'text':
      return typeof value === 'string' ? value : '';
    case 'number':
      return typeof value === 'number' ? value : '';
    case 'boolean':
      return value === true;
    case 'multi':
      return Array.isArray(value) ? value.filter((v): v is string => typeof v === 'string') : [];
    case 'json':
      return JSON.stringify(value ?? null, null, 2);
  }
}

export type Parsed = { ok: true; value: unknown } | { ok: false; error: string };

/** Turns the control's value into the JSON to store, or says what is wrong with it. */
export function fromEdit(control: Control, edit: EditValue): Parsed {
  switch (control.kind) {
    case 'enum':
      return typeof edit === 'string' && control.options.includes(edit) ? { ok: true, value: edit } : { ok: false, error: 'Choose one of the listed values.' };
    case 'boolean':
      return { ok: true, value: edit === true };
    case 'multi':
      return { ok: true, value: Array.isArray(edit) ? [...edit] : [] };
    case 'text':
      if (edit === '' && control.nullable) return { ok: true, value: null };
      return typeof edit === 'string' && edit.trim() !== '' ? { ok: true, value: edit.trim() } : { ok: false, error: 'Enter a value.' };
    case 'number': {
      if (edit === '') return control.nullable ? { ok: true, value: null } : { ok: false, error: 'Enter a number.' };
      const n = typeof edit === 'number' ? edit : Number(edit);
      if (!Number.isFinite(n)) return { ok: false, error: 'Enter a number.' };
      if (control.integer && !Number.isInteger(n)) return { ok: false, error: 'Enter a whole number.' };
      if (control.min !== null && n < control.min) return { ok: false, error: `Must be at least ${control.min}.` };
      if (control.max !== null && n > control.max) return { ok: false, error: `Must be at most ${control.max}.` };
      return { ok: true, value: n };
    }
    case 'json':
      try {
        return { ok: true, value: JSON.parse(typeof edit === 'string' ? edit : '') as unknown };
      } catch {
        return { ok: false, error: 'This is not valid JSON.' };
      }
  }
}

/** Structural equality of two JSON values (key order does not matter). */
export function sameValue(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => sameValue(v, b[i]));
  if (typeof a === 'object' && typeof b === 'object' && a !== null && b !== null && !Array.isArray(a) && !Array.isArray(b)) {
    const ka = Object.keys(a);
    const kb = Object.keys(b);
    return ka.length === kb.length && ka.every((k) => k in b && sameValue((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]));
  }
  return false;
}

/** A value as a short line of text for the review step and "Config value" lines. */
export function formatValue(value: unknown): string {
  if (value === null || value === undefined) return 'none (null)';
  if (typeof value === 'string') return value === '' ? '(empty)' : value;
  if (Array.isArray(value) && value.every((v) => typeof v === 'string')) return value.length === 0 ? '(empty list)' : value.join(', ');
  if (Array.isArray(value) && value.every((v) => typeof v === 'object' && v !== null && typeof (v as { name?: unknown }).name === 'string')) {
    return value.map((v) => (v as { name: string }).name).join(', ');
  }
  return JSON.stringify(value);
}

// ------------------------------------------------------------------ the redaction mask rule

/** The one key whose override can only add to the chart's list (api.md, "Settings"). */
export const MASK_KEY = 'remediation.redaction.mask';

/** The restart command api.md gives for `restart` keys. */
export const RESTART_COMMAND = 'kubectl -n kubepulse-system rollout restart deploy/kubepulse-core';

// ------------------------------------------------------------------ grouping and wording

export interface FieldGroup {
  id: string;
  title: string;
  description: string;
  /** A key belongs to the first group whose prefix it starts with. */
  prefixes: readonly string[];
}

export const GROUPS: readonly FieldGroup[] = [
  {
    id: 'incident-analysis',
    title: 'Incident analysis',
    description: 'When "Explain with AI" runs for an incident.',
    prefixes: ['incidents.explain'],
  },
  {
    id: 'provider',
    title: 'AI provider',
    description: 'How core asks the model. The endpoint and the API key are set by the chart and are shown under About.',
    prefixes: ['remediation.mode', 'remediation.provider.'],
  },
  {
    id: 'evidence',
    title: 'Evidence and redaction',
    description: 'What goes into the evidence pack, and what is masked before anything leaves the cluster.',
    prefixes: ['remediation.grounding.', 'remediation.redaction.'],
  },
  { id: 'limits', title: 'Job limits', description: 'How many AI jobs may run at once.', prefixes: ['remediation.limits.'] },
  {
    id: 'fixes',
    title: 'Approved fixes',
    description: 'Whether KubePulse may apply fixes that a person approved, and what it may change, is set by the chart. Here you can stop it at once.',
    prefixes: ['remediation.fix.'],
  },
  {
    id: 'runtime',
    title: 'Runtime detection',
    description: 'Risk thresholds, hysteresis and the detector list. Applied when core restarts.',
    prefixes: ['intelligence.runtime.'],
  },
  {
    id: 'incident-timers',
    title: 'Incident timers',
    description: 'How long a signal must hold before an incident opens or resolves. Applied when core restarts.',
    prefixes: ['incidents.'],
  },
];

const OTHER_GROUP: FieldGroup = { id: 'other', title: 'Other settings', description: '', prefixes: [] };

export function groupOf(key: string): FieldGroup {
  return GROUPS.find((g) => g.prefixes.some((p) => (p.endsWith('.') ? key.startsWith(p) : key === p))) ?? OTHER_GROUP;
}

/** Fields in each group, in core's order; empty groups left out. */
export function groupFields(fields: readonly SettingField[]): { group: FieldGroup; fields: SettingField[] }[] {
  const all = [...GROUPS, OTHER_GROUP];
  return all
    .map((group) => ({ group, fields: fields.filter((f) => groupOf(f.key).id === group.id) }))
    .filter((g) => g.fields.length > 0);
}

const LABELS: Readonly<Record<string, string>> = {
  'incidents.explain': 'Explain with AI',
  'remediation.mode': 'Remediation mode',
  'remediation.provider.model': 'Model',
  'remediation.provider.temperature': 'Temperature',
  'remediation.provider.maxTokens': 'Maximum answer tokens',
  'remediation.provider.seed': 'Sampling seed',
  'remediation.provider.timeoutSeconds': 'Request timeout (seconds)',
  'remediation.grounding.maxContextTokens': 'Evidence budget (tokens)',
  'remediation.grounding.releaseNotes.enabled': 'Include release notes',
  'remediation.redaction.mask': 'Redaction masks',
  'remediation.limits.concurrentJobs': 'Concurrent jobs',
  'remediation.limits.perFinding': 'Jobs per finding or incident',
  'remediation.fix.paused': 'Pause approved fixes',
  'intelligence.runtime.thresholds.investigate': 'Investigate threshold',
  'intelligence.runtime.thresholds.pause': 'Pause threshold',
  'intelligence.runtime.hysteresis.raiseWindows': 'Windows before the action rises',
  'intelligence.runtime.hysteresis.clearWindows': 'Windows before the action falls',
  'intelligence.runtime.detectors': 'Runtime detectors',
  'incidents.openAfterSeconds': 'Open after (seconds)',
  'incidents.resolveAfterMinutes': 'Resolve after (minutes)',
  'incidents.changeLookbackMinutes': 'Change look-back (minutes)',
};

export function labelOf(key: string): string {
  return LABELS[key] ?? key;
}

/** The enum values read in words ("on_demand" is "On demand"). */
export function optionLabel(option: string): string {
  const spaced = option.replace(/[_-]/g, ' ');
  return `${spaced.charAt(0).toUpperCase()}${spaced.slice(1)}`;
}
