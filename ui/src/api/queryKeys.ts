/**
 * TanStack Query keys. Hierarchical, so SSE events can invalidate a whole resource (`nodes.all`)
 * or one item (`nodes.detail(name)`); see src/sse/invalidation.ts.
 */
export const queryKeys = {
  overview: ['overview'] as const,
  /** GET /settings (editable runtime overrides); SSE `settings.changed` invalidates it. */
  settings: ['settings'] as const,
  /** GET /about. */
  about: ['about'] as const,
  /** The cluster map, and the pods and nodes a large cluster's map asks for on top. */
  map: {
    all: ['map'] as const,
    cluster: () => ['map', 'cluster'] as const,
    pods: (part: object) => ['map', 'pods', part] as const,
    nodes: (group: string) => ['map', 'nodes', group] as const,
  },
  workloads: {
    all: ['workloads'] as const,
    list: (filters: object) => ['workloads', 'list', filters] as const,
    detail: (namespace: string, kind: string, name: string) => ['workloads', 'detail', namespace, kind, name] as const,
  },
  nodes: {
    all: ['nodes'] as const,
    list: () => ['nodes', 'list'] as const,
    detail: (name: string) => ['nodes', 'detail', name] as const,
  },
  findings: {
    all: ['findings'] as const,
    list: (filters: object) => ['findings', 'list', filters] as const,
    detail: (id: string) => ['findings', 'detail', id] as const,
  },
  assessments: {
    all: ['assessments'] as const,
    list: () => ['assessments', 'list'] as const,
    detail: (id: string) => ['assessments', 'detail', id] as const,
  },
  kb: {
    all: ['kb'] as const,
    list: () => ['kb', 'list'] as const,
  },
  timeline: {
    all: ['timeline'] as const,
    list: (params: object) => ['timeline', 'list', params] as const,
  },
  changes: {
    all: ['changes'] as const,
    list: (params: object) => ['changes', 'list', params] as const,
    detail: (id: string) => ['changes', 'detail', id] as const,
  },
  series: {
    all: ['series'] as const,
    features: () => ['series', 'features'] as const,
    node: (node: string, feature: string, window: string) => ['series', 'node', node, feature, window] as const,
    cluster: (feature: string, window: string) => ['series', 'cluster', feature, window] as const,
    /**
     * A rollout's per-cohort medians. Under `series`, not `rollouts`: like every series it polls on
     * its own and is never refetched by SSE events or a reconnect, which would redraw its chart.
     */
    cohorts: (rolloutId: string, feature: string) => ['series', 'cohorts', rolloutId, feature] as const,
  },
  rollouts: {
    all: ['rollouts'] as const,
    list: (filters: object) => ['rollouts', 'list', filters] as const,
    /** The rollout core watches (phase Watching), for the overview tile and the rollouts page. */
    active: () => ['rollouts', 'active'] as const,
    detail: (id: string) => ['rollouts', 'detail', id] as const,
    /** Every rollout's detections lists; `detection.created` invalidates this prefix. */
    detectionsAll: ['rollouts', 'detections'] as const,
    /** One rollout's detections lists (every filter combination). */
    detectionsOf: (id: string) => ['rollouts', 'detections', id] as const,
    detections: (id: string, filters: object) => ['rollouts', 'detections', id, filters] as const,
  },
  incidents: {
    all: ['incidents'] as const,
    /** Every incident list: the incidents page, a node's open incidents. */
    list: (filters: object) => ['incidents', 'list', filters] as const,
    detail: (id: string) => ['incidents', 'detail', id] as const,
  },
  detections: {
    all: ['detections'] as const,
    list: (filters: object) => ['detections', 'list', filters] as const,
    feed: (windowHours: number) => ['detections', 'feed', windowHours] as const,
    detail: (id: string) => ['detections', 'detail', id] as const,
  },
  remediations: {
    all: ['remediations'] as const,
    detail: (id: string) => ['remediations', 'detail', id] as const,
    pullRequest: (id: string) => ['remediations', 'pull-request', id] as const,
  },
  /** Incident analysis jobs ("Explain with AI"); SSE `analysis.updated` invalidates the named one. */
  analyses: {
    all: ['analyses'] as const,
    detail: (id: string) => ['analyses', 'detail', id] as const,
  },
  /** Approved fixes and what may be changed; SSE `fix.updated` invalidates them all. */
  fixes: {
    all: ['fixes'] as const,
    policy: () => ['fixes', 'policy'] as const,
    list: (filters: object) => ['fixes', 'list', filters] as const,
    detail: (id: string) => ['fixes', 'detail', id] as const,
  },
  /** Stored Kubernetes Events; no SSE type exists, so these poll. */
  events: {
    all: ['events'] as const,
    list: (params: object) => ['events', 'list', params] as const,
    detail: (id: string) => ['events', 'detail', id] as const,
  },
  /** Core's `/readyz` checks (Settings, System health); polled, never invalidated by SSE events. */
  health: ['health', 'readyz'] as const,
  audit: {
    all: ['audit'] as const,
    list: (params: object) => ['audit', 'list', params] as const,
  },
};
