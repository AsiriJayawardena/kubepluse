/**
 * Core sends `fix.updated` also when a signal or a person's decision changes, with the state the fix is in
 * already. Only a new state is news (docs/specs/ui-design.md, "What raises what").
 */
import type { StreamEvent } from './stream';

/** `isNews(event)`: false for a `fix.updated` whose state this page has heard before. Other events are news. */
export function createFixNews(): (event: StreamEvent) => boolean {
  const last = new Map<string, unknown>();
  return (event) => {
    if (event.type !== 'fix.updated' || typeof event.data !== 'object' || event.data === null) return true;
    const { id, state } = event.data as Record<string, unknown>;
    if (typeof id !== 'string') return true;
    const isNew = last.get(id) !== state;
    last.set(id, state);
    return isNew;
  };
}
