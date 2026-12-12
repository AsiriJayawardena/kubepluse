import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/timeline`. */
export function TimelineView() {
  return (
    <PlaceholderPage
      title="Timeline"
      description="Everything that happened, on one time axis."
      planned={[
        'Events, config changes (snapshot diffs), findings, detections, steps and remediations',
        'Type filters and zoom',
      ]}
    />
  );
}
