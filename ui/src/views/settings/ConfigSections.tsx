import { Link, RadioButton, RadioButtonGroup, Tag } from '@carbon/react';
import { Link as RouterLink } from 'react-router';

import { useAbout, useCoreWriteGate } from '../../api/hooks/settings';
import { useOverview } from '../../api/hooks';
import type { About } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { KeyValueList, type KeyValue } from '../../components/data/KeyValueList';
import { Section } from '../../components/data/Section';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { StateLabel } from '../../components/status/StateLabel';
import { THEME_CHOICES, type ThemeChoice } from '../../theme/theme';
import { useTheme } from '../../theme/theme-context';

const THEME_LABELS: Readonly<Record<ThemeChoice, string>> = { dark: 'Dark', light: 'Light', system: 'System' };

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

/** Core's mode names as the install uses them. */
const AUTH_TEXT: Readonly<Record<About['auth_mode'], string>> = {
  none: 'Read-only: every write is refused',
  token: 'A dashboard token is needed to write',
  oidc: 'Sign-in through the identity proxy',
};

const REMEDIATION_TEXT: Readonly<Record<About['remediation']['mode'], string>> = {
  none: 'Off: no model is called',
  advise: 'Advise only: suggestions and explanations, nothing is applied',
  'pull-request': 'Pull request: validated patches can be proposed to Git, never applied to the cluster',
};

const EXPLAIN_TEXT: Readonly<Record<About['incidents']['explain'], string>> = {
  off: 'Off',
  on_demand: 'On demand: only when someone asks',
  auto: 'Automatic for high and critical incidents, and on demand',
};

function Yes({ value, yes, no }: { value: boolean; yes: string; no: string }) {
  return <StateLabel state={value ? 'ok' : 'investigate'} label={value ? yes : no} />;
}

/** Everything `GET /about` reports as rows; null values read "Not reported yet" until it loads. */
function aboutItems(about: About | undefined, kubernetesVersion: string | null, now: number): KeyValue[] {
  const r = about?.remediation;
  const commit = about?.commit;
  return [
    {
      label: 'Core version',
      value: about ? (
        <span className="kp-settings__value">
          <Mono>{about.version}</Mono>
          {commit ? <Mono>{commit.slice(0, 12)}</Mono> : <span className="kp-muted">commit unknown (a source checkout)</span>}
        </span>
      ) : null,
    },
    { label: 'Kubernetes version', value: kubernetesVersion ? <Mono>{kubernetesVersion}</Mono> : null },
    { label: 'Cluster name', value: about ? (about.cluster_name ? <Mono>{about.cluster_name}</Mono> : <span className="kp-muted">Not set</span>) : null },
    {
      label: 'Auth mode',
      value: about ? (
        <span className="kp-settings__value">
          <Mono>{about.auth_mode}</Mono>
          <Yes value={about.writes_enabled} yes="Writes allowed" no="Read-only" />
          <span className="kp-muted">{AUTH_TEXT[about.auth_mode]}</span>
        </span>
      ) : null,
    },
    { label: 'Findings store', value: about ? <Mono>{about.store}</Mono> : null },
    {
      label: 'This replica',
      value: about ? (
        <span className="kp-settings__value">
          <span>{about.leader ? 'Leader' : 'Standby'}</span>
          <span className="kp-muted">
            started <Timestamp iso={about.started_at} relativeTo={now} />
          </span>
        </span>
      ) : null,
    },
    { label: 'Remediation mode', value: r ? REMEDIATION_TEXT[r.mode] : null },
    { label: 'Explain with AI', value: about ? EXPLAIN_TEXT[about.incidents.explain] : null },
    {
      label: 'AI provider and model',
      value: r ? (
        r.provider ? (
          <span>
            <Mono>{r.provider}</Mono> / <Mono>{r.model}</Mono>
          </span>
        ) : (
          <span className="kp-muted">No provider configured</span>
        )
      ) : null,
    },
    {
      label: 'AI endpoint',
      value: r ? (
        r.endpoint ? (
          <span className="kp-cell-stack">
            <span className="kp-settings__value">
              <Mono>{r.endpoint}</Mono>
              <Tag type={r.cluster_local ? 'blue' : 'gray'} size="sm" className="kp-settings__source">
                {r.cluster_local ? 'Stays in the cluster' : 'Outside the cluster'}
              </Tag>
            </span>
            <span className="kp-muted">Scheme, host and port only. Set by the chart, so it is never edited here.</span>
          </span>
        ) : (
          <span className="kp-muted">Not configured</span>
        )
      ) : null,
    },
    {
      label: 'AI API key',
      value: r ? (
        r.api_key_secret || r.api_key_file ? (
          <span className="kp-cell-stack">
            <span className="kp-settings__value">
              {r.api_key_secret ? <Mono>{r.api_key_secret}</Mono> : null}
              <Yes value={r.api_key_mounted} yes="Key file mounted" no="Key file not mounted" />
            </span>
            {r.api_key_file ? <Mono>{r.api_key_file}</Mono> : null}
            <span className="kp-muted">The Secret&apos;s name and the file path only. The key itself is never returned or shown, and is not editable here.</span>
          </span>
        ) : (
          <span className="kp-muted">No key configured</span>
        )
      ) : null,
    },
    {
      label: 'Redaction',
      value: r ? (
        <span className="kp-settings__value">
          <Yes value={r.redaction.enabled} yes="On" no="Off" />
          {r.redaction.mask.length > 0 ? <Mono>{r.redaction.mask.join(', ')}</Mono> : <span className="kp-muted">No masks</span>}
        </span>
      ) : null,
    },
    { label: 'Incident detection', value: about ? <Yes value={about.incidents.enabled} yes="On" no="Off" /> : null },
  ];
}

/**
 * "About": what `GET /about` reports (docs/specs/api.md, "About"): core's version and commit, auth
 * mode, store, leader, the AI provider as configured, and redaction. No secret is ever shown: the
 * endpoint is cut to scheme, host and port, and the key is a Secret name and a file path.
 */
export function AboutSection({ now }: { now: number }) {
  const about = useAbout();
  const overview = useOverview();
  useCoreWriteGate(about.data?.writes_enabled);
  return (
    <Section id="about" title="About" description="KubePulse advises and never applies a change to a cluster.">
      <DataNotices query={about} what="what core reports about itself" />
      <KeyValueList label="About this KubePulse" items={aboutItems(about.data, overview.data?.cluster.version ?? null, now)} />
    </Section>
  );
}
