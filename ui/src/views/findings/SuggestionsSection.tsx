import { Accordion, AccordionItem, Button, CodeSnippet, Link } from '@carbon/react';
import { useState } from 'react';

import { useWriteAccess } from '../../api/access';
import { openSignIn, useAuth } from '../../api/auth';
import { isActiveJob, useRequestRemediation } from '../../api/hooks/remediations';
import type { FindingDetail } from '../../api/types';
import { AdviceNote } from '../../components/data/AdviceNote';
import { Section } from '../../components/data/Section';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { useNow } from '../../lib/useNow';
import { describeRefusal, INSTALL_HINT, WRITES_DISABLED, type Refusal } from './remediationErrors';
import { suggestionAnchor } from './anchors';
import { SuggestionCard } from './SuggestionCard';
import { remediationJobView } from './validationSummary';

function RefusalNotice({ refusal }: { refusal: Refusal }) {
  const { signedIn } = useAuth();
  return (
    <div className="kp-refusal">
      <Notice kind={refusal.notice} title={refusal.title} body={refusal.body} />
      {refusal.kind === 'in-progress' && refusal.remediationId ? (
        <p className="kp-refusal__hint">
          <Link href={`#${suggestionAnchor(refusal.remediationId)}`}>Go to the running suggestion</Link>
        </p>
      ) : null}
      {refusal.kind === 'writes-disabled' ? (
        <div className="kp-refusal__hint">
          <p className="kp-prose">
            To turn writes on, install KubePulse with a dashboard token (token mode):
          </p>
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
    </div>
  );
}

/**
 * The "Suggestions" section of a finding: a request button, the refusals as notices, an
 * advice-only note and every past suggestion, newest first. Core never applies a patch, and neither
 * does the dashboard: you apply a fix yourself after reviewing it.
 */
export function SuggestionsSection({ finding }: { finding: FindingDetail }) {
  const { writes } = useWriteAccess();
  const request = useRequestRemediation(finding.id);
  const [retryUntil, setRetryUntil] = useState<number | null>(null);
  const now = useNow(retryUntil === null ? 3_600_000 : 1_000);

  const jobs = [...(finding.remediations ?? [])].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const busy = request.isPending || jobs.some((j) => isActiveJob(j.state));
  const waitSeconds = retryUntil !== null && retryUntil > now ? Math.ceil((retryUntil - now) / 1_000) : 0;
  const writesOff = writes === 'disabled';
  const refusal = request.error ? describeRefusal(request.error) : writesOff ? WRITES_DISABLED : null;

  function ask() {
    setRetryUntil(null);
    request.mutate(undefined, {
      onError: (error) => {
        const next = describeRefusal(error);
        setRetryUntil(next.retryAfterSeconds === null ? null : Date.now() + next.retryAfterSeconds * 1_000);
      },
    });
  }

  const [newest, ...older] = jobs;

  return (
    <Section id="suggestions" title="Suggestions" description="A suggested fix for this finding, checked before you see it.">
      <AdviceNote lead="Advice only: nothing here changes the cluster.">
        Review the suggestion, then apply it yourself, for example with kubectl or through your GitOps repository.
      </AdviceNote>
      <div className="kp-suggestions__actions">
        <Button kind="primary" size="md" onClick={ask} disabled={writesOff || busy || waitSeconds > 0}>
          {request.isPending ? 'Requesting…' : 'Suggest a fix'}
        </Button>
        {waitSeconds > 0 ? <span className="kp-muted">Try again in {waitSeconds} s.</span> : null}
        {busy && !request.isPending ? <span className="kp-muted">A suggestion is being generated.</span> : null}
      </div>
      {refusal ? <RefusalNotice refusal={refusal} /> : null}

      {newest ? (
        <>
          <SuggestionCard job={newest} />
          {older.length > 0 ? (
            <Accordion className="kp-suggestions__older" align="start">
              {older.map((job) => (
                <AccordionItem
                  key={job.id}
                  title={
                    <>
                      Earlier suggestion, <Timestamp iso={job.created_at} /> ({remediationJobView(job).label})
                    </>
                  }
                >
                  <SuggestionCard job={job} />
                </AccordionItem>
              ))}
            </Accordion>
          ) : null}
        </>
      ) : (
        <p className="kp-muted kp-suggestions__none">No suggestion has been requested for this finding yet.</p>
      )}
    </Section>
  );
}
