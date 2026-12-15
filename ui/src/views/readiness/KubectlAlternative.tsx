import { CodeSnippet } from '@carbon/react';

import { kubectlManifest } from './readinessModel';

/**
 * The read-only alternative to "Run assessment": apply an UpgradeAssessment with kubectl. Core's
 * controller runs it like one created through the API (docs/specs/crds.md).
 */
export function KubectlAlternative({ target }: { target: string }) {
  const manifest = kubectlManifest(target);
  return (
    <div className="kp-kubectl">
      <p className="kp-prose">
        Run this with a kubeconfig that may create <code className="kp-code">UpgradeAssessment</code> objects. The
        result appears in the list below.
      </p>
      <CodeSnippet
        type="multi"
        feedback="Copied"
        copyButtonDescription="Copy the kubectl command"
        aria-label={`kubectl command that creates an UpgradeAssessment for ${target}`}
        maxCollapsedNumberOfRows={12}
      >
        {manifest}
      </CodeSnippet>
    </div>
  );
}
