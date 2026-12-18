import { Button, CodeSnippet, Link } from '@carbon/react';
import { useEffect, useMemo, useState } from 'react';
import { useLocation } from 'react-router';

import { useWriteAccess } from '../../api/access';
import { openSignIn, useAuth } from '../../api/auth';
import { isActiveAnalysis, useAnalysis, useRequestAnalysis } from '../../api/hooks/analyses';
import type { IncidentDetail } from '../../api/types';
import { Disclosure } from '../../components/data/text';
import { Notice } from '../../components/feedback';
import { useNow } from '../../lib/useNow';
import { INSTALL_HINT } from '../findings/remediationErrors';
import { describeAnalysisRefusal, EXPLAIN_WRITES_DISABLED, type AnalysisRefusal } from './analysisErrors';
import { analysisAnchor } from './analysisModel';
import { AnalysisCard } from './AnalysisCard';
import { EXPLAIN_ANCHOR } from './incidentModel';

function RefusalNotice({ refusal }: { refusal: AnalysisRefusal }) {
  const { signedIn } = useAuth();
  return (
    <div className="kp-refusal">
      <Notice kind={refusal.notice} title={refusal.title} body={refusal.body} />
      {refusal.kind === 'in-progress' && refusal.analysisId ? (
        <p className="kp-refusal__hint">
          <Link href={`#${analysisAnchor(refusal.analysisId)}`}>Go to the running analysis</Link>
        </p>
      ) : null}
      {refusal.kind === 'writes-disabled' ? (
        <div className="kp-refusal__hint">
          <p className="kp-prose">To turn writes on, install KubePulse with a dashboard token (token mode):</p>
          <CodeSnippet type="inline" feedback="Copied">
            {INSTALL_HINT}
          </CodeSnippet>
          {!signedIn ? (
            <p className="kp-prose">
              Already running in token mode?{' '}
              <Button kind="ghost" size="sm" onClick={openSignIn}>
                Sign in with the token
              </Button>
            </p>
          ) : null}
        </div>
      ) : null}
      {refusal.kind === 'unauthorized' && !signedIn ? (
        <p className="kp-refusal__hint">
          <Button kind="ghost" size="sm" onClick={openSignIn}>
            Sign in with the token
          </Button>
        </p>
      ) : null}
    </div>
  );
}

/**
 * Explain with AI (docs/specs/ui-design.md, "Explain with AI"): asks core for an LLM analysis of the
 * incident, follows the job (SSE `analysis.updated`, polling while it runs), and shows the latest
 * analysis with its evidence, checks and checked actions; earlier ones on request. Advise only:
 * nothing here applies a change, and there is no apply control.
 */
export function ExplainWithAI({ incident }: { incident: IncidentDetail }) {
  const { writes } = useWriteAccess();
  const request = useRequestAnalysis(incident.id);
  /** The analysis this page asked for or was told to follow (409), until the incident lists it. */
  const [followed, setFollowed] = useState<{ id: string; reused: boolean } | null>(null);
  const [refusal, setRefusal] = useState<AnalysisRefusal | null>(null);
  const [turnedOff, setTurnedOff] = useState(false);
  const [retryUntil, setRetryUntil] = useState<number | null>(null);
  const now = useNow(retryUntil === null ? 3_600_000 : 1_000);
  const { hash } = useLocation();

  const ids = incident.analyses;
  const shownId = followed?.id ?? ids.at(-1) ?? null;
  // Newest first, without the one shown.
  const earlier = useMemo(() => ids.filter((id) => id !== shownId).reverse(), [ids, shownId]);
  const onPage = useMemo(() => new Set(incident.changes.map((c) => c.id)), [incident.changes]);
  // Same query as the card's (deduplicated): whether the shown job is still running.
  const shown = useAnalysis(shownId);

  // A toast's "View analysis" lands on `#explain`; the router does not scroll to fragments by itself.
  useEffect(() => {
    if (hash === `#${EXPLAIN_ANCHOR}`) document.getElementById(EXPLAIN_ANCHOR)?.scrollIntoView?.({ block: 'start' });
  }, [hash]);

  const writesOff = writes === 'disabled';
  const busy = request.isPending || isActiveAnalysis(shown.data?.state);
  const waitSeconds = retryUntil !== null && retryUntil > now ? Math.ceil((retryUntil - now) / 1_000) : 0;
  const notice = refusal ?? (writesOff ? EXPLAIN_WRITES_DISABLED : null);
  const again = ids.length > 0 || followed !== null;

  function ask() {
    setRefusal(null);
    setRetryUntil(null);
    request.mutate(undefined, {
      onSuccess: (created) => setFollowed({ id: created.id, reused: created.reused }),
      onError: (error) => {
        const next = describeAnalysisRefusal(error);
        setRefusal(next);
        if (next.turnedOff) setTurnedOff(true);
        if (next.retryAfterSeconds !== null) setRetryUntil(Date.now() + next.retryAfterSeconds * 1_000);
        // 409: another analysis of this incident is queued or running; follow it instead.
        if (next.analysisId) setFollowed({ id: next.analysisId, reused: false });
      },
    });
  }

  return (
    <>
      <Notice
        kind="info"
        title="Advise only: KubePulse never applies changes"
        body="On request, KubePulse sends this incident's evidence, redacted, to the configured LLM provider, then checks the answer and every suggested action. Review what it suggests, then apply it yourself, for example with kubectl or through your GitOps repository."
      />
      <div className="kp-suggestions__actions kp-explain__actions">
        <Button kind="primary" size="md" onClick={ask} disabled={writesOff || turnedOff || busy || waitSeconds > 0}>
          {request.isPending ? 'Requesting…' : again ? 'Explain again' : 'Explain with AI'}
        </Button>
        {waitSeconds > 0 ? <span className="kp-muted">Try again in {waitSeconds} s.</span> : null}
        {busy && !request.isPending ? <span className="kp-muted">An analysis is running.</span> : null}
      </div>
      {notice ? <RefusalNotice refusal={notice} /> : null}
      {followed?.reused && !refusal ? (
        <Notice
          kind="info"
          title="Same evidence, same analysis"
          body="Core had already analysed this exact evidence with the same provider and model, so it answered with that analysis and called no model. New evidence (another event, a changed status, a new linked change) gives a new analysis."
        />
      ) : null}

      {shownId ? (
        <AnalysisCard id={shownId} onPage={onPage} />
      ) : (
        <p className="kp-muted kp-suggestions__none">
          Nobody has asked for an explanation of this incident yet. The likely cause above comes from fixed rules, not from a model.
        </p>
      )}

      {earlier.length > 0 ? (
        <div className="kp-explain__earlier">
          <h3 className="kp-analysis__heading">Earlier analyses</h3>
          <ul className="kp-explain__earlier-list" aria-label="Earlier analyses">
            {earlier.map((id) => (
              <li key={id}>
                <Disclosure label={`Show earlier analysis ${id}`} openLabel={`Hide earlier analysis ${id}`}>
                  <AnalysisCard id={id} onPage={onPage} />
                </Disclosure>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </>
  );
}
