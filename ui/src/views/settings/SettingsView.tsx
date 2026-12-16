import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/settings`. */
export function SettingsView() {
  return (
    <PlaceholderPage
      title="Settings"
      description="How KubePulse detects, suggests and redacts."
      planned={[
        'Detectors and thresholds',
        'Provider: model and base URL (never secrets)',
        'Redaction rules',
        'Feature availability; overrides marked as such',
        'Audit log link',
        'Theme',
      ]}
      meanwhile={[{ label: 'Audit log: every LLM call and recorded action', to: '/audit' }]}
    />
  );
}
