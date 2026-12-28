import { Button, Column, Form, Grid, InlineLoading, Link, Select, SelectItem, TextInput } from '@carbon/react';
import { useMemo, useState, type FormEvent } from 'react';
import { Link as RouterLink, useSearchParams } from 'react-router';

import { useWriteAccess } from '../../api/access';
import { describeError, isApiError } from '../../api/client';
import { useAssessment, useAssessments, useCreateAssessment, useKbEntries, useOverview } from '../../api/hooks';
import type { Assessment, AssessmentDetail, SeverityCounts } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList } from '../../components/data/KeyValueList';
import { KpTable } from '../../components/data/KpTable';
import { Section } from '../../components/data/Section';
import { EmptyState, Loading, Loads, NotReported, TableLoading } from '../../components/data/states';
import { Num } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { SEVERITIES } from '../../components/status/severity';
import { StateLabel } from '../../components/status/StateLabel';
import { PageHeader } from '../../components/shell/PageHeader';
import { assessmentHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { AssessmentFindings } from './AssessmentFindings';
import { assessmentState } from './assessmentState';
import { CoverageNotes } from './CoverageNotes';
import { KubectlAlternative } from './KubectlAlternative';
import { TARGET_VERSION_PATTERN, targetVersionOptions } from './readinessModel';

function SummaryCell({ summary }: { summary: SeverityCounts | null | undefined }) {
  if (!summary) return <NotReported>No results yet</NotReported>;
  const present = SEVERITIES.filter((s) => summary[s] > 0);
  if (present.length === 0) return <span className="kp-muted">No findings</span>;
  return (
    <ul className="kp-inline-list" aria-label="Findings by severity">
      {present.map((s) => (
        <li key={s}>
          <SeverityLabel severity={s}>{`${summary[s]} ${s}`}</SeverityLabel>
        </li>
      ))}
    </ul>
  );
}

function AssessmentDetails({ assessment, now }: { assessment: AssessmentDetail; now: number }) {
  const phase = assessmentState(assessment.phase);
  const running = assessment.phase === 'Pending' || assessment.phase === 'Running';
  return (
    <>
      {running ? <InlineLoading status="active" description="Analyzing the latest cluster snapshot" /> : null}
      {assessment.phase === 'Failed' ? (
        <Notice kind="error" title="The assessment failed" body={assessment.message ?? 'Core gave no reason.'} />
      ) : null}
      <KeyValueList
        items={[
          { label: 'Phase', value: <StateLabel {...phase} /> },
          { label: 'Upgrade', value: `${assessment.current_version ?? 'unknown'} → ${assessment.target_version}` },
          {
            label: 'Scope',
            value: assessment.scope === 'namespaces' ? `Namespaces: ${assessment.namespaces.join(', ')}` : 'Whole cluster',
          },
          { label: 'Readiness rules', value: assessment.include_readiness ? 'Included' : 'Not included' },
          { label: 'Snapshot', value: assessment.snapshot_id ? <code className="kp-code">{assessment.snapshot_id}</code> : null },
          { label: 'KB version', value: assessment.kb_version ? <code className="kp-code">{assessment.kb_version}</code> : null },
          { label: 'Runs', value: assessment.runs },
          {
            label: 'Completed',
            value: assessment.completed_at ? <Timestamp iso={assessment.completed_at} relativeTo={now} /> : null,
          },
        ]}
      />
      <h3 className="kp-subheading">Coverage</h3>
      <CoverageNotes coverage={assessment.coverage} errors={assessment.errors} />
      <h3 className="kp-subheading">Findings</h3>
      <AssessmentFindings key={assessment.id} assessmentId={assessment.id} findings={assessment.findings} />
    </>
  );
}

function AssessmentPanel({ id, justCreated, now }: { id: string; justCreated: boolean; now: number }) {
  const query = useAssessment(id, { justCreated });
  const missing = isApiError(query.error) && query.error.notFound && !query.data;
  return (
    <Section id="assessment" title={`Assessment ${id}`}>
      {missing ? (
        <Notice kind="error" title="Assessment not found" body={`Core has no assessment ${id}. ${describeError(query.error)}`} />
      ) : (
        <DataNotices query={query} what="this assessment" />
      )}
      <Loads
        pending={query.isPending}
        skeleton={
          // While a just-created assessment 404s, the query stays pending and retries (useAssessment).
          <Loading what={`assessment ${id}`}>
            {justCreated ? (
              <InlineLoading status="active" description="Waiting for core's controller to pick up the assessment" />
            ) : undefined}
          </Loading>
        }
      >
        {query.data ? (
          <AssessmentDetails assessment={query.data} now={now} />
        ) : null}
      </Loads>
    </Section>
  );
}

const LIST_COLUMNS = ['Assessment', 'Target', 'Phase', 'Findings', 'Runs', 'Updated'];

/**
 * Route `/readiness`: run an upgrade assessment for a target version, list assessments, and show
 * the selected one's findings and coverage. In auth mode `none` core refuses writes; the page then
 * says so and offers the kubectl equivalent.
 */
export function ReadinessView() {
  const [params, setParams] = useSearchParams();
  const overview = useOverview();
  const kb = useKbEntries();
  const assessments = useAssessments();
  const create = useCreateAssessment();
  const { writes } = useWriteAccess();
  const now = useNow(10_000);
  const [createdId, setCreatedId] = useState<string | null>(null);
  const [chosen, setChosen] = useState('');

  const items = useMemo(
    () => [...(assessments.data?.items ?? [])].sort((a, b) => b.created_at.localeCompare(a.created_at)),
    [assessments.data],
  );
  const options = useMemo(
    () =>
      targetVersionOptions(
        overview.data?.cluster.version,
        kb.data?.items,
        items.map((a) => a.target_version),
      ),
    [overview.data, kb.data, items],
  );
  const target = chosen || options[0] || '';
  const validTarget = TARGET_VERSION_PATTERN.test(target);
  const writesOff = writes === 'disabled' || (isApiError(create.error) && create.error.writesDisabled);
  const selectedId = params.get('assessment') ?? items[0]?.id ?? null;

  function run(event: FormEvent) {
    event.preventDefault();
    if (!validTarget || writesOff) return;
    create.mutate(
      { target_version: target, scope: 'cluster' },
      {
        onSuccess: ({ id }) => {
          setCreatedId(id);
          setParams({ assessment: id });
        },
      },
    );
  }

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Upgrade readiness"
          description="Predicted upgrade breakage for a target version, from the cluster's configuration, before you upgrade."
        />

        <Section id="run" title="Run an assessment">
          <Form className="kp-run-form" onSubmit={run} aria-label="Run an assessment">
            {options.length > 0 ? (
              <Select
                id="kp-target-version"
                labelText="Target version"
                helperText={
                  overview.data?.cluster.version
                    ? `The cluster runs ${overview.data.cluster.version}.`
                    : 'Versions the knowledge base covers.'
                }
                value={target}
                onChange={(e) => setChosen(e.target.value)}
              >
                {options.map((v) => (
                  <SelectItem key={v} value={v} text={v} />
                ))}
              </Select>
            ) : (
              <TextInput
                id="kp-target-version"
                labelText="Target version"
                placeholder="1.24"
                helperText="Kubernetes minor version, such as 1.24."
                value={chosen}
                invalid={chosen !== '' && !validTarget}
                invalidText="Use the form 1.NN, such as 1.24."
                onChange={(e) => setChosen(e.target.value.trim())}
              />
            )}
            <Button
              type="submit"
              kind="primary"
              size="md"
              disabled={!validTarget || writesOff || create.isPending}
              className="kp-run-form__submit"
            >
              {create.isPending ? 'Starting…' : 'Run assessment'}
            </Button>
          </Form>

          {writesOff ? (
            <>
              <Notice
                kind="warning"
                title="Writes are disabled in this auth mode"
                body="Core runs with dashboard.auth.mode none, which makes the dashboard read-only, so it can't start an assessment. Create the UpgradeAssessment with kubectl instead, or switch core to token or oidc auth."
              />
              {validTarget ? <KubectlAlternative target={target} /> : null}
            </>
          ) : create.isError ? (
            <Notice kind="error" title="Could not start the assessment" body={describeError(create.error)} />
          ) : create.isSuccess ? (
            <Notice
              kind="info"
              title="Assessment requested"
              body={`Core accepted ${create.data.id}; its controller runs it now and the results appear below.`}
            />
          ) : null}
        </Section>

        <Section id="assessments" title="Assessments">
          <DataNotices query={assessments} what="the assessments" />
          <Loads pending={assessments.isPending} skeleton={<TableLoading what="assessments" columns={LIST_COLUMNS} rows={3} />}>
            {assessments.data ? (
              <KpTable<Assessment>
                label="Assessments"
                cardsBelowMd
                live={{ noun: 'assessment' }}
                rows={items}
                rowKey={(a) => a.id}
                isSelected={(a) => a.id === selectedId}
                columns={[
                  {
                    key: 'id',
                    header: 'Assessment',
                    sortValue: (a) => a.id,
                    render: (a) => (
                      <Link
                        as={RouterLink}
                        to={assessmentHref(a.id)}
                        aria-current={a.id === selectedId ? 'true' : undefined}
                        className="kp-code"
                      >
                        {a.id}
                      </Link>
                    ),
                  },
                  { key: 'target', header: 'Target', sortValue: (a) => a.target_version, render: (a) => a.target_version },
                  {
                    key: 'phase',
                    header: 'Phase',
                    sortValue: (a) => a.phase,
                    render: (a) => <StateLabel {...assessmentState(a.phase)} />,
                  },
                  { key: 'summary', header: 'Findings', render: (a) => <SummaryCell summary={a.summary} /> },
                  { key: 'runs', header: 'Runs', sortValue: (a) => a.runs, render: (a) => <Num value={a.runs} /> },
                  {
                    key: 'updated',
                    header: 'Updated',
                    sortValue: (a) => a.updated_at,
                    render: (a) => <Timestamp iso={a.updated_at} relativeTo={now} />,
                  },
                ]}
                empty={
                  <EmptyState title="No assessments yet">
                    Run one above, or create an UpgradeAssessment object with kubectl.
                  </EmptyState>
                }
              />
            ) : null}
          </Loads>
        </Section>

        {selectedId ? <AssessmentPanel id={selectedId} justCreated={selectedId === createdId} now={now} /> : null}
      </Column>
    </Grid>
  );
}
