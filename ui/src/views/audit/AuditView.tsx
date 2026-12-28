import { Button, CodeSnippet, Column, Grid, InlineLoading, Select, SelectItem } from '@carbon/react';
import { ChevronDown, ChevronRight } from '@carbon/icons-react';
import { useId, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router';

import { useAudit } from '../../api/hooks/remediations';
import type { AuditItem, ProviderCallRecord } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList } from '../../components/data/KeyValueList';
import { ResponsiveFilters } from '../../components/data/ResponsiveFilters';
import { EmptyValue } from '../../components/data/text';
import { isBlank } from '../../lib/blank';
import { EmptyState, Loading, Loads } from '../../components/data/states';
import { Timestamp } from '../../components/data/Timestamp';
import { PageHeader } from '../../components/shell/PageHeader';
import { StateLabel } from '../../components/status/StateLabel';
import { formatSeconds } from '../../lib/seriesFormat';
import { useNow } from '../../lib/useNow';

const TYPES = [
  { value: 'provider_call,action', label: 'Provider calls and actions' },
  { value: 'provider_call', label: 'Provider calls' },
  { value: 'action', label: 'Actions' },
] as const;

const WINDOWS = [
  { hours: 1, label: 'Last hour' },
  { hours: 24, label: 'Last 24 hours' },
  { hours: 24 * 7, label: 'Last 7 days' },
  { hours: 0, label: 'Everything retained' },
] as const;

function Details({ id, children }: { id: string; children: React.ReactNode }) {
  return (
    <div id={id} className="kp-audit__details">
      {children}
    </div>
  );
}

function ProviderCall({ call, now }: { call: ProviderCallRecord; now: number }) {
  const [open, setOpen] = useState(false);
  const detailsId = useId();
  const ok = call.outcome === 'ok';
  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">Provider call</span>
        <StateLabel state={ok ? 'ok' : 'failed'} label={ok ? 'ok' : call.outcome} />
        <span className="kp-timeline__title">
          {call.model} · <span className="kp-num">{formatSeconds(call.latency_ms / 1_000)}</span>
          {call.tokens_in != null || call.tokens_out != null ? (
            <span className="kp-muted">
              {' '}
              · <span className="kp-num">{call.tokens_in ?? '?'}</span> tokens in, <span className="kp-num">{call.tokens_out ?? '?'}</span> out
            </span>
          ) : null}
        </span>
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={call.ts} relativeTo={now} /> · {call.provider} · {call.kind}
        {call.suggestion_id ? (
          <>
            {' '}
            · suggestion <code className="kp-code">{call.suggestion_id}</code>
          </>
        ) : null}
        {call.analysis_id ? (
          <>
            {' '}
            · incident analysis <code className="kp-code">{call.analysis_id}</code>
          </>
        ) : null}
      </p>
      <Button
        kind="ghost"
        size="sm"
        renderIcon={open ? ChevronDown : ChevronRight}
        iconDescription=""
        aria-expanded={open}
        aria-controls={detailsId}
        onClick={() => setOpen((v) => !v)}
        className="kp-timeline__toggle"
      >
        {open ? 'Hide prompt and response' : 'Show redacted prompt and response'}
      </Button>
      <div id={detailsId} hidden={!open}>
        {open ? (
          <Details id={`${detailsId}-body`}>
            <KeyValueList
              items={[
                { label: 'Prompt sha256', value: <code className="kp-code">{call.prompt_sha256}</code> },
                { label: 'Error', value: isBlank(call.error) ? <EmptyValue label="No error" /> : call.error },
                { label: 'Parameters', value: <code className="kp-code">{JSON.stringify(call.params)}</code> },
              ]}
            />
            <h4 className="kp-suggestion__heading">Redacted prompt</h4>
            <CodeSnippet type="multi" feedback="Copied" aria-label="Redacted prompt">
              {call.prompt_redacted}
            </CodeSnippet>
            <h4 className="kp-suggestion__heading">Response</h4>
            {call.response ? (
              <CodeSnippet type="multi" feedback="Copied" aria-label="Response">
                {call.response}
              </CodeSnippet>
            ) : (
              <p className="kp-muted">No response was recorded.</p>
            )}
          </Details>
        ) : null}
      </div>
    </>
  );
}

function ActionRow({ item, now }: { item: AuditItem; now: number }) {
  const action = item.action;
  if (!action) return null;
  return (
    <>
      <div className="kp-timeline__head">
        <span className="kp-timeline__type">Action</span>
        <span className="kp-timeline__title">
          <code className="kp-code">{action.action}</code>
          {action.target ? <span className="kp-muted"> on {action.target}</span> : null}
        </span>
      </div>
      <p className="kp-timeline__meta">
        <Timestamp iso={action.ts} relativeTo={now} /> · by {action.actor}
        {Object.keys(action.detail).length > 0 ? (
          <>
            {' '}
            · <code className="kp-code">{JSON.stringify(action.detail)}</code>
          </>
        ) : null}
      </p>
    </>
  );
}

/** Whether an item belongs to the suggestion named in `?suggestion=`. */
function matchesSuggestion(item: AuditItem, suggestion: string): boolean {
  return item.provider_call?.suggestion_id === suggestion || item.action?.target === suggestion;
}

/**
 * Whether an item belongs to the incident analysis named in `?analysis=`: its provider calls
 * (`analysis_id`) and the `incident.analysis.request` actions that answered with it.
 */
function matchesAnalysis(item: AuditItem, analysis: string): boolean {
  return item.provider_call?.analysis_id === analysis || item.action?.detail.analysis_id === analysis;
}

/**
 * Route `/audit`: what KubePulse sent to the LLM provider (redacted prompt, response, model,
 * latency, tokens) and the actions it recorded, newest first. `?suggestion=<id>` narrows the page
 * to one suggestion's calls, `?analysis=<id>` to one incident analysis's.
 */
export function AuditView() {
  const [searchParams] = useSearchParams();
  const suggestion = searchParams.get('suggestion');
  const analysis = searchParams.get('analysis');
  const [type, setType] = useState<string>(TYPES[0].value);
  const [hours, setHours] = useState<number>(24);
  const now = useNow(10_000);

  const query = useAudit({ type, windowHours: hours === 0 ? null : hours });
  const all = useMemo(() => query.data?.pages.flatMap((p) => p.items) ?? [], [query.data]);
  const items = useMemo(
    () =>
      suggestion ? all.filter((i) => matchesSuggestion(i, suggestion)) : analysis ? all.filter((i) => matchesAnalysis(i, analysis)) : all,
    [all, suggestion, analysis],
  );
  const narrowed = suggestion ?? analysis;

  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title="Audit log"
          description={
            suggestion ? (
              <>
                Provider calls and actions for suggestion <code className="kp-code">{suggestion}</code>. Prompts are shown as they
                were sent: redacted.
              </>
            ) : analysis ? (
              <>
                Provider calls and requests for incident analysis <code className="kp-code">{analysis}</code>. Prompts are shown as
                they were sent: redacted.
              </>
            ) : (
              'Every call to the LLM provider and every recorded action, newest first. Prompts are shown as they were sent: redacted.'
            )
          }
          breadcrumbs={narrowed ? [{ label: 'Audit log', to: '/audit' }] : undefined}
        />
        <ResponsiveFilters label="Audit filters" active={[type !== TYPES[0].value, hours !== 24].filter(Boolean).length}>
          <Select id="kp-audit-type" labelText="Type" size="sm" value={type} onChange={(e) => setType(e.target.value)}>
            {TYPES.map((t) => (
              <SelectItem key={t.value} value={t.value} text={t.label} />
            ))}
          </Select>
          <Select id="kp-audit-window" labelText="Time window" size="sm" value={String(hours)} onChange={(e) => setHours(Number(e.target.value))}>
            {WINDOWS.map((w) => (
              <SelectItem key={w.hours} value={String(w.hours)} text={w.label} />
            ))}
          </Select>
        </ResponsiveFilters>
        <DataNotices query={query} what="the audit log" />
        <Loads pending={query.isPending} skeleton={<Loading what="the audit log" />}>
          {query.data ? (
            items.length === 0 ? (
              <EmptyState title="Nothing in the audit log">
                {suggestion
                  ? 'No loaded entry matches this suggestion. Widen the window or load older entries.'
                  : analysis
                    ? 'No loaded entry matches this incident analysis. Widen the window or load older entries.'
                    : 'No entries in this window.'}
              </EmptyState>
            ) : (
              <ol className="kp-timeline" aria-label="Audit entries">
                {items.map((item) => (
                  <li key={`${item.type}-${item.ref}`} className="kp-timeline__item">
                    {item.provider_call ? <ProviderCall call={item.provider_call} now={now} /> : <ActionRow item={item} now={now} />}
                  </li>
                ))}
              </ol>
            )
          ) : null}
        </Loads>
        {query.hasNextPage ? (
          <Button kind="tertiary" size="md" onClick={() => void query.fetchNextPage()} disabled={query.isFetchingNextPage}>
            {query.isFetchingNextPage ? <InlineLoading description="Loading" /> : 'Load older entries'}
          </Button>
        ) : null}
      </Column>
    </Grid>
  );
}
