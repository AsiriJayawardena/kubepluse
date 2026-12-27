import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { never, problem } from '../../test/api';
import type { Finding } from '../../api/types';
import { assessmentDetailFixture, assessmentFixture, criticalFinding, kbEntry, pdbFinding } from '../../test/fixtures';
import { renderRoute, renderWritable } from '../../test/render';

function findingsTable() {
  return screen.findByRole('table', { name: /^Findings for assessment/ });
}

/** The target select's values, once the cluster version and KB have loaded (a text input until then). */
async function targetOptions(): Promise<string[]> {
  let values: string[] = [];
  await waitFor(() => {
    const select = screen.getByLabelText('Target version');
    if (!(select instanceof HTMLSelectElement)) throw new Error('still a text input');
    values = [...select.options].map((o) => o.value);
    expect(values.length).toBeGreaterThan(1);
  });
  return values;
}

describe('ReadinessView', () => {
  it('offers target versions above the cluster version from the KB', async () => {
    renderWritable('/readiness');
    expect(await targetOptions()).toEqual(['1.24', '1.25']);
    expect(screen.getByText('The cluster runs v1.23.17.')).toBeInTheDocument();
  });

  it('lists assessments and opens the newest one, with its findings and coverage', async () => {
    renderWritable('/readiness');

    const list = await screen.findByRole('table', { name: 'Assessments' });
    expect(within(list).getByRole('link', { name: 'to-1-24' })).toHaveAttribute('aria-current', 'true');
    expect(within(list).getByRole('link', { name: 'to-1-25' })).not.toHaveAttribute('aria-current');
    expect(within(list).getAllByText('Completed')).toHaveLength(2);

    expect(screen.getByRole('heading', { name: 'Assessment to-1-24' })).toBeInTheDocument();
    const table = await findingsTable();
    // The KB entry's title links to the finding; its id sits below in Plex Mono.
    expect(await within(table).findByRole('link', { name: kbEntry.title })).toHaveAttribute('href', '/findings/f_9c2e1a7b4d3f5a60');
    expect(within(table).getByText('k8s-1.24-kubeadm-master-label-removed')).toHaveClass('kp-code');
    expect(within(table).getByText('Critical')).toBeInTheDocument();
    expect(within(table).getByText('spec.peerSelector')).toBeInTheDocument();
    expect(screen.getByText('Showing 2 of 3 findings.')).toBeInTheDocument();

    expect(
      screen.getByText('16 KB entries apply to this upgrade: 15 evaluated, 2 fired, 1 need a manual check and 0 were skipped.'),
    ).toBeInTheDocument();
    expect(screen.getByText('k8s-1.24-manual-review')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Could not check (1 object)' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Node worker-1' })).toHaveAttribute('href', '/nodes/worker-1');
  });

  it('filters findings by severity, namespace, kind and status', async () => {
    const { user } = renderWritable('/readiness');
    const table = await findingsTable();
    // Each row's KB id: the mono id under the title (or in the link when the KB has no title).
    const kbIds = () =>
      within(table)
        .queryAllByRole('link')
        .map((a) => a.closest('.kp-finding-name')?.querySelector('code')?.textContent);

    await user.selectOptions(screen.getByLabelText('Severity'), 'critical');
    expect(kbIds()).toEqual(['k8s-1.24-kubeadm-master-label-removed']);

    await user.selectOptions(screen.getByLabelText('Severity'), 'all');
    await user.selectOptions(screen.getByLabelText('Namespace'), 'shop');
    expect(kbIds()).toEqual(['readiness-pdb-blocks-drain']);

    await user.selectOptions(screen.getByLabelText('Namespace'), 'all');
    await user.selectOptions(screen.getByLabelText('Status'), 'all');
    expect(kbIds()).toHaveLength(3);
    expect(within(table).getByText('Resolved')).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText('Kind'), 'Node');
    expect(kbIds()).toEqual(['k8s-1.24-dockershim-removed']);
  });

  it('opens the assessment named in the URL', async () => {
    renderWritable('/readiness?assessment=to-1-25');
    expect(await screen.findByRole('heading', { name: 'Assessment to-1-25' })).toBeInTheDocument();
    expect(await screen.findByText('This assessment found nothing to fix for its target version.')).toBeInTheDocument();
  });

  it('says when the assessment in the URL does not exist', async () => {
    renderWritable('/readiness?assessment=nope');
    expect(await screen.findByText('Assessment not found')).toBeInTheDocument();
  });

  it('explains a 403 in auth mode none, disables the action and offers the kubectl alternative', async () => {
    const { user, api } = renderWritable('/readiness');
    await screen.findByRole('table', { name: 'Assessments' });
    const run = screen.getByRole('button', { name: 'Run assessment' });

    await user.click(run);

    const notice = await screen.findByText('Writes are disabled in this auth mode');
    expect(notice.closest('[role="alert"]')).toHaveTextContent('dashboard.auth.mode none');
    expect(api.callsTo('POST', '/api/v1/assessments')).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Run assessment' })).toBeDisabled();

    const snippet = screen.getByText((_, el) => el?.tagName === 'CODE' && /kubectl apply -f -/.test(el.textContent ?? ''));
    expect(snippet.textContent).toContain('kind: UpgradeAssessment');
    expect(snippet.textContent).toContain('targetVersion: "1.24"');
    expect(snippet.textContent).toContain('name: to-1-24');
  });

  it('disables Run assessment from the start once writes are known to be disabled', async () => {
    // The default core is in auth mode none and says so in GET /about; nobody has to try first.
    const { api } = renderRoute('/readiness');
    await screen.findByRole('table', { name: 'Assessments' });
    expect(await screen.findByText('Writes are disabled in this auth mode')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Run assessment' })).toBeDisabled();
    expect(api.callsTo('POST', '/api/v1/assessments')).toHaveLength(0);
  });

  it('runs an assessment when writes are allowed and opens it', async () => {
    const { user, api } = renderWritable('/readiness', {
      api: {
        'POST /api/v1/assessments': { status: 202, body: { id: 'ua-1-25-abcd' } },
        'GET /api/v1/assessments/ua-1-25-abcd': {
          body: { ...assessmentFixture, id: 'ua-1-25-abcd', target_version: '1.25', phase: 'Running', summary: null, coverage: null, findings: [] },
        },
      },
    });
    await screen.findByRole('table', { name: 'Assessments' });
    await targetOptions();

    await user.selectOptions(screen.getByLabelText('Target version'), '1.25');
    await user.click(screen.getByRole('button', { name: 'Run assessment' }));

    expect(await screen.findByText('Assessment requested')).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'Assessment ua-1-25-abcd' })).toBeInTheDocument();
    expect(await screen.findByText('Analyzing the latest cluster snapshot')).toBeInTheDocument();
    expect(screen.getByText('Coverage not reported yet')).toBeInTheDocument();
    const [call] = api.mock.calls.filter(([, init]) => init?.method === 'POST');
    expect(JSON.parse(String(call?.[1]?.body))).toEqual({ target_version: '1.25', scope: 'cluster' });
  });

  it('shows other write errors as errors', async () => {
    const { user } = renderWritable('/readiness', {
      api: { 'POST /api/v1/assessments': problem(503, 'crd-not-installed', 'the UpgradeAssessment CRD is not installed') },
    });
    await screen.findByRole('table', { name: 'Assessments' });
    await user.click(screen.getByRole('button', { name: 'Run assessment' }));

    expect(await screen.findByText('Could not start the assessment')).toBeInTheDocument();
    expect(screen.getByText(/the UpgradeAssessment CRD is not installed/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Run assessment' })).toBeEnabled();
  });

  it('shows loading, empty and error states for the list', async () => {
    const loading = renderWritable('/readiness', { api: { 'GET /api/v1/assessments': never } });
    expect(await screen.findByRole('status', { name: 'Loading assessments' })).toBeInTheDocument();
    loading.unmount();

    const empty = renderWritable('/readiness', { api: { 'GET /api/v1/assessments': { body: { items: [], next_cursor: null } } } });
    expect(await screen.findByText('No assessments yet')).toBeInTheDocument();
    empty.unmount();

    renderWritable('/readiness', { api: { 'GET /api/v1/assessments': problem(500, null, 'boom') } });
    expect(await screen.findByText('Could not load the assessments')).toBeInTheDocument();
  });
});

function nodeFinding(name: string): Finding {
  return {
    ...criticalFinding,
    id: `f_containerd_${name}`,
    kb_id: 'k8s-1.34-containerd-v1-support-ending',
    severity: 'low',
    category: 'deprecation_warning',
    object: { apiVersion: 'v1', kind: 'Node', namespace: null, name },
    field: 'status.nodeInfo.containerRuntimeVersion',
    message: `Node ${name} reports container runtime containerd://1.7.18. Kubernetes 1.34 still supports containerd 1.x, but v1.35 is the last release that will.`,
  };
}

function withFindings(findings: Finding[], coverage?: unknown) {
  return {
    'GET /api/v1/assessments/:id': { body: { ...assessmentDetailFixture, findings, ...(coverage ? { coverage } : {}) } },
  };
}

describe('ReadinessView: findings presentation', () => {
  it('groups findings with the same KB entry and message into one row that expands to each object', async () => {
    const findings = [pdbFinding, nodeFinding('cp-1'), nodeFinding('worker-1'), nodeFinding('worker-2')];
    const { user } = renderWritable('/readiness', { api: withFindings(findings) });
    const table = await findingsTable();

    expect(within(table).getByText('Affects 3 nodes')).toBeInTheDocument();
    // The group's message names no single node.
    expect(within(table).getByText(/Node ‹name› reports container runtime/)).toBeInTheDocument();
    const expand = within(table).getByRole('button', { name: 'Show the 3 nodes' });
    expect(expand).toHaveAttribute('aria-expanded', 'false');

    await user.click(expand);
    const group = within(table).getByRole('list', { name: /Findings in this group/ });
    expect(within(group).getByRole('link', { name: 'Node worker-1' })).toHaveAttribute('href', '/findings/f_containerd_worker-1');

    await user.click(screen.getByRole('checkbox', { name: /Group similar findings/ }));
    expect(within(table).queryByText('Affects 3 nodes')).toBeNull();
    expect(within(table).getAllByText('Node worker-2', { exact: false }).length).toBeGreaterThan(0);
  });

  it('shows an em dash, not "None", for a finding with no field, even when the field is the text "None"', async () => {
    renderWritable('/readiness', { api: withFindings([pdbFinding, { ...pdbFinding, id: 'f_literal_none', field: 'None', object: { ...pdbFinding.object, name: 'other' } }]) });
    const table = await findingsTable();

    await waitFor(() => expect(within(table).getAllByText('—')).toHaveLength(2));
    expect(within(table).getAllByText('No field')).toHaveLength(2);
    expect(within(table).queryByText('None')).toBeNull();
  });

  it('shows two lines of a long message with More, which shows all of it', async () => {
    const long = `${pdbFinding.message} Blocked nodes and pods: worker-1: shop/pinned-0, worker-2: shop/pinned-1, worker-3: shop/pinned-2.`;
    const { user } = renderWritable('/readiness', { api: withFindings([{ ...pdbFinding, message: long }]) });
    const table = await findingsTable();

    const more = within(table).getByRole('button', { name: 'More' });
    expect(within(table).getByText(long)).toHaveClass('kp-clamp');
    await user.click(more);
    expect(within(table).getByText(long)).not.toHaveClass('kp-clamp');
    expect(within(table).getByRole('button', { name: 'Less' })).toHaveAttribute('aria-expanded', 'true');
  });

  it('describes a not-applicable entry in plain words, with the raw condition behind a disclosure', async () => {
    const reason =
      'when_detected: no workload matches DaemonSet name=calico-node container=calico-node image_regex=calico/node:v?\\d+\\.\\d+\\.\\d+';
    const coverage = { ...(assessmentFixture.coverage as object), not_applicable: [{ kb_id: 'addon-calico-kernel-minimum', reason }] };
    const { user } = renderWritable('/readiness', { api: withFindings([criticalFinding], coverage) });

    expect(await screen.findByText("Not applicable: Calico isn't detected (no calico-node DaemonSet found).")).toBeInTheDocument();
    expect(screen.queryByText(reason)).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Show condition' }));
    expect(screen.getByText(reason)).toBeInTheDocument();
  });

  it('shows coverage as counts, with the sentence kept for screen readers', async () => {
    renderWritable('/readiness');
    await findingsTable();
    const sentence = screen.getByText(/16 KB entries apply to this upgrade/);
    expect(sentence).toHaveClass('kp-visually-hidden');
    const counts = document.querySelector('.kp-stats__list');
    expect(counts).toHaveAttribute('aria-hidden', 'true');
    expect(counts).toHaveTextContent('Applicable16');
    expect(counts).toHaveTextContent('Fired2');
  });
});
