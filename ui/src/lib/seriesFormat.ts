/**
 * Value formatting for chart series, by the `unit` core reports (docs/specs/api.md, "Series
 * catalogue"): ratio → %, seconds → ms or s, cores, bytes → KiB, MiB or GiB, bool. Anything else
 * is shown as a plain number followed by the unit string.
 */
import { formatPercent } from './format';

const KIB = 1024;
const MIB = KIB * 1024;
const GIB = MIB * 1024;

/** `3`, `3.5`, `0.25`: up to `digits` decimals, trailing zeros dropped. */
function trimmed(value: number, digits: number): string {
  return Number(value.toFixed(digits)).toString();
}

export function formatSeconds(seconds: number): string {
  const abs = Math.abs(seconds);
  if (abs < 1) {
    const ms = seconds * 1_000;
    return `${trimmed(ms, Math.abs(ms) < 10 ? 1 : 0)} ms`;
  }
  return `${trimmed(seconds, abs < 10 ? 2 : 1)} s`;
}

export function formatCores(cores: number): string {
  const value = trimmed(cores, Math.abs(cores) < 10 ? 2 : 1);
  return `${value} ${value === '1' ? 'core' : 'cores'}`;
}

export function formatBytes(bytes: number): string {
  const abs = Math.abs(bytes);
  if (abs >= GIB) return `${trimmed(bytes / GIB, abs / GIB < 10 ? 2 : 1)} GiB`;
  if (abs >= MIB) return `${trimmed(bytes / MIB, abs / MIB < 10 ? 1 : 0)} MiB`;
  if (abs >= KIB) return `${trimmed(bytes / KIB, 0)} KiB`;
  return `${trimmed(bytes, 0)} B`;
}

/** Formats one sample for the axis, tooltip and table. */
export function formatSeriesValue(value: number, unit: string | null | undefined): string {
  switch (unit) {
    case 'ratio':
      return formatPercent(value);
    case 'seconds':
      return formatSeconds(value);
    case 'cores':
      return formatCores(value);
    case 'bytes':
      return formatBytes(value);
    case 'bool':
      return value >= 0.5 ? 'Active' : 'Inactive';
    case 'risk':
      // A rollout's window risk (0 to 1): two decimals, the way the detectors report it.
      return value.toFixed(2);
    default:
      return unit ? `${trimmed(value, 2)} ${unit}` : trimmed(value, 2);
  }
}

/** Left-axis title for a unit. */
export function unitAxisTitle(unit: string | null | undefined): string {
  switch (unit) {
    case 'ratio':
      return 'Share';
    case 'seconds':
      return 'Latency';
    case 'cores':
      return 'CPU (cores)';
    case 'bytes':
      return 'Memory';
    case 'bool':
      return 'State';
    case 'risk':
      return 'Risk';
    default:
      return unit ?? 'Value';
  }
}
