import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/incidents`. Not available yet: core has no incidents endpoint (docs/specs/api.md, "Phasing"). */
export function IncidentsView() {
  return (
    <PlaceholderPage
      title="Incidents"
      description="Not available yet: core does not serve incidents in this release."
      planned={[
        'Incident list, open first: type, entity, since, affected and the latest linked change',
        'Each incident links to its detail page',
      ]}
    />
  );
}
