import { CodeSnippet, InlineLoading, Link, Tag } from '@carbon/react';
import { useId } from 'react';
import { Link as RouterLink } from 'react-router';

import { describeError, isApiError } from '../../api/client';
import { isActiveAnalysis, useAnalysis } from '../../api/hooks/analyses';
import type { AnalysisAction, AnalysisCheck, AnalysisJob, DroppedAction, IncidentAnalysis, IncidentPackSummary } from '../../api/types';
import { KeyValueList } from '../../components/data/KeyValueList';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { StateLabel, type StateKind } from '../../components/status/StateLabel';
import { packAnchor } from '../findings/anchors';
import { Citations, type CitedItem } from '../findings/SuggestionCard';
import { UnsafeFlags, ValidationReportView } from '../findings/ValidationReportView';
import {
  ACTION_KIND_LABEL,
  analysisAnchor,
  analysisJobView,
  analysisTriggerText,
  changeIdOfItem,
  hasGaps,
  isStandIn,
  PACK_KIND_LABEL,
  packGaps,
  sandboxNote,
} from './analysisModel';
import { changeAnchor, formatConfidence, sentence } from './incidentModel';

/** Where a citation chip goes: a change item to its entry under Linked changes, when it is on the page. */
type HrefFor = (item: CitedItem) => string | null;

function targetLabel(target: NonNullable<AnalysisAction['patch']>['target']): string {
  return `${target.kind} ${target.namespace ? `${target.namespace}/` : ''}${target.name}`;
}

const PATCH_FORMAT_LABEL: Readonly<Record<NonNullable<AnalysisAction['patch']>['format'], string>> = {
  'json-patch': 'JSON Patch',
  'strategic-merge': 'strategic merge patch',
  manifest: 'replacement manifest',
};

const CHECK_LABEL: Readonly<Record<AnalysisCheck['name'], string>> = {
  schema: 'Schema',
  citations: 'Citations',
};

const CHECK_STATE: Readonly<Record<AnalysisCheck['status'], { state: StateKind; label: string }>> = {
  pass: { state: 'ok', label: 'passed' },
  fail: { state: 'failed', label: 'failed' },
  skipped: { state: 'unknown', label: 'skipped' },
};

/** The answer checks (schema, citations), each with its result and detail. */
function AnswerChecks({ checks }: { checks: readonly AnalysisCheck[] }) {
  return (
    <div className="kp-analysis__part">
      <h3 className="kp-analysis__heading">Answer checks</h3>
      <ul className="kp-analysis__checks" aria-label="Answer checks">
        {checks.map((check) => (
          <li key={check.name} className="kp-cell-stack">
            <StateLabel state={CHECK_STATE[check.status].state} label={`${CHECK_LABEL[check.name]} check ${CHECK_STATE[check.status].label}`} />
            {check.detail ? <span className="kp-muted kp-analysis__detail">{check.detail}</span> : null}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The evidence items sent to the model (ids, kinds and sources; core never stores their text). */
function PackItems({ pack, jobId, onPage }: { pack: IncidentPackSummary; jobId: string; onPage: ReadonlySet<string> }) {
  if (pack.items.length === 0) return null;
  return (
    <details className="kp-pack">
      <summary>Evidence sent to the model ({pack.items.length} items)</summary>
      <p className="kp-muted">Redacted before sending. Core keeps each item&apos;s id, kind and source, not its text.</p>
      <ul className="kp-pack__items" aria-label="Evidence items">
        {pack.items.map((item) => {
          const change = changeIdOfItem(item);
          return (
            <li key={item.id} id={packAnchor(jobId, item.id)} className="kp-pack__item" tabIndex={-1}>
              <code className="kp-code">{item.id}</code> <span className="kp-muted">{PACK_KIND_LABEL[item.kind] ?? item.kind}</span>{' '}
              <span className="kp-analysis__source">{item.source}</span>
              {change && onPage.has(change) ? (
                <>
                  {' '}
                  <Link href={`#${changeAnchor(change)}`} aria-label={`Go to the linked change ${change}`}>
                    Go to the linked change
                  </Link>
                </>
              ) : null}
            </li>
          );
        })}
      </ul>
    </details>
  );
}

/** One checked action: what to do, why, how it was checked, and the patch to copy. Never applied. */
function ActionItem({ action, n, job, hrefFor, onPage }: { action: AnalysisAction; n: number; job: AnalysisJob; hrefFor: HrefFor; onPage: ReadonlySet<string> }) {
  const headingId = useId();
  const patch = action.patch ?? null;
  const validation = action.validation ?? null;
  const computed = action.kind === 'rollback' && action.patch_source === 'computed';
  return (
    <li className="kp-analysis-action" aria-labelledby={headingId}>
      <h4 id={headingId} className="kp-analysis-action__title">
        Action {n}: {ACTION_KIND_LABEL[action.kind]}
      </h4>
      <p className="kp-analysis-action__description">{action.description}</p>
      {computed && action.change_id ? (
        <p className="kp-analysis-action__source">
          Computed from change record{' '}
          {onPage.has(action.change_id) ? <Link href={`#${changeAnchor(action.change_id)}`}>{action.change_id}</Link> : <Mono>{action.change_id}</Mono>}
          <span className="kp-muted">. KubePulse wrote this patch from the record; the model only chose to roll back.</span>
        </p>
      ) : action.patch_source === 'model' ? (
        <p className="kp-analysis-action__source">
          Patch written by the model<span className="kp-muted">. KubePulse checked it below but did not write it.</span>
        </p>
      ) : action.kind === 'manual' ? (
        <StateLabel state="unknown" label="Text only: not validated" />
      ) : null}
      <KeyValueList
        label={`Action ${n}`}
        items={[
          { label: 'Risk', value: action.risk || <span className="kp-muted">Not stated</span> },
          { label: 'Undo', value: action.undo || <span className="kp-muted">Not stated</span> },
          { label: 'Citations', value: <Citations citations={action.citations} pack={job.pack} jobId={job.id} hrefFor={hrefFor} label={`Citations, action ${n}`} /> },
        ]}
      />
      {validation ? <UnsafeFlags flags={validation.unsafe} /> : null}
      {action.notes.length > 0 ? (
        <>
          <h5 className="kp-rollback__label">Notes</h5>
          <ul className="kp-notes-list">
            {action.notes.map((note) => (
              <li key={note}>{sentence(note)}</li>
            ))}
          </ul>
        </>
      ) : null}
      {patch ? (
        <>
          <h5 className="kp-rollback__label">Patch</h5>
          <p className="kp-rollback__target">
            Target: <code className="kp-code">{targetLabel(patch.target)}</code>{' '}
            <span className="kp-muted">
              ({patch.target.apiVersion}, {PATCH_FORMAT_LABEL[patch.format]})
            </span>
          </p>
          <div className="kp-analysis__code">
            <CodeSnippet
              type="multi"
              feedback="Copied"
              copyButtonDescription={`Copy the patch of action ${n}`}
              aria-label={`Patch of action ${n} for ${targetLabel(patch.target)}`}
            >
              {JSON.stringify(patch.body, null, 2)}
            </CodeSnippet>
          </div>
        </>
      ) : null}
      {validation ? (
        <>
          <h5 className="kp-rollback__label">Validation</h5>
          <ValidationReportView report={validation} hideUnsafe label={`Validation steps, action ${n}`} stepNote={sandboxNote} cardsBelowMd />
        </>
      ) : null}
    </li>
  );
}

function DroppedActions({ dropped }: { dropped: readonly DroppedAction[] }) {
  if (dropped.length === 0) return null;
  return (
    <div className="kp-analysis__part">
      <h3 className="kp-analysis__heading">Dropped actions</h3>
      <p className="kp-muted">The model suggested these too. They broke a rule, so KubePulse does not offer them.</p>
      <ul className="kp-analysis__dropped" aria-label="Dropped actions">
        {dropped.map((d) => (
          <li key={d.index} className="kp-cell-stack">
            <span>
              <strong>
                Suggestion {d.index + 1} ({ACTION_KIND_LABEL[d.kind]}):
              </strong>{' '}
              {d.description}
            </span>
            <span className="kp-muted">Not offered: {d.reason}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Flags({ flags }: { flags: readonly string[] }) {
  if (flags.length === 0) return null;
  return (
    <div className="kp-analysis__part" role="group" aria-label="Flags">
      <h3 className="kp-analysis__heading">Flags</h3>
      <ul className="kp-analysis__flags">
        {flags.map((flag) => (
          <li key={flag}>
            <StateLabel state="investigate" label={sentence(flag)} />
          </li>
        ))}
      </ul>
    </div>
  );
}

/** What the evidence pack lacked, from `pack.metadata`. */
function PackGapsList({ job }: { job: AnalysisJob }) {
  const gaps = packGaps(job.pack?.metadata);
  if (!hasGaps(gaps)) {
    return <p className="kp-muted">Core&apos;s notes on the evidence pack name nothing missing: what it holds was not enough for the model.</p>;
  }
  return (
    <ul className="kp-notes-list" aria-label="What the evidence pack lacked">
      {gaps.missing.map((m) => (
        <li key={`missing-${m}`}>Not held by core: {m}</li>
      ))}
      {gaps.dropped.map((d) => (
        <li key={`dropped-${d}`}>Left out to fit the token budget: {d}</li>
      ))}
      {gaps.logTemplates ? <li>{sentence(gaps.logTemplates)}</li> : null}
    </ul>
  );
}

/** The answer of a completed analysis: the cause, its evidence, the checked actions. */
function Result({ job, analysis, hrefFor, onPage }: { job: AnalysisJob; analysis: IncidentAnalysis; hrefFor: HrefFor; onPage: ReadonlySet<string> }) {
  const insufficient = analysis.insufficient_context || job.outcome === 'insufficient_context';
  return (
    <>
      {insufficient ? (
        <>
          <Notice
            kind="info"
            title="Not enough evidence for an explanation"
            body="The model said the evidence it was sent does not support a probable cause, so it suggests no action. The likely cause from the rules above still stands."
            onLayer
          />
          <div className="kp-analysis__part">
            <h3 className="kp-analysis__heading">What the evidence pack lacked</h3>
            <PackGapsList job={job} />
          </div>
        </>
      ) : null}
      <div className="kp-analysis__part">
        <h3 className="kp-analysis__heading">{insufficient ? "The model's note" : 'Probable cause'}</h3>
        <p className="kp-analysis__cause">{analysis.probable_cause}</p>
        <KeyValueList
          label="Probable cause"
          items={[
            {
              label: 'Confidence',
              value: (
                <span className="kp-cell-stack">
                  <span>
                    <span className="kp-num">{formatConfidence(analysis.confidence)}</span> · model&apos;s estimate, not calibrated
                  </span>
                  <span className="kp-muted">The model&apos;s own number from 0 to 1. KubePulse neither checks nor calibrates it.</span>
                </span>
              ),
            },
            { label: 'Citations', value: <Citations citations={analysis.citations} pack={job.pack} jobId={job.id} hrefFor={hrefFor} /> },
          ]}
        />
      </div>
      <Flags flags={analysis.flags} />
      {!insufficient ? (
        <div className="kp-analysis__part">
          <h3 className="kp-analysis__heading">Suggested actions</h3>
          {analysis.actions.length > 0 ? (
            <ol className="kp-analysis__actions" aria-label="Suggested actions">
              {analysis.actions.map((action, i) => (
                <ActionItem key={`${i}-${action.kind}`} action={action} n={i + 1} job={job} hrefFor={hrefFor} onPage={onPage} />
              ))}
            </ol>
          ) : (
            <p className="kp-muted">The model suggested no action that passed KubePulse&apos;s rules.</p>
          )}
        </div>
      ) : null}
      <DroppedActions dropped={analysis.dropped_actions} />
    </>
  );
}

/** Provider, models, prompt, trigger, evidence hash: how this analysis was produced. */
function Provenance({ job }: { job: AnalysisJob }) {
  const answered = job.analysis?.model;
  return (
    <KeyValueList
      label="About this analysis"
      items={[
        { label: 'Provider', value: <Mono>{job.provider}</Mono> },
        {
          label: 'Model',
          value:
            answered && answered !== job.model ? (
              <span className="kp-cell-stack">
                <span>
                  Asked for <Mono>{job.model || 'the default'}</Mono>
                </span>
                <span>
                  Answered as <Mono>{answered}</Mono>
                </span>
              </span>
            ) : (
              <Mono>{job.model || answered || 'not reported'}</Mono>
            ),
        },
        { label: 'Prompt', value: <Mono>{job.prompt_version}</Mono> },
        { label: 'Started by', value: analysisTriggerText(job) },
        { label: 'Evidence hash', value: <Mono>{job.pack_sha256}</Mono> },
        { label: 'Analysis id', value: <Mono>{job.id}</Mono> },
      ]}
    />
  );
}

/**
 * One incident analysis job: its state (live from SSE, polling while active), then the answer and
 * its checks, how it was produced, the evidence sent and the audit link. Advise only: there is no
 * apply control.
 */
export function AnalysisCard({ id, onPage }: { id: string; onPage: ReadonlySet<string> }) {
  const query = useAnalysis(id);

  if (query.isPending) return <InlineLoading status="active" description={`Loading analysis ${id}`} />;
  if (!query.data) {
    const gone = isApiError(query.error) && query.error.notFound;
    return gone ? (
      <Notice
        kind="info"
        title="This analysis is no longer stored"
        body={`Core deletes finished analyses audit.retentionDays after they complete (${id}). Its provider calls may still be in the audit log.`}
      />
    ) : (
      <Notice kind="error" title="Could not load this analysis" body={describeError(query.error)} />
    );
  }

  const job = query.data;
  const view = analysisJobView(job);
  const hrefFor: HrefFor = (item) => {
    const change = changeIdOfItem(item);
    return change && onPage.has(change) ? `#${changeAnchor(change)}` : null;
  };

  return (
    <article id={analysisAnchor(job.id)} className="kp-analysis" aria-label={`Analysis ${job.id}`}>
      <div className="kp-analysis__head">
        <StateLabel {...view} />
        {isStandIn(job) ? (
          <Tag type="gray" size="sm" className="kp-incident-tag">
            Stand-in provider, not an AI model
          </Tag>
        ) : null}
        <span className="kp-muted kp-analysis__meta">
          <Timestamp iso={job.created_at} /> · {job.provider} · {job.analysis?.model ?? job.model}
        </span>
      </div>

      {isActiveAnalysis(job.state) ? (
        <InlineLoading
          status="active"
          description={job.state === 'queued' ? 'Waiting to start' : 'Building the evidence pack and asking the model'}
        />
      ) : job.state === 'failed' ? (
        <Notice kind="error" title="No explanation was produced" body={job.error ?? 'Core recorded no reason.'} onLayer />
      ) : job.outcome === 'rejected' ? (
        <Notice
          kind="warning"
          title="The answer was rejected"
          body="The model's answer failed KubePulse's checks, so no explanation is shown. The checks below say why; the answer itself stays in the audit log."
          onLayer
        />
      ) : job.analysis ? (
        <Result job={job} analysis={job.analysis} hrefFor={hrefFor} onPage={onPage} />
      ) : (
        <Notice kind="warning" title="The analysis is missing" body="Core marked the job completed but sent no analysis with it." onLayer />
      )}

      {job.checks && job.checks.length > 0 ? <AnswerChecks checks={job.checks} /> : null}

      <div className="kp-analysis__part">
        <h3 className="kp-analysis__heading">About this analysis</h3>
        <Provenance job={job} />
      </div>

      {job.pack ? <PackItems pack={job.pack} jobId={job.id} onPage={onPage} /> : null}

      {job.provider_calls > 0 ? (
        <p className="kp-muted">
          {job.provider_calls} provider {job.provider_calls === 1 ? 'call' : 'calls'} recorded.{' '}
          <Link as={RouterLink} to={`/audit?analysis=${encodeURIComponent(job.id)}`}>
            View in the audit log
          </Link>
        </p>
      ) : null}
    </article>
  );
}
