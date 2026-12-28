import { Button, CodeSnippet, InlineLoading } from '@carbon/react';
import { useMemo, useState } from 'react';

import { useWriteAccess } from '../../api/access';
import { openSignIn, useAuth } from '../../api/auth';
import { useSettings, useUpdateSettings } from '../../api/hooks/settings';
import type { SettingField as Field, SettingsUpdate } from '../../api/types';
import { DataNotices } from '../../components/data/DataNotices';
import { Section } from '../../components/data/Section';
import { Loading, Loads } from '../../components/data/states';
import { Disclosure, Mono } from '../../components/data/text';
import { Notice, useNotify } from '../../components/feedback';
import { INSTALL_HINT } from '../findings/remediationErrors';
import { SettingField } from './SettingField';
import { readSettingsFailure, type SettingsFailure } from './settingsErrors';
import { controlFor, formatValue, fromEdit, groupFields, labelOf, RESTART_COMMAND, sameValue, toEdit, type Control, type EditValue } from './settingsModel';

interface Row {
  field: Field;
  control: Control;
  edit: EditValue;
  /** The control's own check of an edited value; null when fine or untouched. */
  clientError: string | null;
  /** The value to store, when edited, valid and different from the value in effect. */
  next: { value: unknown } | null;
}

interface Pending {
  sets: Row[];
  resets: { key: string; field: Field | null }[];
}

function ReviewChanges({
  pending,
  saving,
  onSave,
  onBack,
}: {
  pending: Pending;
  saving: boolean;
  onSave: () => void;
  onBack: () => void;
}) {
  const total = pending.sets.length + pending.resets.length;
  const restart =
    pending.sets.filter((r) => r.field.applies === 'restart').length + pending.resets.filter((r) => r.field?.applies === 'restart').length;
  return (
    <div className="kp-review" role="group" aria-labelledby="kp-review-title">
      <h3 id="kp-review-title" className="kp-subheading">
        These settings will change
      </h3>
      <ul className="kp-review__list" aria-label="Settings that will change">
        {pending.sets.map(({ field, next }) => (
          <li key={field.key} className="kp-review__item">
            <span className="kp-review__name">
              {labelOf(field.key)} <Mono>{field.key}</Mono>
              {field.applies === 'restart' ? <span className="kp-review__restart"> Applies on restart</span> : null}
            </span>
            <span className="kp-review__change">
              <Mono>{formatValue(field.value)}</Mono> to <Mono>{formatValue(next?.value)}</Mono>
            </span>
          </li>
        ))}
        {pending.resets.map(({ key, field }) => (
          <li key={key} className="kp-review__item">
            <span className="kp-review__name">
              {labelOf(key)} <Mono>{key}</Mono>
              {field?.applies === 'restart' ? <span className="kp-review__restart"> Applies on restart</span> : null}
            </span>
            <span className="kp-review__change">
              Remove the override{field ? <>, back to <Mono>{formatValue(field.config_value)}</Mono></> : ''}
            </span>
          </li>
        ))}
      </ul>
      {restart > 0 ? (
        <>
          <Notice
            kind="info"
            title={`${restart} of these ${restart === 1 ? 'applies' : 'apply'} only after core restarts`}
            body="They are stored now and show as restart pending until each core replica restarts. Live settings apply within 10 seconds."
          />
          <CodeSnippet type="inline" feedback="Copied">
            {RESTART_COMMAND}
          </CodeSnippet>
        </>
      ) : null}
      <div className="kp-review__actions">
        <Button kind="primary" size="md" onClick={onSave} disabled={saving}>
          {saving ? <InlineLoading description="Saving" /> : `Save ${total} ${total === 1 ? 'change' : 'changes'}`}
        </Button>
        <Button kind="secondary" size="md" onClick={onBack} disabled={saving}>
          Back to editing
        </Button>
      </div>
    </div>
  );
}

function WriteGate({ writesOff }: { writesOff: boolean }) {
  const { signedIn } = useAuth();
  return (
    <>
      <h3 className="kp-subheading">Changing settings</h3>
      {writesOff ? (
        <>
          <p className="kp-prose">
            This dashboard is read-only: core runs in auth mode <Mono>none</Mono>, so every write is refused. To allow writes (settings and
            requests for suggestions or analyses), install with a dashboard token:
          </p>
          <CodeSnippet type="inline" feedback="Copied">
            {INSTALL_HINT}
          </CodeSnippet>
        </>
      ) : signedIn ? (
        <p className="kp-prose">You are signed in with a dashboard token, so writes are allowed unless core refuses one.</p>
      ) : (
        <>
          <p className="kp-prose">In token mode, sign in with the dashboard token before saving a change.</p>
          <Button kind="ghost" size="sm" onClick={openSignIn}>
            Sign in with the token
          </Button>
        </>
      )}
    </>
  );
}

/**
 * "Settings" (docs/specs/ui-design.md, "Settings"): core's `GET /settings` as an editor. Each key's
 * control comes from its JSON Schema; edits are batched, reviewed, and sent as one `PUT`. Refusals
 * are shown at the field they name. Nothing here edits the AI endpoint or its key (they are in
 * About, read-only), and the redaction list can only grow.
 */
export function SettingsSection({ now }: { now: number }) {
  const query = useSettings();
  const update = useUpdateSettings();
  const notify = useNotify();
  const { writes } = useWriteAccess();
  const view = query.data;
  const writesOff = writes === 'disabled' || view?.writes_enabled === false;

  const [draft, setDraft] = useState<Readonly<Record<string, EditValue>>>({});
  const [resets, setResets] = useState<ReadonlySet<string>>(new Set());
  const [reviewing, setReviewing] = useState(false);
  const [failure, setFailure] = useState<SettingsFailure | null>(null);
  const [errors, setErrors] = useState<ReadonlyMap<string, string>>(new Map());
  const [saved, setSaved] = useState<{ count: number; restart: readonly string[] } | null>(null);

  const rows = useMemo<Row[]>(
    () =>
      (view?.fields ?? []).map((field) => {
        const control = controlFor(field.value_schema);
        const touched = field.key in draft;
        const edit = touched ? (draft[field.key] as EditValue) : toEdit(control, field.value);
        const parsed = touched ? fromEdit(control, edit) : null;
        return {
          field,
          control,
          edit,
          clientError: parsed && !parsed.ok ? parsed.error : null,
          next: parsed?.ok && !sameValue(parsed.value, field.value) ? { value: parsed.value } : null,
        };
      }),
    [view, draft],
  );

  const pending: Pending = useMemo(() => {
    const byKey = new Map((view?.fields ?? []).map((f) => [f.key, f]));
    return {
      sets: rows.filter((r) => r.next !== null && !resets.has(r.field.key)),
      resets: [...resets].map((key) => ({ key, field: byKey.get(key) ?? null })),
    };
  }, [rows, resets, view]);
  const invalidCount = rows.filter((r) => r.clientError !== null && !resets.has(r.field.key)).length;
  const total = pending.sets.length + pending.resets.length;

  function edit(key: string, value: EditValue) {
    setDraft((d) => ({ ...d, [key]: value }));
    setResets((r) => (r.has(key) ? new Set([...r].filter((k) => k !== key)) : r));
    setErrors((e) => (e.has(key) ? new Map([...e].filter(([k]) => k !== key)) : e));
    setSaved(null);
  }
  function reset(key: string) {
    setResets((r) => new Set([...r, key]));
    setDraft(({ [key]: _dropped, ...rest }) => {
      void _dropped;
      return rest;
    });
    setErrors((e) => (e.has(key) ? new Map([...e].filter(([k]) => k !== key)) : e));
    setSaved(null);
  }
  function undoReset(key: string) {
    setResets((r) => new Set([...r].filter((k) => k !== key)));
  }
  function discard() {
    setDraft({});
    setResets(new Set());
    setErrors(new Map());
    setFailure(null);
    setReviewing(false);
  }

  function save() {
    const body: SettingsUpdate = {};
    if (pending.sets.length > 0) body.set = Object.fromEntries(pending.sets.map((r) => [r.field.key, r.next?.value]));
    if (pending.resets.length > 0) body.reset = pending.resets.map((r) => r.key);
    const restart = [...pending.sets.map((r) => r.field), ...pending.resets.flatMap((r) => (r.field ? [r.field] : []))]
      .filter((f) => f.applies === 'restart')
      .map((f) => f.key);
    update.mutate(body, {
      onSuccess: () => {
        setDraft({});
        setResets(new Set());
        setErrors(new Map());
        setFailure(null);
        setReviewing(false);
        setSaved({ count: total, restart });
        notify({
          kind: 'success',
          surface: 'toast',
          title: 'Settings saved',
          body: `${total} ${total === 1 ? 'setting was' : 'settings were'} changed.${restart.length > 0 ? ' Some apply only after core restarts.' : ''}`,
        });
      },
      onError: (error) => {
        const read = readSettingsFailure(error);
        setFailure(read);
        setErrors(read.byKey);
        setReviewing(false);
      },
    });
  }

  const readOnly = writesOff;
  const frozen = readOnly || reviewing || update.isPending;
  const pendingRestart = view ? view.fields.filter((f) => f.pending_restart).map((f) => f.key) : [];
  const unmapped = failure ? [...failure.byKey].filter(([key]) => !rows.some((r) => r.field.key === key)) : [];
  const rejected = view?.rejected ?? [];

  return (
    <Section
      id="configuration"
      title="Settings"
      description="The settings core lets you change while it runs. A change is stored as a runtime override and audited; the chart or config file value stays as it was and can be restored per setting."
    >
      <DataNotices query={query} what="the settings" />
      <Loads pending={query.isPending} skeleton={<Loading what="the settings" />}>
        {view ? (
          <>
            {readOnly ? (
              <Notice
                kind="info"
                title="Settings are read-only here"
                body="Core refuses writes in auth mode none, so the values below cannot be edited. Change a value in the Helm release and upgrade it; core re-reads its configuration when it restarts."
              />
            ) : null}
            {saved ? (
              <Notice
                kind="success"
                title={`Saved ${saved.count} ${saved.count === 1 ? 'change' : 'changes'}`}
                body={
                  saved.restart.length > 0
                    ? `${saved.restart.map(labelOf).join(', ')} ${saved.restart.length === 1 ? 'applies' : 'apply'} when core restarts. Live settings apply within 10 seconds.`
                    : 'Live settings apply within 10 seconds on every replica.'
                }
              />
            ) : null}
            {pendingRestart.length > 0 ? (
              <>
                <Notice
                  kind="warning"
                  title={`${pendingRestart.length} ${pendingRestart.length === 1 ? 'setting is' : 'settings are'} waiting for a core restart`}
                  body={`${pendingRestart.map(labelOf).join(', ')}. The stored value is not in effect until each core replica restarts:`}
                />
                <CodeSnippet type="inline" feedback="Copied">
                  {RESTART_COMMAND}
                </CodeSnippet>
              </>
            ) : null}
            {rejected.length > 0 ? (
              <>
                <Notice
                  kind="warning"
                  title="Core could not apply some stored overrides"
                  body={rejected.map((r) => `${r.key}: ${r.reason}`).join(' ')}
                />
                {rejected.map((r) => (
                  <Button key={r.key} kind="ghost" size="sm" disabled={frozen || resets.has(r.key)} onClick={() => reset(r.key)}>
                    {`Remove the stored override of ${r.key}`}
                  </Button>
                ))}
              </>
            ) : null}
            {failure && (failure.general || unmapped.length > 0 || failure.byKey.size > 0) && failure.session !== 'writes-disabled' ? (
              <>
                <Notice
                  kind="error"
                  title={failure.title}
                  body={
                    failure.general ??
                    (failure.byKey.size > 0 ? 'Nothing was saved. Each refused setting says why below; fix it and review again.' : undefined)
                  }
                            />
                {unmapped.map(([key, message]) => (
                  <p key={key} className="kp-prose">
                    <Mono>{key}</Mono>: {message}
                  </p>
                ))}
              </>
            ) : null}

            {groupFields(view.fields).map(({ group, fields }) => (
              <div key={group.id} className="kp-setting-group" role="group" aria-labelledby={`kp-group-${group.id}`}>
                <h3 id={`kp-group-${group.id}`} className="kp-subheading">
                  {group.title}
                </h3>
                {group.description ? <p className="kp-muted kp-setting-group__description">{group.description}</p> : null}
                <div className="kp-setting-group__fields">
                  {fields.map((field) => {
                    const row = rows.find((r) => r.field.key === field.key);
                    if (!row) return null;
                    return (
                      <SettingField
                        key={field.key}
                        field={field}
                        control={row.control}
                        edit={row.edit}
                        onEdit={(value) => edit(field.key, value)}
                        disabled={frozen}
                        error={errors.get(field.key) ?? row.clientError}
                        resetting={resets.has(field.key)}
                        onReset={() => reset(field.key)}
                        onUndoReset={() => undoReset(field.key)}
                        now={now}
                      />
                    );
                  })}
                </div>
              </div>
            ))}

            {!readOnly ? (
              reviewing ? (
                <ReviewChanges pending={pending} saving={update.isPending} onSave={save} onBack={() => setReviewing(false)} />
              ) : (
                <div className="kp-review__actions">
                  <Button kind="primary" size="md" disabled={total === 0 || invalidCount > 0 || update.isPending} onClick={() => setReviewing(true)}>
                    {total === 0 ? 'Review changes' : `Review ${total} ${total === 1 ? 'change' : 'changes'}`}
                  </Button>
                  {total > 0 || Object.keys(draft).length > 0 || failure ? (
                    <Button kind="ghost" size="md" onClick={discard}>
                      Discard changes
                    </Button>
                  ) : null}
                  {invalidCount > 0 ? (
                    <span className="kp-muted">{`${invalidCount} ${invalidCount === 1 ? 'value needs' : 'values need'} fixing first.`}</span>
                  ) : null}
                </div>
              )
            ) : null}

            <p className="kp-muted">
              The AI endpoint and API key are set by the chart and never edited here (see About). The redaction list can only grow: removing a mask
              the chart sets needs a chart change.
            </p>
            <Disclosure label="Show the configuration in effect" openLabel="Hide the configuration in effect">
              <p className="kp-muted">Secrets appear as Secret names only, and URLs have their user-info and query values removed.</p>
              <CodeSnippet type="multi" feedback="Copied" aria-label="Configuration in effect">
                {JSON.stringify(view.settings, null, 2)}
              </CodeSnippet>
            </Disclosure>
            <WriteGate writesOff={writesOff} />
          </>
        ) : null}
      </Loads>
    </Section>
  );
}
