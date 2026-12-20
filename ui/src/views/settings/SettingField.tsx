import { Button, Checkbox, CheckboxGroup, NumberInput, Select, SelectItem, Tag, TextArea, TextInput } from '@carbon/react';

import type { SettingField as Field } from '../../api/types';
import { Mono } from '../../components/data/text';
import { Timestamp } from '../../components/data/Timestamp';
import { StateLabel } from '../../components/status/StateLabel';
import { formatValue, labelOf, MASK_KEY, optionLabel, type Control, type EditValue } from './settingsModel';

export interface SettingFieldProps {
  field: Field;
  control: Control;
  /** The control's current value (the draft, or the value in effect). */
  edit: EditValue;
  onEdit: (value: EditValue) => void;
  /** Disabled: read-only (writes off), reviewing or saving. */
  disabled: boolean;
  /** The message to show at the field: core's refusal, or this page's own check. */
  error: string | null;
  /** The field is queued to go back to the config file's value. */
  resetting: boolean;
  onReset: () => void;
  onUndoReset: () => void;
  now: number;
}

/** The chart's masks, which an override can add to but never remove (api.md, "Settings"). */
function lockedOptions(field: Field): readonly string[] {
  if (field.key !== MASK_KEY || !Array.isArray(field.config_value)) return [];
  return field.config_value.filter((v): v is string => typeof v === 'string');
}

function Input({ field, control, edit, onEdit, disabled, error }: Pick<SettingFieldProps, 'field' | 'control' | 'edit' | 'onEdit' | 'disabled' | 'error'>) {
  const id = `kp-setting-${field.key}`;
  const label = labelOf(field.key);
  const invalid = error !== null;
  switch (control.kind) {
    case 'enum':
      return (
        <Select id={id} labelText={label} size="md" value={String(edit)} disabled={disabled} invalid={invalid} invalidText={error ?? undefined} onChange={(e) => onEdit(e.target.value)}>
          {control.options.map((o) => (
            <SelectItem key={o} value={o} text={optionLabel(o)} />
          ))}
        </Select>
      );
    case 'number':
      return (
        <NumberInput
          id={id}
          label={label}
          size="md"
          value={typeof edit === 'number' ? edit : ''}
          min={control.min ?? undefined}
          max={control.max ?? undefined}
          step={control.integer ? 1 : 0.05}
          allowEmpty
          hideSteppers
          disabled={disabled}
          invalid={invalid}
          invalidText={error ?? ''}
          helperText={control.nullable ? 'Leave empty for none.' : undefined}
          onChange={(_e, state) => onEdit(state.value === '' ? '' : Number(state.value))}
        />
      );
    case 'boolean':
      return (
        <CheckboxGroup legendText={label} invalid={invalid} invalidText={error ?? undefined} disabled={disabled}>
          <Checkbox id={id} labelText="On" checked={edit === true} disabled={disabled} onChange={(_e, { checked }) => onEdit(checked)} />
        </CheckboxGroup>
      );
    case 'multi': {
      const locked = lockedOptions(field);
      const selected = Array.isArray(edit) ? (edit as readonly string[]) : [];
      return (
        <CheckboxGroup legendText={label} invalid={invalid} invalidText={error ?? undefined} disabled={disabled}>
          {control.options.map((option) => {
            const isLocked = locked.includes(option);
            return (
              <Checkbox
                key={option}
                id={`${id}-${option}`}
                labelText={option}
                helperText={isLocked ? 'Set by the chart: locked' : undefined}
                checked={isLocked || selected.includes(option)}
                disabled={disabled || isLocked}
                onChange={(_e, { checked }) => {
                  const next = checked ? [...selected, option] : selected.filter((s) => s !== option);
                  onEdit(control.options.filter((o) => locked.includes(o) || next.includes(o)));
                }}
              />
            );
          })}
        </CheckboxGroup>
      );
    }
    case 'text':
      return <TextInput id={id} labelText={label} size="md" value={String(edit)} disabled={disabled} invalid={invalid} invalidText={error ?? undefined} onChange={(e) => onEdit(e.target.value)} />;
    case 'json':
      return (
        <TextArea
          id={id}
          labelText={label}
          rows={8}
          className="kp-setting__json"
          value={String(edit)}
          disabled={disabled}
          invalid={invalid}
          invalidText={error ?? undefined}
          helperText="A JSON list, as in the chart values."
          onChange={(e) => onEdit(e.target.value)}
        />
      );
  }
}

/**
 * One editable setting: its control (generated from the key's JSON Schema), what it does, whether it
 * applies live or on restart, where the value in effect comes from, and "Reset to config value".
 */
export function SettingField(props: SettingFieldProps) {
  const { field, control, resetting, onReset, onUndoReset, disabled, now } = props;
  const label = labelOf(field.key);
  const locked = lockedOptions(field);
  return (
    <div className={['kp-setting', control.kind === 'json' ? 'kp-setting--wide' : null].filter(Boolean).join(' ')} role="group" aria-label={`${label} setting`}>
      <Input {...props} />
      <p className="kp-setting__description">{field.description}</p>
      {locked.length > 0 ? (
        <p className="kp-muted kp-setting__note">
          Masks set by the chart ({locked.join(', ')}) stay locked: an override can only add masks, and removing one needs a chart change.
        </p>
      ) : null}
      <div className="kp-setting__meta">
        <Mono>{field.key}</Mono>
        <Tag type="gray" size="sm" className="kp-settings__source">
          {field.applies === 'live' ? 'Applies live' : 'Applies on restart'}
        </Tag>
        {field.origin === 'override' ? (
          <Tag type="blue" size="sm" className="kp-settings__source">
            Runtime override
          </Tag>
        ) : (
          <Tag type="gray" size="sm" className="kp-settings__source">
            Chart or config file
          </Tag>
        )}
        {field.pending_restart ? <StateLabel state="investigate" label="Restart pending" /> : null}
      </div>
      {field.override ? (
        <p className="kp-muted kp-setting__note">
          Override set by <Mono>{field.override.updated_by}</Mono>, <Timestamp iso={field.override.updated_at} relativeTo={now} />. Config value:{' '}
          <Mono>{formatValue(field.config_value)}</Mono>.
          {field.pending_restart ? ' The new value applies when core next restarts.' : ''}
        </p>
      ) : null}
      {resetting ? (
        <p className="kp-setting__note">
          Will go back to the config value: <Mono>{formatValue(field.config_value)}</Mono>.{' '}
          <Button kind="ghost" size="sm" onClick={onUndoReset} disabled={disabled}>
            Keep the override
          </Button>
        </p>
      ) : field.override ? (
        <Button kind="ghost" size="sm" onClick={onReset} disabled={disabled} aria-label={`Reset ${label} to its config value`}>
          Reset to config value
        </Button>
      ) : null}
    </div>
  );
}
