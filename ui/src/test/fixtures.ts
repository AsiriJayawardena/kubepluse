/**
 * Test data typed with the generated API types, so a schema change that breaks a fixture fails
 * the type check. Modelled on the S1 scenario: a 1.23 cluster whose Calico BGPPeer selects route
 * reflectors by the `node-role.kubernetes.io/master` label that 1.24 removes.
 */
import type {
  Assessment,
  AssessmentDetail,
  Change,
  Finding,
  FindingDetail,
  KbEntry,
  KbList,
  Node,
  NodeDetail,
  Overview,
  SeriesFeatureList,
  Timeline,
} from '../api/types';
import { problem, type Routes } from './api';

export const overviewFixture: Overview = {
  cluster: { version: 'v1.23.17', nodes: 3, nodes_ready: 3 },
  findings: { critical: 1, high: 0, medium: 1, low: 0, info: 0 },
  incidents: { open: 0, critical: 0 },
  rollouts: { active: 0 },
  agents: { reporting: 2, silent: 1, missing: 0 },
  last_assessment: {
    id: 'to-1-24',
    target_version: '1.24',
    phase: 'Completed',
    completed_at: '2026-12-15T10:00:04Z',
    summary: { critical: 1, high: 0, medium: 1, low: 0, info: 0 },
  },
};

export const cpNode: Node = {
  name: 'cp-1',
  ready: true,
  roles: ['control-plane', 'master'],
  kubelet_version: 'v1.23.17',
  unschedulable: false,
  taints: [{ key: 'node-role.kubernetes.io/master', effect: 'NoSchedule' }],
  facts: {
    format: 'kubepulse-nodefacts/v1',
    node: 'cp-1',
    source: 'agent',
    collected_at: '2026-12-15T09:50:00Z',
    cgroup: { fs_type: 'cgroup2fs', version: 'v2' },
    runtime: { name: 'containerd', version: '1.7.18' },
    kernel: '6.8.0-45-generic',
    os_image: 'Ubuntu 24.04 LTS',
    kubelet: { version: 'v1.23.17', config: {}, flags: ['--node-ip=10.0.0.5'] },
    static_pods: [{ component: 'kube-apiserver', image: 'registry.k8s.io/kube-apiserver:v1.23.17', flags: [] }],
    cni: { config_files: ['10-calico.conflist'], mtu: 1440 },
    kernel_modules: ['br_netfilter', 'overlay'],
  },
  report: {
    agentVersion: '0.3.0',
    reportedAt: '2026-12-15T09:59:00Z',
    upgradeWindow: { active: false, reasons: [] },
    probes: { crossNodeSuccess: 1, dnsSuccess: 0.985, largePayloadSuccess: 1, apiServerLatencyMs: 12 },
    conditions: [
      { type: 'Reporting', status: 'True', reason: 'Ok', message: '', lastTransitionTime: '2026-12-15T09:00:00Z' },
      { type: 'FactsPublished', status: 'True', reason: 'Published', message: '', lastTransitionTime: '2026-12-15T09:00:10Z' },
      { type: 'CanaryPeers', status: 'True', reason: 'Delivered', message: '', lastTransitionTime: '2026-12-15T09:00:20Z' },
    ],
  },
  agent: { state: 'reporting', renewed_at: '2026-12-15T09:59:58Z', lease_age_seconds: 4 },
  open_findings: 1,
  risk: null,
};

/** A node whose agent went silent and never published facts or a report. */
export const silentNode: Node = {
  name: 'worker-1',
  ready: true,
  roles: [],
  kubelet_version: 'v1.23.17',
  unschedulable: false,
  taints: [],
  facts: null,
  report: null,
  agent: { state: 'silent', renewed_at: '2026-12-15T09:58:00Z', lease_age_seconds: 95 },
  open_findings: 0,
  risk: null,
};

/**
 * A cordoned node in its upgrade window whose canary mesh is down: CanaryPeers False/Unreachable,
 * so no crossNodeSuccess (crds.md, NodeReport).
 */
export const upgradingNode: Node = {
  name: 'worker-2',
  ready: false,
  roles: [],
  kubelet_version: 'v1.24.17',
  unschedulable: true,
  taints: [{ key: 'node.kubernetes.io/unschedulable', effect: 'NoSchedule' }],
  facts: null,
  report: {
    agentVersion: '0.3.0',
    reportedAt: '2026-12-15T09:59:30Z',
    upgradeWindow: { active: true, since: '2026-12-15T09:55:00Z', reasons: ['cordoned', 'kubelet-version-changed'] },
    probes: { apiServerLatencyMs: 30 },
    conditions: [
      { type: 'Reporting', status: 'True', reason: 'Ok', message: '', lastTransitionTime: '2026-12-15T09:00:00Z' },
      {
        type: 'CanaryPeers',
        status: 'False',
        reason: 'Unreachable',
        message: 'Check that the canary pod runs on this node.',
        lastTransitionTime: '2026-12-15T09:56:00Z',
      },
    ],
  },
  agent: { state: 'reporting', renewed_at: '2026-12-15T09:59:58Z', lease_age_seconds: 2 },
  open_findings: 0,
  risk: null,
};

export const NODES: readonly Node[] = [cpNode, silentNode, upgradingNode];

export const criticalFinding: Finding = {
  id: 'f_9c2e1a7b4d3f5a60',
  kb_id: 'k8s-1.24-kubeadm-master-label-removed',
  phase: 'pre-change',
  category: 'label_removed',
  severity: 'critical',
  confidence: 0.95,
  object: { apiVersion: 'crd.projectcalico.org/v1', kind: 'BGPPeer', namespace: null, name: 'peer-with-route-reflectors' },
  field: 'spec.peerSelector',
  evidence: { selector: 'has(node-role.kubernetes.io/master)', before: ['cp-1'], after: [], detail: 'selection becomes empty' },
  message: 'BGPPeer peer-with-route-reflectors selects nodes by node-role.kubernetes.io/master, which 1.24 removes.',
  remediation_hint: 'Select route reflectors by node-role.kubernetes.io/control-plane, or by a label you own.',
  sources: ['https://kubernetes.io/blog/2022/04/07/upcoming-changes-in-kubernetes-1-24/'],
  snapshot_id: '3f1c9a0b7d2e4f11',
  current_version: '1.23',
  target_version: '1.24',
  kb_version: 'kb-v1',
  created_at: '2026-12-15T10:00:04Z',
  status: 'open',
  assessment_id: 'to-1-24',
  first_seen: '2026-12-15T10:00:04Z',
  last_seen: '2026-12-15T10:00:04Z',
  resolved_at: null,
};

export const pdbFinding: Finding = {
  ...criticalFinding,
  id: 'f_ff456dc676899333',
  kb_id: 'readiness-pdb-blocks-drain',
  category: 'readiness',
  severity: 'medium',
  confidence: 0.9,
  object: { apiVersion: 'policy/v1', kind: 'PodDisruptionBudget', namespace: 'shop', name: 'pinned' },
  field: null,
  evidence: { selector: 'app=pinned', disruptions_allowed: 0, blocked_nodes: ['worker-1'] },
  message: 'PodDisruptionBudget/shop/pinned allows 0 disruptions.',
};

export const resolvedFinding: Finding = {
  ...pdbFinding,
  id: 'f_0000000000000001',
  kb_id: 'k8s-1.24-dockershim-removed',
  severity: 'high',
  object: { apiVersion: 'v1', kind: 'Node', namespace: null, name: 'worker-2' },
  status: 'resolved',
  resolved_at: '2026-12-15T10:05:00Z',
};

export const kbEntry: KbEntry = {
  id: 'k8s-1.24-kubeadm-master-label-removed',
  title: 'kubeadm stops applying the node-role.kubernetes.io/master label',
  component: 'kubeadm',
  change_type: 'label_removed',
  severity: 'critical',
  trigger: 'version',
  version: '1.24',
  check_kind: 'selector_depends_on_label',
  review_status: 'draft',
  message: '{object} selects nodes by {label}.',
  remediation_hint: null,
  sources: [
    {
      url: 'https://kubernetes.io/blog/2022/04/07/upcoming-changes-in-kubernetes-1-24/',
      kind: 'blog',
      retrieved: '2026-12-12',
      quote: 'The node-role.kubernetes.io/master label is removed.',
    },
  ],
  params: {},
  notes: null,
  when_detected: null,
  unless_detected: null,
};

export const findingDetailFixture: FindingDetail = {
  ...criticalFinding,
  kb_entry: kbEntry,
  remediations: [],
  history: [{ ts: '2026-12-15T10:00:04Z', event: 'created', assessment_id: 'to-1-24' }],
};

export const assessmentFixture: Assessment = {
  id: 'to-1-24',
  target_version: '1.24',
  scope: 'cluster',
  namespaces: [],
  include_readiness: true,
  phase: 'Completed',
  generation: 1,
  observed_generation: 1,
  runs: 1,
  snapshot_id: '3f1c9a0b7d2e4f11',
  current_version: '1.23',
  kb_version: 'kb-v1',
  summary: { critical: 1, high: 0, medium: 1, low: 0, info: 0 },
  coverage: {
    applicable_entries: 16,
    evaluated_entries: 15,
    fired_entries: 2,
    manual_entries: 1,
    skipped_entries: 0,
    fired: ['k8s-1.24-kubeadm-master-label-removed', 'readiness-pdb-blocks-drain'],
    manual: ['k8s-1.24-manual-review'],
    not_evaluated: [],
    not_applicable: [{ kb_id: 'addon-calico-kernel-minimum', reason: 'when_detected: no workload matches' }],
  },
  errors: [
    {
      object: { apiVersion: 'v1', kind: 'Node', namespace: null, name: 'worker-1' },
      error: 'missing_facts',
      field: 'kubelet.config.runOnce',
      detail: 'kubelet.config.runOnce is null or absent for node worker-1',
      kb_id: 'k8s-1.32-kubelet-runonce-config-removed',
    },
  ],
  message: null,
  created_at: '2026-12-15T10:00:00Z',
  updated_at: '2026-12-15T10:00:04Z',
  started_at: '2026-12-15T10:00:00Z',
  completed_at: '2026-12-15T10:00:04Z',
};

export const olderAssessment: Assessment = {
  ...assessmentFixture,
  id: 'to-1-25',
  target_version: '1.25',
  summary: { critical: 0, high: 0, medium: 0, low: 0, info: 0 },
  created_at: '2026-12-14T08:00:00Z',
  updated_at: '2026-12-14T08:00:03Z',
};

export const assessmentDetailFixture: AssessmentDetail = {
  ...assessmentFixture,
  findings: [criticalFinding, pdbFinding, resolvedFinding],
};

export const kbListFixture: KbList = {
  kb_version: 'kb-v1',
  items: [
    { ...kbEntry },
    { ...kbEntry, id: 'k8s-1.25-psp-removed', version: '1.25', severity: 'high' },
    { ...kbEntry, id: 'readiness-pdb-blocks-drain', version: null, trigger: 'any_upgrade', severity: 'medium' },
  ],
  next_cursor: null,
};

export const nodeLabelChange: Change = {
  id: 'c_0123456789abcdef',
  ts: '2026-12-15T09:58:00Z',
  object: '/Node//cp-1',
  op: 'update',
  generation: { before: null, after: null },
  manager: 'kubectl-label',
  manager_operation: 'Update',
  actor: 'user',
  category: 'node',
  summary: ['label node-role.kubernetes.io/master removed'],
  fields: ['metadata.labels[node-role.kubernetes.io/master]'],
  diff: {
    format: 'json-patch',
    ops: [{ op: 'remove', path: '/metadata/labels/node-role.kubernetes.io~1master', before: '' }],
    redacted: false,
  },
};

export const imageChange: Change = {
  id: 'c_146ca4cd038e8f08',
  ts: '2026-12-15T09:40:00Z',
  object: 'apps/Deployment/shop/web',
  op: 'update',
  generation: { before: 1, after: 2 },
  manager: 'kubectl-set',
  manager_operation: 'Update',
  actor: 'user',
  category: 'workload',
  summary: ['image web: registry.example/web:v1 → registry.example/web:v2'],
  fields: ['spec.template.spec.containers[web].image'],
  diff: {
    format: 'json-patch',
    ops: [
      { op: 'replace', path: '/spec/template/spec/containers/0/image', value: 'registry.example/web:v2', before: 'registry.example/web:v1' },
      { op: 'add', path: '/spec/template/spec/containers/0/env', key: 'API_TOKEN', value_changed: true },
    ],
    redacted: true,
  },
};

export const timelineFixture: Timeline = {
  items: [
    {
      ts: '2026-12-15T10:00:04Z',
      type: 'finding',
      title: 'critical finding k8s-1.24-kubeadm-master-label-removed on BGPPeer peer-with-route-reflectors',
      ref: criticalFinding.id,
      object: 'crd.projectcalico.org/BGPPeer//peer-with-route-reflectors',
      actor: null,
      severity: 'critical',
    },
    {
      ts: nodeLabelChange.ts,
      type: 'change',
      title: 'Node cp-1: label node-role.kubernetes.io/master removed',
      ref: nodeLabelChange.id,
      object: nodeLabelChange.object,
      actor: 'user',
      severity: null,
    },
    {
      ts: imageChange.ts,
      type: 'change',
      title: 'Deployment shop/web: image web: registry.example/web:v1 → registry.example/web:v2',
      ref: imageChange.id,
      object: imageChange.object,
      actor: 'user',
      severity: null,
    },
  ],
  next_cursor: null,
};

const FINDINGS = [criticalFinding, pdbFinding, resolvedFinding];

function nodeDetail(node: Node): NodeDetail {
  return {
    ...node,
    findings: FINDINGS.filter((f) => f.object.kind === 'Node' && f.object.name === node.name),
  };
}

// ------------------------------------------------------------------ metric series

const FEATURE_UNITS: Readonly<Record<string, string>> = {
  'probe_success:cross_node_host': 'ratio',
  'probe_success:cross_node_pod': 'ratio',
  'probe_success:dns': 'ratio',
  'probe_success:large_payload': 'ratio',
  probe_latency_p95: 'seconds',
  node_cpu: 'cores',
  node_memory: 'bytes',
  pod_restarts: 'restarts',
  upgrade_window: 'bool',
};

/** The catalogue as core answers it; `missing` lists features with no recent samples. */
export function seriesFeaturesFixture(missing: readonly string[] = []): SeriesFeatureList {
  return {
    items: Object.entries(FEATURE_UNITS).map(([feature, unit]) => ({
      feature,
      unit,
      description: `Fixture description of ${feature}`,
      availability: missing.includes(feature) ? 'missing' : 'available',
    })),
    checked_at: '2026-12-15T13:00:00Z',
  };
}

const SERIES_END = Date.parse('2026-12-15T13:00:00Z');

/** Eleven samples a minute apart, ending at SERIES_END. `values` repeats if shorter. */
export function seriesPoints(values: readonly number[]): [string, number][] {
  return Array.from({ length: 11 }, (_, i) => [
    new Date(SERIES_END - (10 - i) * 60_000).toISOString().replace(/\.\d{3}Z$/, 'Z'),
    values[i % values.length] ?? 0,
  ]);
}

function seriesValues(feature: string): number[] {
  switch (feature) {
    case 'probe_success:cross_node_pod':
      return [1, 1, 1, 0.9, 0.5, 0.2, 0.2, 0.4, 0.8, 1, 1];
    case 'upgrade_window':
      return [0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0];
    case 'node_cpu':
      return [0.2, 0.25, 0.3];
    case 'node_memory':
      return [1.5 * 1024 ** 3, 1.6 * 1024 ** 3];
    case 'probe_latency_p95':
      return [0.004, 0.006, 0.12];
    default:
      return [1];
  }
}

/** Every endpoint the dashboard calls, answered from the fixtures. POST answers 403 as auth mode `none` does. */
export function defaultRoutes(): Routes {
  return {
    'GET /api/v1/overview': { body: overviewFixture },
    'GET /api/v1/nodes': { body: { items: NODES, next_cursor: null } },
    'GET /api/v1/nodes/:name': ({ params }) => {
      const node = NODES.find((n) => n.name === params.name);
      return node ? { body: nodeDetail(node) } : problem(404, 'not-found', 'node not found', 'Not Found');
    },
    'GET /api/v1/findings/:id': ({ params }) =>
      params.id === criticalFinding.id
        ? { body: findingDetailFixture }
        : problem(404, 'not-found', 'finding not found', 'Not Found'),
    'GET /api/v1/assessments': { body: { items: [olderAssessment, assessmentFixture], next_cursor: null } },
    'GET /api/v1/assessments/:id': ({ params }) =>
      params.id === assessmentFixture.id
        ? { body: assessmentDetailFixture }
        : params.id === olderAssessment.id
          ? { body: { ...olderAssessment, findings: [] } }
          : problem(404, 'not-found', 'assessment not found', 'Not Found'),
    'POST /api/v1/assessments': problem(
      403,
      'writes-disabled',
      'writes are disabled when dashboard.auth.mode is none; use token or oidc',
      'Forbidden',
    ),
    'GET /api/v1/series/features': { body: seriesFeaturesFixture() },
    'GET /api/v1/nodes/:name/series': ({ params, query }) => {
      const feature = query.get('feature') ?? '';
      const unit = FEATURE_UNITS[feature];
      if (!unit) return problem(400, 'invalid-parameter', `unknown feature ${feature}`, 'Bad Request');
      return {
        body: {
          feature,
          unit,
          from: '2026-12-15T12:00:00Z',
          to: '2026-12-15T13:00:00Z',
          step: 60,
          points: params.name === 'worker-1' ? [] : seriesPoints(seriesValues(feature)),
        },
      };
    },
    'GET /api/v1/series': ({ query }) => {
      const feature = query.get('feature') ?? '';
      const unit = FEATURE_UNITS[feature];
      if (!unit) return problem(400, 'invalid-parameter', `unknown feature ${feature}`, 'Bad Request');
      return {
        body: {
          feature,
          unit,
          from: '2026-12-15T12:00:00Z',
          to: '2026-12-15T13:00:00Z',
          step: 60,
          series: NODES.map((n) => ({ node: n.name, points: seriesPoints(seriesValues(feature)) })),
        },
      };
    },
    'GET /api/v1/kb': { body: kbListFixture },
    'GET /api/v1/timeline': { body: timelineFixture },
    'GET /api/v1/changes': { body: { items: [nodeLabelChange, imageChange], next_cursor: null } },
    'GET /api/v1/changes/:id': ({ params }) => {
      const change = [nodeLabelChange, imageChange].find((c) => c.id === params.id);
      return change ? { body: change } : problem(404, 'not-found', 'change not found', 'Not Found');
    },
  };
}
