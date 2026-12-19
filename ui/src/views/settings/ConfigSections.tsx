import { Button, CodeSnippet, RadioButton, RadioButtonGroup, Tag } from '@carbon/react';
import { Link as RouterLink } from 'react-router';
import { Link } from '@carbon/react';

import { useWriteAccess } from '../../api/access';
import { openSignIn, useAuth } from '../../api/auth';
import { useOverview } from '../../api/hooks';
import { useLastProviderCall, useReadiness } from '../../api/hooks/health';
import { KeyValueList, type KeyValue } from '../../components/data/KeyValueList';
import { Section } from '../../components/data/Section';
import { NotReported } from '../../components/data/states';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { Notice } from '../../components/feedback';
import { THEME_CHOICES, type ThemeChoice } from '../../theme/theme';
import { useTheme } from '../../theme/theme-context';
import { INSTALL_HINT } from '../findings/remediationErrors';
import { readHealth } from './healthModel';

const THEME_LABELS: Readonly<Record<ThemeChoice, string>> = { dark: 'Dark', light: 'Light', system: 'System' };

function onOff(value: boolean | null, on = 'On', off = 'Off') {
  return value === null ? null : value ? on : off;
}

/** The "Chart or config file" source tag: core marks no value as a runtime override. */
function SourceTag() {
  return (
    <Tag type="gray" size="sm" className="kp-settings__source">
      Chart or config file
    </Tag>
  );
}

/**
 * "Settings" (docs/specs/ui-design.md, "Settings"). Core has no `/api/v1/settings` endpoint yet
 * (docs/specs/api.md lists GET and PUT, but the OpenAPI document does not), so this section shows
 * what core reports about its own configuration through `/readyz`, read-only, and says so. When
 * the endpoint lands, editing goes here, behind the write gate this section already explains.
 */
export function ConfigurationSection() {
  const readiness = useReadiness();
  const config = readiness.data ? readHealth(readiness.data).config : null;
  const { writes } = useWriteAccess();
  const { signedIn } = useAuth();

  const items: KeyValue[] = [
    { label: 'Runtime detectors', value: config ? <ValueWithSource value={onOff(config.detectors)} /> : null },
    { label: 'Incident detection', value: config ? <ValueWithSource value={onOff(config.incidents)} /> : null },
    { label: 'Rollout tracking', value: config ? <ValueWithSource value={onOff(config.rolloutTracking)} /> : null },
    { label: 'Metrics store', value: config ? <ValueWithSource value={onOff(config.metricsStore, 'Configured', 'Not configured')} /> : null },
  ];

  return (
    <Section
      id="configuration"
      title="Settings"
      description="What core reports about how it is configured. Thresholds, provider settings and redaction rules are not exposed by core yet."
    >
      <Notice
        kind="info"
        title="Settings are read-only here"
        body="Core has no settings endpoint yet, so nothing on this page can be edited and no value is marked as a runtime override. Change a value in the Helm release and upgrade it; core re-reads its configuration when it restarts."
      />
      <KeyValueList label="Configuration reported by core" items={items} />
      <h3 className="kp-subheading">Changing settings</h3>
      {writes === 'disabled' ? (
        <>
          <p className="kp-prose">
            This dashboard is read-only: core runs in auth mode <Mono>none</Mono>, so every write is refused. To allow writes
            (settings, once they can be edited, and requests for suggestions or analyses), install with a dashboard token:
          </p>
          <CodeSnippet type="inline" feedback="Copied">
            {INSTALL_HINT}
          </CodeSnippet>
        </>
      ) : signedIn ? (
        <p className="kp-prose">You are signed in with a dashboard token, so writes are allowed unless core refuses one.</p>
      ) : (
        <>
          <p className="kp-prose">
            Core reports its auth mode only when a write is refused, so it is not known yet whether this session may change settings.
            In token mode, sign in with the dashboard token first.
          </p>
          <Button kind="ghost" size="sm" onClick={openSignIn}>
            Sign in with the token
          </Button>
        </>
      )}
    </Section>
  );
}

function ValueWithSource({ value }: { value: string | null }) {
  if (value === null) return <NotReported />;
  return (
    <span className="kp-settings__value">
      <span>{value}</span>
      <SourceTag />
    </span>
  );
}

/** The theme choice, which is also in the header (docs/specs/ui-design.md, "Themes"). */
export function AppearanceSection() {
  const { choice, setChoice } = useTheme();
  return (
    <Section id="appearance" title="Appearance" description="Dark is the default. System follows your operating system. The choice is kept in this browser.">
      <RadioButtonGroup
        legendText="Theme"
        name="kp-theme"
        valueSelected={choice}
        orientation="horizontal"
        onChange={(value) => setChoice(value as ThemeChoice)}
      >
        {THEME_CHOICES.map((id) => (
          <RadioButton key={id} id={`kp-theme-${id}`} labelText={THEME_LABELS[id]} value={id} />
        ))}
      </RadioButtonGroup>
      <p className="kp-prose">
        <Link as={RouterLink} to="/audit">
          Audit log: every LLM call and recorded action
        </Link>
      </p>
    </Section>
  );
}

/**
 * "About": only what the API reports. Core exposes no version, commit, auth mode, provider or
 * remediation mode (an API gap), so those read "Not reported". The provider and model come from the
 * newest audited provider call, and are labelled as such.
 */
export function AboutSection({ now }: { now: number }) {
  const overview = useOverview();
  const lastCall = useLastProviderCall();
  const { writes } = useWriteAccess();
  const { signedIn } = useAuth();
  const call = lastCall.data?.items[0]?.provider_call ?? null;

  const authMode =
    writes === 'disabled' ? (
      <>
        <Mono>none</Mono> <span className="kp-muted">(read-only: core refused a write)</span>
      </>
    ) : signedIn ? (
      <>
        <Mono>token</Mono> <span className="kp-muted">(you are signed in; core does not report its mode)</span>
      </>
    ) : (
      <NotReported>Not reported: core tells the dashboard only when it refuses a write</NotReported>
    );

  const items: KeyValue[] = [
    { label: 'Core version and commit', value: <NotReported>Not reported: core exposes no version endpoint yet</NotReported> },
    { label: 'Kubernetes version', value: overview.data?.cluster.version ? <Mono>{overview.data.cluster.version}</Mono> : null },
    { label: 'Auth mode', value: authMode },
    {
      label: 'AI provider and model',
      value: call ? (
        <span className="kp-cell-stack">
          <span>
            <Mono>{call.provider}</Mono> / <Mono>{call.model}</Mono>
          </span>
          <span className="kp-muted">
            From the newest audited provider call, <Timestamp iso={lastCall.data?.items[0]?.ts} relativeTo={now} />. Secrets are never shown.
          </span>
        </span>
      ) : lastCall.isSuccess ? (
        <NotReported>Not reported: no provider call is recorded yet</NotReported>
      ) : null,
    },
    { label: 'Remediation mode', value: <NotReported>Not reported: core exposes no remediation setting yet (advise only, in every mode)</NotReported> },
  ];

  return (
    <Section id="about" title="About" description="KubePulse advises and never applies a change to a cluster.">
      <KeyValueList label="About this KubePulse" items={items} />
    </Section>
  );
}
