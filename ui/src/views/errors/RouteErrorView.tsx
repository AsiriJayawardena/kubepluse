import { Column, Grid, Link } from '@carbon/react';
import { useEffect, useState } from 'react';
import { isRouteErrorResponse, Link as RouterLink, useRouteError } from 'react-router';

import { Notice } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';
import { reloadPage } from '../../lib/reload';

function describe(error: unknown): string {
  if (isRouteErrorResponse(error)) return `${error.status} ${error.statusText}`;
  if (error instanceof Error) return error.message;
  return 'Unknown error';
}

/** What Chrome, Firefox, Safari and Vite's preload helper say when a lazy file does not load. */
const MISSING_FILE =
  /dynamically imported module|importing a module script failed|unable to preload css/i;

function isMissingFile(error: unknown): boolean {
  return error instanceof Error && MISSING_FILE.test(error.message);
}

/**
 * A page's own file did not load. Either core was updated and the older file is gone, or nothing
 * answers at all (a port-forward that ended). Asks for the app's first page to tell the two apart,
 * so "updated" is only said when core answers.
 */
function MissingFile() {
  const [answers, setAnswers] = useState<boolean | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    fetch('/', { cache: 'no-store', signal: abort.signal }).then(
      (response) => setAnswers(response.ok),
      () => {
        if (!abort.signal.aborted) setAnswers(false);
      },
    );
    return () => abort.abort();
  }, []);

  if (answers === null) return <PageHeader title="This page did not load" />;
  return answers ? (
    <>
      <PageHeader title="KubePulse was updated" />
      <Notice
        kind="info"
        title="This tab still runs the version from before the update"
        body="The part of the dashboard you asked for is no longer on the server. Reload to get the new version."
        action={{ label: 'Reload', onClick: reloadPage }}
      />
    </>
  ) : (
    <>
      <PageHeader title="This page did not load" />
      <Notice
        kind="error"
        title="KubePulse does not answer"
        body="The page's files could not be fetched. Check the connection to core, such as a port-forward that ended, then try again."
        action={{ label: 'Try again', onClick: reloadPage }}
      />
    </>
  );
}

/**
 * Route error boundary: an unexpected error while rendering or loading a route. Rendered in the
 * shell's outlet, so the header and side nav stay usable.
 */
export function RouteErrorView() {
  const error = useRouteError();
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        {isMissingFile(error) ? (
          <MissingFile />
        ) : (
          <>
            <PageHeader title="Something went wrong" />
            <Notice
              kind="error"
              title="This page failed to load."
              body={describe(error)}
              action={{ label: 'Try again', onClick: reloadPage }}
            />
          </>
        )}
        <p className="kp-route-error__home">
          <Link as={RouterLink} to="/" reloadDocument>
            Go to the cluster overview
          </Link>
        </p>
      </Column>
    </Grid>
  );
}
