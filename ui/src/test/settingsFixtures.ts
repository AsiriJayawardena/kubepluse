/**
 * `GET /about` and `GET`/`PUT /settings` as core answers them (docs/specs/api.md, "About" and
 * "Settings"), typed with the generated API types. The defaults are auth mode `none` (read-only,
 * like every other default route); `tokenModeSettingsRoutes` is a small stateful core in token mode
 * that stores overrides, applies the redaction add-only and bounds checks, and answers the refusals
 * the editor maps to fields. Shared with the dev mock (no Vitest here).
 */
import type { About, SettingField, SettingsUpdate, SettingsView } from '../api/types';
import { problem, type Reply, type Routes } from './routes';

const PROBLEM_BASE = 'https://kubepulse.example.io/problems/';

/** A problem reply with extension members (`keys`, `errors`), as core's 400 and 422 carry. */
export function problemWith(status: number, type: string, detail: string, extra: Record<string, unknown>): Reply {
  return { status, body: { type: `${PROBLEM_BASE}${type}`, title: `HTTP ${status}`, status, detail, ...extra } };
}

export const aboutFixture: About = {
  version: '0.1.0',
  commit: 'f489f27a1b2c3d4e5f60718293a4b5c6d7e8f901',
  auth_mode: 'none',
  writes_enabled: false,
  cluster_name: 'kind-kubepulse-default',
  store: 'sqlite',
  leader: true,
  started_at: '2026-12-15T10:00:00Z',
  remediation: {
    mode: 'advise',
    provider: 'openai-compatible',
    model: 'gpt-4o-mini',
    endpoint: 'https://api.openai.com',
    cluster_local: false,
    api_key_secret: 'kubepulse-llm-key',
    api_key_file: '/etc/kubepulse/llm/apiKey',
    api_key_mounted: true,
    redaction: { enabled: true, mask: ['ips', 'hostnames', 'tokens'] },
  },
  incidents: { enabled: true, explain: 'on_demand' },
};

/** About in token mode with the in-cluster model of the chart's local-model option. */
export const aboutTokenFixture: About = {
  ...aboutFixture,
  auth_mode: 'token',
  writes_enabled: true,
  remediation: {
    ...aboutFixture.remediation,
    model: 'qwen2.5-1.5b-instruct',
    endpoint: 'http://kubepulse-llm.kubepulse-system.svc:8080',
    cluster_local: true,
  },
};

const MASKS = ['ips', 'hostnames', 'uuids', 'emails', 'tokens', 'namespaces', 'labels'];

interface Def {
  key: string;
  applies: 'live' | 'restart';
  value: unknown;
  schema: Record<string, unknown>;
  description: string;
}

/** The 20 writable keys, in config.md's order, with the schemas core derives from its model. */
const DEFS: readonly Def[] = [
  {
    key: 'incidents.explain',
    applies: 'live',
    value: 'on_demand',
    schema: { enum: ['off', 'on_demand', 'auto'], type: 'string' },
    description: 'When incident analyses run: off, on_demand (only when someone asks) or auto (also when a high or critical incident opens).',
  },
  {
    key: 'remediation.mode',
    applies: 'live',
    value: 'advise',
    schema: { enum: ['none', 'advise', 'pull-request'], type: 'string' },
    description: 'none switches the LLM provider off for core; advise lets people ask for suggestions and analyses.',
  },
  {
    key: 'remediation.provider.model',
    applies: 'live',
    value: 'gpt-4o-mini',
    schema: { type: 'string' },
    description: 'The model name core sends to the configured provider endpoint.',
  },
  {
    key: 'remediation.provider.temperature',
    applies: 'live',
    value: 0.2,
    schema: { maximum: 2, minimum: 0, type: 'number' },
    description: 'Sampling temperature of provider requests.',
  },
  {
    key: 'remediation.provider.maxTokens',
    applies: 'live',
    value: 1500,
    schema: { exclusiveMinimum: 0, type: 'integer' },
    description: 'The most tokens one provider answer may use.',
  },
  {
    key: 'remediation.provider.seed',
    applies: 'live',
    value: null,
    schema: { anyOf: [{ type: 'integer' }, { type: 'null' }] },
    description: 'A sampling seed sent with every request, or null for none.',
  },
  {
    key: 'remediation.provider.timeoutSeconds',
    applies: 'live',
    value: 60,
    schema: { exclusiveMinimum: 0, type: 'number' },
    description: 'Timeout of one provider request, in seconds.',
  },
  {
    key: 'remediation.grounding.maxContextTokens',
    applies: 'live',
    value: 6000,
    schema: { minimum: 500, type: 'integer' },
    description: "Budget for the evidence pack's item texts, at 4 characters per token.",
  },
  {
    key: 'remediation.grounding.releaseNotes.enabled',
    applies: 'live',
    value: true,
    schema: { type: 'boolean' },
    description: 'Add Kubernetes release-note passages (R items) to grounded remediation packs.',
  },
  {
    key: 'remediation.redaction.mask',
    applies: 'live',
    value: ['ips', 'hostnames', 'tokens'],
    schema: { items: { enum: MASKS, type: 'string' }, type: 'array' },
    description: "Masks applied to everything sent to the provider. An override can only add masks to the ones the chart sets.",
  },
  {
    key: 'remediation.limits.concurrentJobs',
    applies: 'live',
    value: 2,
    schema: { minimum: 1, type: 'integer' },
    description: 'Remediation and incident-analysis jobs queued or running at once (429 above it).',
  },
  {
    key: 'remediation.limits.perFinding',
    applies: 'live',
    value: 1,
    schema: { minimum: 1, type: 'integer' },
    description: 'Jobs queued or running per finding, and analyses per incident (409 above it).',
  },
  {
    key: 'remediation.fix.paused',
    applies: 'live',
    value: false,
    schema: { type: 'boolean' },
    description: 'true stops new fixes and approvals and withdraws the waiting ones; a fix that is being watched finishes. It cannot turn on what the chart left off.',
  },
  {
    key: 'intelligence.runtime.thresholds.investigate',
    applies: 'restart',
    value: 0.6,
    schema: { maximum: 1, minimum: 0, type: 'number' },
    description: 'Risk at or above which a detection or rollout window counts as investigate.',
  },
  {
    key: 'intelligence.runtime.thresholds.pause',
    applies: 'restart',
    value: 0.8,
    schema: { maximum: 1, minimum: 0, type: 'number' },
    description: 'Risk at or above which a rollout window recommends pause.',
  },
  {
    key: 'intelligence.runtime.hysteresis.raiseWindows',
    applies: 'restart',
    value: 2,
    schema: { minimum: 1, type: 'integer' },
    description: 'Windows in a row a higher action must hold before the recommendation rises.',
  },
  {
    key: 'intelligence.runtime.hysteresis.clearWindows',
    applies: 'restart',
    value: 5,
    schema: { minimum: 1, type: 'integer' },
    description: 'Windows in a row a lower action must hold before the recommendation falls.',
  },
  {
    key: 'intelligence.runtime.detectors',
    applies: 'restart',
    value: [
      { name: 'rules', enabled: true, params: {} },
      { name: 'holt-winters', enabled: true, params: {} },
    ],
    schema: { items: { $ref: '#/$defs/DetectorConfig' }, type: 'array' },
    description: 'The runtime detectors and their params (the whole list, as in the chart values).',
  },
  {
    key: 'incidents.openAfterSeconds',
    applies: 'restart',
    value: 45,
    schema: { minimum: 0, type: 'integer' },
    description: 'How long a rule signal must hold before an incident opens.',
  },
  {
    key: 'incidents.resolveAfterMinutes',
    applies: 'restart',
    value: 10,
    schema: { minimum: 1, type: 'integer' },
    description: "How long an incident's signals must stay away before it resolves.",
  },
  {
    key: 'incidents.changeLookbackMinutes',
    applies: 'restart',
    value: 15,
    schema: { minimum: 1, type: 'integer' },
    description: 'How long before an incident opens a change record can be its likely trigger.',
  },
];

export interface StoredOverride {
  value: unknown;
  updated_at: string;
  updated_by: string;
}

/** The view core would answer: `overrides` stored, `applied` what each restart key held at start-up. */
export function buildSettingsView(
  overrides: Readonly<Record<string, StoredOverride>> = {},
  { writesEnabled = false, applied = {}, rejected = [] }: { writesEnabled?: boolean; applied?: Readonly<Record<string, unknown>>; rejected?: SettingsView['rejected'] } = {},
): SettingsView {
  const fields: SettingField[] = DEFS.map((d) => {
    const override = overrides[d.key] ?? null;
    const value = override ? override.value : d.value;
    const startup = d.key in applied ? applied[d.key] : d.value;
    return {
      key: d.key,
      applies: d.applies,
      value,
      origin: override ? 'override' : 'config',
      config_value: d.value,
      override,
      pending_restart: d.applies === 'restart' && JSON.stringify(startup) !== JSON.stringify(value),
      description: d.description,
      value_schema: d.schema,
    };
  });
  return {
    settings: {
      incidents: { enabled: true, explain: 'on_demand', openAfterSeconds: 45 },
      remediation: { mode: 'advise', provider: { baseUrl: 'https://api.openai.com', apiKeySecret: 'kubepulse-llm-key', model: 'gpt-4o-mini' } },
      collection: { prometheusUrl: 'http://kubepulse-victoria-metrics.kubepulse-system.svc:8428' },
    },
    fields,
    rejected,
    writes_enabled: writesEnabled,
  };
}

export const settingsFixture: SettingsView = buildSettingsView();

/** Why a value is refused, or null. A stand-in for core's whole-configuration validation. */
export type SettingsValidator = (key: string, value: unknown, state: { overrides: Readonly<Record<string, StoredOverride>> }) => string | null;

const MASK = 'remediation.redaction.mask';

export const defaultValidator: SettingsValidator = (key, value) => {
  if (key === 'remediation.provider.temperature' && typeof value === 'number' && (value < 0 || value > 2)) return 'Input should be between 0 and 2.';
  if (key === 'remediation.provider.model' && value === 'refused-model') return 'The provider does not serve this model.';
  if (key === 'remediation.mode' && value === 'pull-request') return 'remediation.mode other than none needs the API key file to be mounted.';
  if (key === MASK && Array.isArray(value)) {
    const config = DEFS.find((d) => d.key === MASK)?.value as string[];
    if (!config.every((m) => value.includes(m))) return 'An override can only add masks: the chart sets ips, hostnames, tokens.';
  }
  return null;
};
export interface TokenSettings {
  routes: Routes;
  /** The overrides stored so far, for assertions. */
  overrides: Record<string, StoredOverride>;
  /** The bodies of the PUTs received. */
  puts: SettingsUpdate[];
}

/**
 * Core in auth mode `token` with a bearer token already accepted: `GET /settings` and `/about` say
 * writes are enabled, and `PUT` stores, resets and refuses like core (400 `setting-not-writable`,
 * 422 `invalid-settings` per key). Restart keys show `pending_restart` until `applied` is updated.
 */
export function tokenModeSettingsRoutes({
  overrides: initial = {},
  rejected = [],
  validate = defaultValidator,
  actor = 'dashboard-token',
}: { overrides?: Record<string, StoredOverride>; rejected?: SettingsView['rejected']; validate?: SettingsValidator; actor?: string } = {}): TokenSettings {
  const overrides: Record<string, StoredOverride> = { ...initial };
  const puts: SettingsUpdate[] = [];
  const view = () => buildSettingsView(overrides, { writesEnabled: true, rejected });
  const known = new Set(DEFS.map((d) => d.key));
  const routes: Routes = {
    'GET /api/v1/settings': () => ({ body: view() }),
    'GET /api/v1/about': { body: aboutTokenFixture },
    'PUT /api/v1/settings': ({ body }) => {
      const update = (body ?? {}) as SettingsUpdate;
      puts.push(update);
      const set = update.set ?? {};
      const reset = update.reset ?? [];
      const notWritable = [...Object.keys(set), ...reset].filter((k) => !known.has(k) && !(k in overrides));
      if (notWritable.length > 0) {
        return problemWith(400, 'setting-not-writable', `these keys cannot be changed at run time: ${notWritable.join(', ')}`, { keys: notWritable });
      }
      const errors = Object.entries(set).flatMap(([key, value]) => {
        const message = validate(key, value, { overrides });
        return message ? [{ key, message }] : [];
      });
      if (errors.length > 0) return problemWith(422, 'invalid-settings', 'the configuration with these overrides would not load', { errors });
      for (const [key, value] of Object.entries(set)) overrides[key] = { value, updated_at: '2026-12-15T13:00:00Z', updated_by: actor };
      for (const key of reset) delete overrides[key];
      return { body: view() };
    },
  };
  return { routes, overrides, puts };
}

/** The read-only routes: auth mode none, so a PUT answers 403 `writes-disabled` like every write. */
export function settingsRoutes(): Routes {
  return {
    'GET /api/v1/settings': { body: settingsFixture },
    'GET /api/v1/about': { body: aboutFixture },
    'PUT /api/v1/settings': problem(403, 'writes-disabled', 'writes are disabled when dashboard.auth.mode is none; use token or oidc', 'Forbidden'),
  };
}
