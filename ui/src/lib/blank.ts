/**
 * Whether a value is empty for display: null, undefined, blank, or the literal text "None" or
 * "null". The literal forms are defensive: a Python `None` that reached a string field would
 * otherwise show as the word "None" (docs/specs/ui-design.md, "Presenting data").
 */
export function isBlank(value: unknown): value is null | undefined | '' {
  if (value === null || value === undefined) return true;
  if (typeof value !== 'string') return false;
  const trimmed = value.trim();
  return trimmed === '' || trimmed === 'None' || trimmed === 'null';
}
