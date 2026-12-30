import { Column, Grid, Link } from '@carbon/react';
import { Link as RouterLink, useParams } from 'react-router';

import { describeError, isApiError } from '../../api/client';
import { useFinding } from '../../api/hooks';
import { isWorking, useFix, useFixPolicy } from '../../api/hooks/fixes';
import { useIncident } from '../../api/hooks/incidents';
import { useKnownFindingTitle, useKnownIncident } from '../../api/hooks/known';
import type { Fix, FixTrigger } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { Section } from '../../components/data/Section';
import { Loads, SummaryLoading } from '../../components/data/states';
import { Disclosure, Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';
import { StateLabel } from '../../components/status/StateLabel';
import { findingHref, incidentHref } from '../../lib/links';
import { useNow } from '../../lib/useNow';
import { incidentTitle } from '../incidents/incidentModel';
import { CandidateFacts, PatchCode } from './CandidateFacts';
import { fixTitle, mainCandidate, stages, stateView } from './fixModel';
import { panelOf } from './FixPanels';
import './fixes.scss';

const CRUMBS = [{ label: 'Fixes', to: '/fixes' }] as const;

/** What this fix is for, by its name and linked. */
function From({ trigger }: { trigger: FixTrigger }) {
  const isIncident = trigger.type === 'incident';
  const known = useKnownIncident(trigger.id);
  const incident = useIncident(isIncident ? trigger.id : '').data ?? known;
  const knownFinding = useKnownFindingTitle(trigger.id);
  const finding = useFinding(trigger.id, !isIncident).data?.kb_entry?.title ?? knownFinding;
  return isIncident ? (
    <Link as={RouterLink} to={incidentHref(trigger.id)}>
      {incident ? incidentTitle(incident) : `Incident ${trigger.id}`}
    </Link>
  ) : (
    <Link as={RouterLink} to={findingHref(trigger.id)}>
      {finding ?? `Finding ${trigger.id}`}
    </Link>
  );
}

function FixBody({ fix }: { fix: Fix }) {
  const { data: policy } = useFixPolicy();
  const now = useNow(isWorking(fix.state) ? 1_000 : 30_000);
  const view = stateView(fix);
  const panel = panelOf(fix, policy, now);
  const main = mainCandidate(fix);
  const waiting = fix.state === 'awaiting_approval';
  const others = waiting || fix.state === 'no_action' ? [] : fix.candidates.filter((c) => c !== main);
  return (
    <>
      <div className="kp-fix-status">
        <StateLabel {...view} />
        <span>
          for <From trigger={fix.trigger} />
        </span>
        {waiting ? (
          <span className="kp-muted">
            The plan expires at <Timestamp iso={fix.expires_at} />
          </span>
        ) : null}
      </div>
      {/* A state that arrives while the page is open is said, and the focus stays where it is. */}
      <p role="status" className="kp-visually-hidden">
        {view.label}
      </p>
      <ol className="kp-fix-stages" aria-label="Stages">
        {stages(fix, now).map((stage) => (
          <li key={stage.name} className="kp-fix-stages__item">
            <span className="kp-fix-stages__name">{stage.name}</span>
            <StateLabel state={stage.state} label={stage.text} value={stage.state} />
          </li>
        ))}
      </ol>

      <Section id="now" title={panel.title}>
        {panel.body}
      </Section>

      {!waiting && fix.approval && main ? (
        <Section id="change" title="The change">
          <CandidateFacts candidate={main} />
        </Section>
      ) : null}

      {others.length > 0 || fix.dropped.length > 0 ? (
        <Section id="others" title="What else was considered">
          <ul className="kp-fix-left-out">
            {others.map((c) => (
              <li key={c.id}>
                {c.title}
                {c.not_approvable_reason ? <span className="kp-muted"> Not possible here: {c.not_approvable_reason}</span> : null}
              </li>
            ))}
            {fix.dropped.map((d) => (
              <li key={`${d.action} ${d.title}`}>
                {d.title} <span className="kp-muted">Left out: {d.reason}</span>
              </li>
            ))}
          </ul>
        </Section>
      ) : null}

      <Section id="details" title="Details">
        {fix.pack ? (
          <Disclosure label={`Evidence sent to the model (${fix.pack.items.length})`}>
            <p className="kp-prose">Names and values were redacted first. KubePulse keeps ids and sources, not the texts.</p>
            <ul className="kp-code-list">
              {fix.pack.items.map((item) => (
                <li key={item.id}>
                  <code className="kp-code">{item.id}</code> <span className="kp-muted">{item.kind}: {item.source}</span>
                </li>
              ))}
            </ul>
          </Disclosure>
        ) : null}
        {fix.candidates.length > 0 ? (
          <Disclosure label={`Checks and exact patches (${fix.candidates.length})`}>
            <ul className="kp-fix-advice">
              {fix.candidates.map((c) => (
                <li key={c.id}>
                  <h3 className="kp-subheading">{c.title}</h3>
                  <p className="kp-prose">
                    Dry run by the API server: {c.dry_run.result === 'not_run' ? 'not run' : c.dry_run.result === 'pass' ? 'passed' : `failed. ${c.dry_run.detail}`}
                  </p>
                  <PatchCode candidate={c} />
                </li>
              ))}
            </ul>
          </Disclosure>
        ) : null}
        <h3 className="kp-subheading">History</h3>
        <ol className="kp-fix-history" aria-label="History">
          {fix.timeline.map((step, i) => (
            <li key={`${step.at} ${i}`}>
              <Timestamp iso={step.at} /> <span>{step.text}</span>
            </li>
          ))}
        </ol>
      </Section>
    </>
  );
}

/**
 * Route `/fixes/:id` (docs/specs/ui-design.md, "Fixes"): one fix from the plan to its end, and the only
 * page where a person can approve a change.
 */
export function FixDetailView() {
  const { id = '' } = useParams();
  const query = useFix(id);
  const missing = isApiError(query.error) && (query.error.notFound || query.error.status === 422) && !query.data;
  const title = query.data ? fixTitle(query.data) : 'Fix';
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader
          title={title}
          documentTitle={query.data ? title : `Fix ${id}`}
          breadcrumbs={CRUMBS}
          description={
            <>
              Fix <Mono>{id}</Mono>
            </>
          }
        />
        {missing ? (
          <Notice kind="error" title="Fix not found" body={`Core has no fix with the id ${id}. Ended fixes are deleted after audit.retentionDays. ${describeError(query.error)}`} />
        ) : (
          <DataNotices query={query} what="this fix" />
        )}
        <Loads pending={query.isPending} skeleton={<SummaryLoading what={`fix ${id}`} title="Fix" rows={8} />}>
          {query.data ? <FixBody key={id} fix={query.data} /> : null}
        </Loads>
      </Column>
    </Grid>
  );
}
