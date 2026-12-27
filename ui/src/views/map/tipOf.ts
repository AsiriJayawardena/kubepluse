import { partKey, partKind, type MapIndex, type PartId } from './mapModel';
import { detailsOf } from './mapRelations';
import { podReason, type Label } from './mapWords';

export interface Tip {
  name: string;
  what: string | null;
  state: Label | null;
  reason: string | null;
  x: number;
  y: number;
  /** Under the part, where there is no room above it. */
  below: boolean;
}

const HALF = 140;
const HEIGHT = 96;

/** What the tooltip of a part says, and where in the frame it stands. */
export function tipOf(part: HTMLElement, frame: HTMLElement, index: MapIndex): Tip {
  const id = part.dataset.part as PartId;
  const details = detailsOf(index, id);
  const pod = partKind(id) === 'pod' ? index.pods.get(partKey(id)) : undefined;
  const box = frame.getBoundingClientRect();
  const rect = part.getBoundingClientRect();
  const below = rect.top - box.top < HEIGHT;
  return {
    name: details?.name ?? part.getAttribute('aria-label') ?? '',
    what: details?.what ?? null,
    state: details?.state ?? null,
    reason: pod ? podReason(pod) : null,
    x: Math.min(Math.max(rect.left - box.left + rect.width / 2, HALF + 8), Math.max(HALF + 8, box.width - HALF - 8)),
    y: (below ? rect.bottom : rect.top) - box.top,
    below,
  };
}
