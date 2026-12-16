import { formatRisk, RISK_BAND_LABEL, riskBand, type RiskBand } from '../../lib/risk';
import { StateLabel, type StateKind } from './StateLabel';

/** Icon shape per band, so the band never rides on colour alone: neutral circle, triangle, pause. */
const BAND_STATE: Readonly<Record<RiskBand, StateKind>> = {
  low: 'unknown',
  investigate: 'investigate',
  high: 'pause',
};

/** A detection's risk as a band label and the number: "High · 0.84". */
export function RiskLabel({ risk, showValue = true }: { risk: number; showValue?: boolean }) {
  const band = riskBand(risk);
  return <StateLabel state={BAND_STATE[band]} label={showValue ? `${RISK_BAND_LABEL[band]} · ${formatRisk(risk)}` : RISK_BAND_LABEL[band]} />;
}
