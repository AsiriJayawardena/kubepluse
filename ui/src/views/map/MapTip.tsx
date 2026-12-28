import { Mono } from '../../components/data/text';
import { StateLabel } from '../../components/status/StateLabel';
import type { MapIndex } from './mapModel';
import { tipWords, type Tip } from './tipOf';

/** One tooltip for the whole map. Hidden from screen readers: the name of every part says the same. */
export function MapTip({ tip, index }: { tip: Tip | null; index: MapIndex }) {
  if (!tip) return null;
  const { name, what, state, reason } = tipWords(index, tip);
  return (
    <div className={`kp-map__tip${tip.below ? ' kp-map__tip--below' : ''}`} style={{ left: tip.x, top: tip.y }} aria-hidden="true">
      <span className="kp-map__tip-name">{name}</span>
      {what ? <span className="kp-map__second">{what}</span> : null}
      {state ? <StateLabel {...state} /> : null}
      {reason ? <Mono>{reason}</Mono> : null}
    </div>
  );
}
