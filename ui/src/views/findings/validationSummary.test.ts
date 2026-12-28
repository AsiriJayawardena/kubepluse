import { describe, expect, it } from 'vitest';

import type { Remediation, ValidationStep } from '../../api/types';
import { completedJob, insufficientJob, rejectedJob, validationFixture } from '../../test/fixtures';
import { remediationJobView, summarizeValidation, type ValidationResult } from './validationSummary';

type Status = ValidationStep['status'];

const STATUSES: readonly Status[] = ['pass', 'fail', 'skipped'];
const NAMES = validationFixture.steps.map((s) => s.name);

/** Every way seven checks can end: 3^7 reports. */
function* everyOutcome(): Generator<Status[]> {
  const total = STATUSES.length ** NAMES.length;
  for (let code = 0; code < total; code++) {
    let rest = code;
    yield NAMES.map(() => {
      const status = STATUSES[rest % STATUSES.length] as Status;
      rest = Math.floor(rest / STATUSES.length);
      return status;
    });
  }
}

function report(statuses: readonly Status[], valid: boolean): ValidationResult {
  return { valid, unsafe: [], steps: NAMES.map((name, i) => ({ name, status: statuses[i] as Status, detail: '' })) };
}

function withSteps(change: (step: ValidationStep) => Status): ValidationResult {
  return { ...validationFixture, steps: validationFixture.steps.map((s) => ({ ...s, status: change(s) })) };
}

describe('a checkmark is a claim', () => {
  it('gives a report one only when every check ran and passed, over every possible outcome', () => {
    for (const statuses of everyOutcome()) {
      for (const valid of [true, false]) {
        const { state } = summarizeValidation(report(statuses, valid));
        const earned = valid && statuses.every((s) => s === 'pass');
        if ((state === 'ok') !== earned) {
          expect.fail(`${statuses.join(' ')} (valid ${valid}) reads as ${state}`);
        }
      }
    }
  });

  it('gives a job one only when it left a patch and every check ran and passed', () => {
    const suggestions = [null, completedJob.suggestion, insufficientJob.suggestion];
    for (const state of ['queued', 'running', 'completed', 'failed'] as const) {
      for (const suggestion of suggestions) {
        for (const statuses of everyOutcome()) {
          const job = {
            state,
            suggestion,
            validation: { ...validationFixture, ...report(statuses, statuses.every((s) => s !== 'fail')) },
          } as Remediation;
          const view = remediationJobView(job);
          const earned = state === 'completed' && suggestion?.status === 'ok' && statuses.every((s) => s === 'pass');
          if ((view.state === 'ok') !== earned) {
            expect.fail(`${state}, suggestion ${suggestion?.status ?? 'none'}, ${statuses.join(' ')}: ${view.label}`);
          }
        }
      }
    }
  });
});

describe('summarizeValidation', () => {
  it('counts what ran and what did not', () => {
    expect(summarizeValidation(validationFixture)).toEqual({ state: 'partial', text: '3 passed, 4 not run' });
  });

  it('counts an effect check that cannot tell as not run, and reads a report from before the step existed', () => {
    expect(summarizeValidation(withSteps((s) => (s.name === 'effect' ? 'skipped' : s.status))).text).toBe('2 passed, 5 not run');
    const old = { ...validationFixture, steps: validationFixture.steps.filter((s) => s.name !== 'effect') };
    expect(summarizeValidation(old).text).toBe('2 passed, 4 not run');
  });

  it('says so when every check ran and passed', () => {
    expect(summarizeValidation(withSteps(() => 'pass'))).toEqual({ state: 'ok', text: 'All 7 checks passed' });
  });

  it('names the failed check', () => {
    const failedAt = (name: ValidationStep['name']) => ({
      ...withSteps((s) => (s.name === name ? 'fail' : s.status)),
      valid: false,
    });
    expect(summarizeValidation(failedAt('schema'))).toEqual({ state: 'failed', text: 'Not valid: the schema check failed' });
    expect(summarizeValidation(failedAt('effect'))).toEqual({ state: 'failed', text: 'Not valid: the effect check failed' });
    expect(summarizeValidation(failedAt('dry_run')).text).toBe('Not valid: the server dry run check failed');
  });

  it('claims nothing when nothing ran', () => {
    expect(summarizeValidation(withSteps(() => 'skipped'))).toEqual({ state: 'unknown', text: 'No check ran' });
    expect(summarizeValidation({ valid: true, unsafe: [], steps: [] })).toEqual({ state: 'unknown', text: 'No check ran' });
    expect(summarizeValidation({ ...withSteps(() => 'skipped'), valid: false }).text).toBe('No patch to check');
  });
});

describe('remediationJobView', () => {
  it('names a finished job by its result, never "Completed"', () => {
    expect(remediationJobView(completedJob)).toEqual({ state: 'partial', label: 'Ready to review, partly checked' });
    expect(remediationJobView({ ...completedJob, validation: { ...validationFixture, ...withSteps(() => 'pass') } })).toEqual({
      state: 'ok',
      label: 'Ready to review',
    });
    expect(remediationJobView(insufficientJob)).toEqual({ state: 'unknown', label: 'No patch: not enough evidence' });
    expect(remediationJobView({ ...completedJob, validation: null })).toEqual({ state: 'unknown', label: 'Not checked' });
  });

  it('never calls a patch that is flagged unsafe plainly ready', () => {
    const flagged = (valid: boolean, borderline = false) =>
      remediationJobView({
        ...completedJob,
        validation: { ...validationFixture, ...withSteps(() => 'pass'), valid, unsafe: [{ category: 'touches_kube_system', detail: 'The patch targets kube-system.', path: null, borderline }] },
      });
    expect(flagged(true)).toEqual({ state: 'investigate', label: 'Ready to review, flagged unsafe' });
    expect(flagged(true, true).label).toBe('Ready to review');
    expect(flagged(false).label).not.toMatch(/Ready/);
  });

  it('says what rejected an answer', () => {
    expect(remediationJobView(rejectedJob)).toEqual({ state: 'failed', label: 'Failed: rejected by the schema check' });
    expect(remediationJobView({ ...completedJob, suggestion: null, validation: null }).label).toBe('Failed: no usable answer');
  });
});
