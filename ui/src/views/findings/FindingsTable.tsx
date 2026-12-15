import { Link } from '@carbon/react';
import type { ReactNode } from 'react';
import { Link as RouterLink } from 'react-router';

import type { Finding } from '../../api/types';
import { KpTable, type Column } from '../../components/data/KpTable';
import { SeverityLabel } from '../../components/status/SeverityLabel';
import { severityRank } from '../../components/status/severity';
import { StateLabel } from '../../components/status/StateLabel';
import { findingHref } from '../../lib/links';
import { objectRefLabel } from '../../lib/objects';

function columns(showStatus: boolean): Column<Finding>[] {
  const cols: Column<Finding>[] = [
    {
      key: 'severity',
      header: 'Severity',
      sortValue: (f) => -severityRank(f.severity),
      render: (f) => <SeverityLabel severity={f.severity} />,
    },
    {
      key: 'kb_id',
      header: 'KB id',
      sortValue: (f) => f.kb_id,
      render: (f) => (
        <Link as={RouterLink} to={findingHref(f.id)} className="kp-code">
          {f.kb_id}
        </Link>
      ),
    },
    {
      key: 'object',
      header: 'Object',
      sortValue: (f) => objectRefLabel(f.object),
      render: (f) => objectRefLabel(f.object),
    },
    {
      key: 'field',
      header: 'Field',
      sortValue: (f) => f.field ?? null,
      render: (f) => (f.field ? <code className="kp-code">{f.field}</code> : <span className="kp-muted">None</span>),
    },
    {
      key: 'message',
      header: 'Message',
      render: (f) => <span className="kp-clamp">{f.message}</span>,
    },
  ];
  if (showStatus) {
    cols.push({
      key: 'status',
      header: 'Status',
      sortValue: (f) => (f.status === 'open' ? 0 : 1),
      render: (f) =>
        f.status === 'open' ? <StateLabel state="investigate" label="Open" /> : <StateLabel state="ok" label="Resolved" />,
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
}

/** Findings sorted by severity (highest first), then KB id; each links to its evidence. */
export function FindingsTable({ label, findings, toolbar, empty, showStatus = false }: FindingsTableProps) {
  return (
    <KpTable
      label={label}
      columns={columns(showStatus)}
      rows={findings}
      rowKey={(f) => f.id}
      initialSort={{ key: 'severity', direction: 'ASC' }}
      toolbar={toolbar}
      empty={empty}
    />
  );
}
