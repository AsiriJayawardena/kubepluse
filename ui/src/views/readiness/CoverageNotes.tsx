import { Link } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import { NotReported } from '../../components/data/states';
import { nodeHref } from '../../lib/links';
import { readAnalyzerErrors, readCoverage } from './readinessModel';

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/**
 * Coverage note (dashboard-ui skill, "/readiness"): how many KB entries apply and were evaluated,
 * which need a manual check, which objects couldn't be judged, and the analyzer's errors. Nothing
 * the analyzer couldn't check is hidden (data-formats §4).
 */
export function CoverageNotes({ coverage, errors }: { coverage: unknown; errors: readonly Record<string, unknown>[] }) {
  const view = readCoverage(coverage);
  const problems = readAnalyzerErrors(errors);

  if (!view) return <NotReported>Coverage not reported yet</NotReported>;

  const n = (value: number | null) => (value === null ? '?' : String(value));
  return (
    <div className="kp-coverage">
      <p className="kp-prose">
        {n(view.applicable)} KB entries apply to this upgrade: {n(view.evaluated)} evaluated, {n(view.fired)} fired,{' '}
        {n(view.manual)} need a manual check and {n(view.skipped)} were skipped.
      </p>

      {view.manualIds.length > 0 ? (
        <>
          <h3 className="kp-subheading">Needs a manual check</h3>
          <p className="kp-muted">These entries have no automatic check; review them by hand before upgrading.</p>
          <ul className="kp-code-list">
            {view.manualIds.map((id) => (
              <li key={id}>
                <code className="kp-code">{id}</code>
              </li>
            ))}
          </ul>
        </>
      ) : null}

      {problems.length > 0 ? (
        <>
          <h3 className="kp-subheading">Could not check ({plural(problems.length, 'object')})</h3>
          <ul className="kp-notes-list">
            {problems.map((p, i) => (
              <li key={i}>
                <code className="kp-code">{p.error}</code>
                {p.kbId ? (
                  <>
                    {' '}
                    for <code className="kp-code">{p.kbId}</code>
                  </>
                ) : null}
                {p.object ? (
                  <>
                    {' '}
                    on{' '}
                    {p.node ? (
                      <Link as={RouterLink} to={nodeHref(p.node)}>
                        {p.object}
                      </Link>
                    ) : (
                      p.object
                    )}
                  </>
                ) : null}
                {p.detail ? <span className="kp-muted">: {p.detail}</span> : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}

      {view.notEvaluated.length > 0 ? (
        <>
          <h3 className="kp-subheading">Not evaluated ({plural(view.notEvaluated.length, 'object')})</h3>
          <ul className="kp-notes-list">
            {view.notEvaluated.map((item, i) => (
              <li key={i}>
                <code className="kp-code">{item.kbId}</code>
                {item.object ? ` on ${item.object}` : ''}
                {item.field ? (
                  <>
                    {' '}
                    (<code className="kp-code">{item.field}</code>)
                  </>
                ) : null}
                {item.reason ? <span className="kp-muted">: {item.reason}</span> : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}

      {view.notApplicable.length > 0 ? (
        <>
          <h3 className="kp-subheading">Not applicable ({plural(view.notApplicable.length, 'entry', 'entries')})</h3>
          <p className="kp-muted">The version matched, but a detection condition excluded the entry for this cluster.</p>
          <ul className="kp-notes-list">
            {view.notApplicable.map((item) => (
              <li key={item.kbId}>
                <code className="kp-code">{item.kbId}</code>
                {item.reason ? <span className="kp-muted">: {item.reason}</span> : null}
              </li>
            ))}
          </ul>
        </>
      ) : null}
    </div>
  );
}
