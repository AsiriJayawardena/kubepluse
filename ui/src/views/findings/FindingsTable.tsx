import { Checkbox, Link } from '@carbon/react';
import { useId, useMemo, useState, type ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

import type { Finding } from '../../api/types';
import { KpTable, type Column } from '../../components/data/KpTable';
import { Breakable, ClampedText, EmptyValue, Mono } from '../../components/data/text';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { StateLabel } from '../../components/status/StateLabel';
import { isBlank } from '../../lib/blank';
import { findingHref } from '../../lib/links';
import { objectRefLabel } from '../../lib/objects';
import { affectedLabel, groupFindings, groupSeverityValue, singleGroups, type FindingGroup } from './findingGroups';
import { useKbIndex } from './useKbTitles';

function StatusLabel({ status }: { status: Finding['status'] }) {
  return status === 'open' ? <StateLabel state="investigate" label="Open" /> : <StateLabel state="ok" label="Resolved" />;
}

/** The KB entry's title as the main text, its id below in small mono. */
function FindingName({ group, title }: { group: FindingGroup; title: string | undefined }) {
  const [only] = group.findings;
  const name = title ?? <Mono>{group.kbId}</Mono>;
  return (
    <span className="kp-finding-name">
      {group.findings.length === 1 && only ? (
        <Link as={RouterLink} to={findingHref(only.id)} className="kp-finding-name__title">
          {name}
        </Link>
      ) : (
        <span className="kp-finding-name__title">{name}</span>
      )}
      {title ? <Mono className="kp-finding-name__id">{group.kbId}</Mono> : null}
    </span>
  );
}

/** A group's objects, each linking to its own finding (and evidence). */
function GroupObjects({ group, showStatus }: { group: FindingGroup; showStatus: boolean }) {
  return (
    <ul className="kp-group-objects" aria-label={`Findings in this group (${affectedLabel(group)})`}>
      {group.findings.map((f) => (
        <li key={f.id} className="kp-group-objects__item">
          <Link as={RouterLink} to={findingHref(f.id)}>
            <Breakable text={objectRefLabel(f.object)} />
          </Link>
          {showStatus ? <StatusLabel status={f.status} /> : null}
        </li>
      ))}
    </ul>
  );
}

function columns(titles: ReadonlyMap<string, { title: string }>, showStatus: boolean): Column<FindingGroup>[] {
  const cols: Column<FindingGroup>[] = [
    {
      key: 'severity',
      header: 'Severity',
      sortValue: groupSeverityValue,
      sortLabels: ['highest first', 'lowest first'],
      render: (g) => <SeverityLabel severity={g.severity} />,
    },
    {
      key: 'finding',
      header: 'Finding',
      sortValue: (g) => titles.get(g.kbId)?.title ?? g.kbId,
      sortLabels: ['A to Z', 'Z to A'],
      render: (g) => <FindingName group={g} title={titles.get(g.kbId)?.title} />,
    },
    {
      key: 'object',
      header: 'Object',
      sortValue: (g) => (g.findings.length === 1 && g.findings[0] ? objectRefLabel(g.findings[0].object) : affectedLabel(g)),
      render: (g) => {
        const [only] = g.findings;
        if (g.findings.length === 1 && only) return <Breakable text={objectRefLabel(only.object)} />;
        return <span className="kp-finding-affects">Affects {affectedLabel(g)}</span>;
      },
    },
    {
      key: 'field',
      header: 'Field',
      sortValue: (g) => (isBlank(g.field) ? null : g.field),
      // A readiness finding (a PDB, say) has no field: an em dash, never the word "None".
      render: (g) => (isBlank(g.field) ? <EmptyValue label="No field" /> : <Mono>{g.field}</Mono>),
    },
    {
      key: 'message',
      header: 'Message',
      render: (g) => <ClampedText text={g.pattern} />,
    },
  ];
  if (showStatus) {
    cols.push({
      key: 'status',
      header: 'Status',
      sortValue: (g) => (g.status === 'open' ? 0 : 1),
      render: (g) => <StatusLabel status={g.status} />,
    });
  }
  return cols;
}

export interface FindingsTableProps {
  label: string;
  findings: readonly Finding[];
  toolbar?: ReactNode;
  empty: ReactNode;
  showStatus?: boolean;
  /** Group similar findings (same KB entry and message, different objects); a toggle turns it off. */
  groupable?: boolean;
  /** Which findings are asked for (`viewOf`), on a page with filters or several pages. */
  view?: string;
}

/**
 * Findings sorted by severity (highest first): the KB entry's title with its id, the object, the
 * field ("—" when the check has none) and the message (two lines, with More). Findings that say the
 * same thing about several objects are one row ("affects 3 nodes") that expands to each object's
 * finding; "Group similar findings" turns that off. Below md, rows are cards.
 */
export function FindingsTable({ label, findings, toolbar, empty, showStatus = false, groupable = true, view = '' }: FindingsTableProps) {
  const titles = useKbIndex();
  const [grouped, setGrouped] = useState(true);
  const toggleId = useId();
  const groups = useMemo(() => groupFindings(findings), [findings]);
  const anyGroup = groupable && groups.some((g) => g.findings.length > 1);
  const rows = useMemo(
    () => (anyGroup && grouped ? groups : singleGroups(findings)),
    [anyGroup, grouped, groups, findings],
  );
  const cols = useMemo(() => columns(titles, showStatus), [titles, showStatus]);

  return (
    <>
      {anyGroup ? (
        // A checkbox, not Carbon's Toggle: the Toggle's on state is green, and the UI uses no green.
        <Checkbox
          id={toggleId}
          labelText="Group similar findings (same KB entry and message, different objects)"
          checked={grouped}
          onChange={(_, { checked }) => setGrouped(checked)}
          className="kp-findings__group-toggle"
        />
      ) : null}
      <KpTable<FindingGroup>
        label={label}
        columns={cols}
        rows={rows}
        rowKey={(g) => g.key}
        initialSort={{ key: 'severity', direction: 'ASC' }}
        toolbar={toolbar}
        empty={empty}
        cardsBelowLg
        cardTitleKey="finding"
        live={{ noun: 'finding', view: `${view} ${grouped}` }}
        renderExpanded={
          anyGroup && grouped ? (g) => (g.findings.length > 1 ? <GroupObjects group={g} showStatus={showStatus} /> : null) : undefined
        }
        expandLabel={(g) => `Show the ${affectedLabel(g)}`}
      />
    </>
  );
}
