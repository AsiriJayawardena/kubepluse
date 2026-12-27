import { Mono } from '../../components/data/text';
import { StateLabel } from '../../components/status/StateLabel';
import type { Tip } from './tipOf';

/** One tooltip for the whole map. Hidden from screen readers: the name of every part says the same. */
export function MapTip({ tip }: { tip: Tip | null }) {
  if (!tip) return null;
  return (
    <div className={`kp-map__tip${tip.below ? ' kp-map__tip--below' : ''}`} style={{ left: tip.x, top: tip.y }} aria-hidden="true">
      <span className="kp-map__tip-name">{tip.name}</span>
      {tip.what ? <span className="kp-map__second">{tip.what}</span> : null}
      {tip.state ? <StateLabel {...tip.state} /> : null}
      {tip.reason ? <Mono>{tip.reason}</Mono> : null}
    </div>
  );
}
