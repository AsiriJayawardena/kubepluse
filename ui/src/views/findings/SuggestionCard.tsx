import { InlineLoading, Link } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import { isActiveJob, useRemediation } from '../../api/hooks/remediations';
import type { PackSummary, Remediation, Suggestion } from '../../api/types';
import { KeyValueList } from '../../components/data/KeyValueList';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { StateLabel, type StateKind } from '../../components/status/StateLabel';
import { formatPercent } from '../../lib/format';
import { packAnchor, suggestionAnchor } from './anchors';
import { PatchView } from './PatchView';
import { PullRequestSection } from './PullRequestSection';
import { UnsafeFlags, ValidationReportView } from './ValidationReportView';

const JOB_STATE: Readonly<Record<Remediation['state'], { state: StateKind; label: string }>> = {
  queued: { state: 'progress', label: 'Queued' },
  running: { state: 'progress', label: 'Running' },
  completed: { state: 'ok', label: 'Completed' },
  failed: { state: 'failed', label: 'Failed' },
};

/** A pack item as a job stores it (id, kind and source; never its text). */
export interface CitedItem {
  id: string;
  kind: string;
  source: string;
}

/**
 * Citation chips (F1, K1, G1, ...), each linking to the pack item it names: by default its entry in
 * the job's pack list; `hrefFor` can send an item elsewhere (an incident's change item to its entry
 * under Linked changes).
 */
export function Citations({
  citations,
  pack,
  jobId,
  hrefFor,
  label = 'Citations',
}: {
  citations: readonly string[];
  pack: { items: readonly CitedItem[] } | null | undefined;
  jobId: string;
  hrefFor?: (item: CitedItem) => string | null;
  label?: string;
}) {
  if (citations.length === 0) return <span className="kp-muted">No citations</span>;
  const items = new Map((pack?.items ?? []).map((item) => [item.id, item]));
  return (
    <ul className="kp-chips" aria-label={label}>
      {citations.map((id) => {
        const item = items.get(id);
        return (
          <li key={id}>
            {item ? (
              <a className="kp-chip" href={hrefFor?.(item) ?? `#${packAnchor(jobId, id)}`} title={`${item.kind}: ${item.source}`}>
                {id}
                <span className="kp-visually-hidden">
                  , {item.kind}: {item.source}
                </span>
              </a>
            ) : (
              <span className="kp-chip kp-chip--unknown" title="Not in the evidence pack">
                {id}
                <span className="kp-visually-hidden">, not in the evidence pack</span>
              </span>
            )}
          </li>
        );
      })}
    </ul>
  );
}

/** The evidence items sent to the model (ids and sources; core never stores their text). */
function PackItems({ pack, jobId }: { pack: PackSummary; jobId: string }) {
  if (pack.items.length === 0) return null;
  return (
    <details className="kp-pack">
      <summary>Evidence sent to the model ({pack.items.length} items)</summary>
      <p className="kp-muted">Redacted before sending. Core keeps each item's id and source, not its text.</p>
      <ul className="kp-pack__items">
        {pack.items.map((item) => (
          <li key={item.id} id={packAnchor(jobId, item.id)} className="kp-pack__item" tabIndex={-1}>
            <code className="kp-code">{item.id}</code> <span className="kp-muted">{item.kind}</span> {item.source}
          </li>
        ))}
      </ul>
    </details>
  );
}

function SuggestionBody({ job, suggestion }: { job: Remediation; suggestion: Suggestion }) {
  const unsafe = job.validation?.unsafe ?? [];
  const insufficient = suggestion.status === 'insufficient_context';
  return (
    <>
      <UnsafeFlags flags={unsafe} />
      {insufficient ? (
        <Notice
          kind="info"
          title="Not enough context for a safe patch"
          body="The model said the evidence it was given does not support a patch, so it proposed none. Follow the knowledge base entry above, or ask again once more of the cluster state is available."
          onLayer
        />
      ) : null}
      <KeyValueList
        items={[
          { label: 'Summary', value: suggestion.summary },
          { label: 'Probable cause', value: suggestion.probable_cause },
          ...(insufficient
            ? []
            : [
                { label: 'Risk of applying', value: suggestion.risk_of_applying },
                { label: 'Rollback', value: suggestion.rollback },
              ]),
          { label: 'Confidence', value: formatPercent(suggestion.confidence) },
          {
            label: 'Assumptions',
            value:
              suggestion.assumptions.length > 0 ? (
                <ul className="kp-code-list">
                  {suggestion.assumptions.map((a) => (
                    <li key={a}>{a}</li>
                  ))}
                </ul>
              ) : (
                <span className="kp-muted">None stated</span>
              ),
          },
          { label: 'Citations', value: <Citations citations={suggestion.citations} pack={job.pack} jobId={job.id} /> },
        ]}
      />
      {suggestion.patch ? (
        <div className="kp-suggestion__part">
          <h4 className="kp-suggestion__heading">Suggested patch</h4>
          <PatchView patch={suggestion.patch} />
        </div>
      ) : null}
    </>
  );
}

/**
 * One remediation job: its state (live from SSE, with a poll fallback while it is active), then
 * the suggestion, its citations, the validation report and the evidence pack. Advice only.
 */
export function SuggestionCard({ job: listed }: { job: Remediation }) {
  const live = useRemediation(listed.id, isActiveJob(listed.state));
  // While the list still says queued or running, the job's own endpoint is the fresher source.
  const job = isActiveJob(listed.state) && live.data ? live.data : listed;
  const status = JOB_STATE[job.state];
  const suggestion = job.suggestion ?? null;

  return (
    <article id={suggestionAnchor(job.id)} className="kp-suggestion" aria-label={`Suggestion ${job.id}`}>
      <div className="kp-suggestion__head">
        <StateLabel {...status} />
        <span className="kp-muted">
          <Timestamp iso={job.created_at} /> · {job.model || job.provider} · {job.grounded ? 'grounded' : 'ungrounded'} · prompt{' '}
          <code className="kp-code">{job.prompt_version}</code>
        </span>
      </div>

      {isActiveJob(job.state) ? (
        <InlineLoading
          status="active"
          description={job.state === 'queued' ? 'Waiting to start' : 'Building the evidence and asking the model'}
        />
      ) : job.state === 'failed' ? (
        <Notice kind="error" title="No suggestion was produced" body={job.error ?? 'Core recorded no reason.'} onLayer />
      ) : suggestion ? (
        <SuggestionBody job={job} suggestion={suggestion} />
      ) : (
        <Notice
          kind="warning"
          title="The answer was not usable"
          body="The model's answer did not match the expected format, so there is no suggestion to show. The validation steps say why."
          onLayer
        />
      )}

      {job.validation ? (
        <div className="kp-suggestion__part">
          <h4 className="kp-suggestion__heading">Validation</h4>
          <ValidationReportView report={job.validation} hideUnsafe />
        </div>
      ) : null}

      <PullRequestSection job={job} />

      {job.pack ? <PackItems pack={job.pack} jobId={job.id} /> : null}

      {job.provider_calls > 0 ? (
        <p className="kp-muted">
          {job.provider_calls} provider {job.provider_calls === 1 ? 'call' : 'calls'} recorded.{' '}
          <Link as={RouterLink} to={`/audit?suggestion=${encodeURIComponent(job.id)}`}>
            View in the audit log
          </Link>
        </p>
      ) : null}
    </article>
  );
}
