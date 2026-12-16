import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/incidents`. Not available yet: core has no incidents endpoint (docs/specs/api.md, "Phasing"). */
export function IncidentsView() {
  return (
    <PlaceholderPage
      title="Incidents"
      description="Everything about one failing workload or node, grouped, with the likely cause."
      status="Not built yet: core does not serve incidents in this release."
      meanwhile={[
        { label: 'Detections: unusual node behaviour', to: '/detections' },
        { label: 'Timeline: recent config changes', to: '/timeline' },
      ]}
      planned={[
        'Incident list, open first: type, entity, since, affected and the latest linked change',
        'Each incident links to its detail page',
      ]}
    />
  );
}
