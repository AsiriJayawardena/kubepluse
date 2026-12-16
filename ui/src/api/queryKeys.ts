/**
 * TanStack Query keys. Hierarchical, so SSE events can invalidate a whole resource (`nodes.all`)
 * or one item (`nodes.detail(name)`); see src/sse/invalidation.ts.
 */
export const queryKeys = {
  overview: ['overview'] as const,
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
  },
  // Resources whose endpoints land later (docs/specs/api.md, "Phasing"). Their SSE events already
  // have invalidation rules.
  rollouts: { all: ['rollouts'] as const },
  incidents: { all: ['incidents'] as const },
  detections: {
    all: ['detections'] as const,
    list: (filters: object) => ['detections', 'list', filters] as const,
    feed: (windowHours: number) => ['detections', 'feed', windowHours] as const,
    detail: (id: string) => ['detections', 'detail', id] as const,
  },
  remediations: {
    all: ['remediations'] as const,
    detail: (id: string) => ['remediations', 'detail', id] as const,
  },
  audit: {
    all: ['audit'] as const,
    list: (params: object) => ['audit', 'list', params] as const,
  },
};
