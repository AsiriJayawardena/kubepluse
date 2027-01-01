import type { IncidentLastLog } from '../../api/types';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { objectKeyLabel } from '../../lib/objects';
import { LOG_LEVEL_LABEL } from './incidentModel';

/**
 * What containers logged last before they restarted (data-formats §9, `last_logs`), newest first as
 * core sends them. The words come from the application: they are shown as plain text, never as markup
 * or links, and nothing on the page acts on them.
 */
export function LastLogs({ logs, now }: { logs: readonly IncidentLastLog[]; now: number }) {
  return (
    <ol className="kp-incident-logs" aria-label="Last log patterns">
      {logs.map((log) => (
        <li key={`${log.pod}#${log.container}@${log.at}`} className="kp-incident-log">
          <p className="kp-incident-log__meta">
            Container <code className="kp-code">{log.container}</code> in <Mono>{objectKeyLabel(log.pod)}</Mono> · restart seen{' '}
            <Timestamp iso={log.at} relativeTo={now} />
          </p>
          <ul className="kp-incident-log__lines">
            {log.lines.map((line, i) => (
              <li key={`${i}-${line.text}`} className="kp-incident-log__line">
                <span className="kp-incident-log__level">{LOG_LEVEL_LABEL[line.level]}</span>
                <code className="kp-incident-log__text">{line.text}</code>
              </li>
            ))}
          </ul>
        </li>
      ))}
    </ol>
  );
}
