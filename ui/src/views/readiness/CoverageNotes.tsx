import { Link } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import { StatList } from '../../components/data/StatList';
import { NotReported } from '../../components/data/states';
import { Disclosure, Mono } from '../../components/data/text';
import { nodeHref } from '../../lib/links';
import { useKbIndex } from '../findings/useKbTitles';
import { describeNotApplicable, readAnalyzerErrors, readCoverage } from './readinessModel';

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

/**
 * Coverage note (dashboard-ui skill, "/readiness"): how many KB entries apply and were evaluated,
 * which need a manual check, which objects couldn't be judged, and the analyzer's errors. Nothing
 * the analyzer couldn't check is hidden (data-formats §4). Counts show as a compact row; the same
 * sentence as before is kept for screen readers. Not-applicable entries read as plain text built
 * from their condition, with the raw condition behind "Show condition".
 */
export function CoverageNotes({ coverage, errors }: { coverage: unknown; errors: readonly Record<string, unknown>[] }) {
  const view = readCoverage(coverage);
  const problems = readAnalyzerErrors(errors);
  const kb = useKbIndex();

  if (!view) return <NotReported>Coverage not reported yet</NotReported>;

  const n = (value: number | null) => (value === null ? '?' : String(value));
  return (
    <div className="kp-coverage">
      <StatList
        stats={[
          { label: 'Applicable', value: view.applicable },
          { label: 'Evaluated', value: view.evaluated },
          { label: 'Fired', value: view.fired, emphasis: true },
          { label: 'Manual', value: view.manual, emphasis: true },
          { label: 'Skipped', value: view.skipped, emphasis: true },
        ]}
        summary={`${n(view.applicable)} KB entries apply to this upgrade: ${n(view.evaluated)} evaluated, ${n(view.fired)} fired, ${n(view.manual)} need a manual check and ${n(view.skipped)} were skipped.`}
      />

      {view.manualIds.length > 0 ? (
        <>
          <h3 className="kp-subheading">Needs a manual check</h3>
          <p className="kp-muted">These entries have no automatic check; review them by hand before upgrading.</p>
          <ul className="kp-entry-list">
            {view.manualIds.map((id) => (
              <li key={id} className="kp-entry">
                {kb.get(id)?.title ? <span className="kp-entry__title">{kb.get(id)?.title}</span> : null}
                <Mono className="kp-entry__id">{id}</Mono>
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
                <Mono>{p.error}</Mono>
                {p.kbId ? (
                  <>
                    {' '}
                    for <Mono>{p.kbId}</Mono>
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
                <Mono>{item.kbId}</Mono>
                {item.object ? ` on ${item.object}` : ''}
                {item.field ? (
                  <>
                    {' '}
                    (<Mono>{item.field}</Mono>)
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
          <p className="kp-muted">The version matched, but the entry is about something this cluster doesn&apos;t run.</p>
          <ul className="kp-entry-list">
            {view.notApplicable.map((item) => {
              const entry = kb.get(item.kbId);
              return (
                <li key={item.kbId} className="kp-entry">
                  <span className="kp-entry__title">{entry?.title ?? <Mono>{item.kbId}</Mono>}</span>
                  {entry ? <Mono className="kp-entry__id">{item.kbId}</Mono> : null}
                  <p className="kp-entry__text">{describeNotApplicable(item.kbId, item.reason, entry?.component)}</p>
                  {item.reason ? (
                    <Disclosure label="Show condition" openLabel="Hide condition">
                      <pre className="kp-json">{item.reason}</pre>
                    </Disclosure>
                  ) : null}
                </li>
              );
            })}
          </ul>
        </>
      ) : null}
    </div>
  );
}
