import { useParams } from 'react-router';

import { PlaceholderPage } from '../../components/shell/PlaceholderPage';

/** Route `/nodes/:name`. */
export function NodeDetailView() {
  const { name = '' } = useParams();
  return (
    <PlaceholderPage
      title="Node detail"
      description={
        <>
          Node <code className="kp-code">{name}</code>.
        </>
      }
      planned={[
        'Facts and probes',
        'Feature series',
        'Log-template trends (new and error templates)',
        'Findings',
      ]}
    />
  );
}
