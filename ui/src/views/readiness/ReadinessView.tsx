import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/readiness`. */
export function ReadinessView() {
  return (
    <PlaceholderPage
      title="Upgrade readiness"
      description="Predicted upgrade breakage for a target version, before the upgrade."
      planned={[
        'Pick the target version, then run or show the assessment',
        'Findings table (severity, KB id, object, field, message) with severity, category, namespace and kind filters',
        'Coverage note: applicable KB entries and how many are manual',
      ]}
    />
  );
}
