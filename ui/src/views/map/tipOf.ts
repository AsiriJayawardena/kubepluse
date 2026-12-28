import { partKey, partKind, type MapIndex, type PartId } from './mapModel';
import { detailsOf } from './mapRelations';
import { podReason, stateSign, type Label } from './mapWords';

/** The part a tooltip is about, and where in the frame it stands. */
export interface Tip {
  id: PartId;
  /** The name of the part's button, for a part whose details are not known. */
  name: string;
  x: number;
  y: number;
  /** Under the part, where there is no room above it. */
  below: boolean;
}

export interface TipWords {
  name: string;
  what: string | null;
  state: Label | null;
  reason: string | null;
}

const HALF = 140;
const HEIGHT = 96;

export function tipOf(part: HTMLElement, frame: HTMLElement): Tip {
  const box = frame.getBoundingClientRect();
  const rect = part.getBoundingClientRect();
  const below = rect.top - box.top < HEIGHT;
  return {
    id: part.dataset.part as PartId,
    name: part.getAttribute('aria-label') ?? '',
    x: Math.min(Math.max(rect.left - box.left + rect.width / 2, HALF + 8), Math.max(HALF + 8, box.width - HALF - 8)),
    y: (below ? rect.bottom : rect.top) - box.top,
    below,
  };
}

/** What it says: worked out from every answer anew, because it can stay open while the part gets better or worse. */
export function tipWords(index: MapIndex, { id, name }: Tip): TipWords {
  const details = detailsOf(index, id);
  const key = partKey(id);
  if (details) {
    const pod = partKind(id) === 'pod' ? index.pods.get(key) : undefined;
    return { name: details.name, what: details.what, state: details.state, reason: pod ? podReason(pod) : null };
  }
  if (partKind(id) !== 'pod') return { name, what: null, state: null, reason: null };
  // The box under the pointer keeps a pod that has left, as "Leaving" (mapModel.ts, `holdBox`).
  const { state, word } = stateSign('leaving');
  return { name: key.slice(key.indexOf('/') + 1), what: `Pod in ${key.slice(0, key.indexOf('/'))}`, state: { state, label: word }, reason: null };
}
