import { useParams } from 'react-router';

import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/findings/:id`. */
export function FindingDetailView() {
  const { id = '' } = useParams();
  return (
    <PlaceholderPage
      title="Finding detail"
      description={
        <>
          Finding <code className="kp-code">{id}</code>, with its evidence one click away.
        </>
      }
      planned={[
        'Evidence: selector before and after with the node sets; contributing signals',
        'KB entry with source links and quotes',
        'Suggestions with the step-by-step validation report, unsafe flags and the patch diff',
        'Actions: Request suggestion; Open PR (when allowed)',
      ]}
    />
  );
}
