import { Column, Grid } from '@carbon/react';
import { Navigate, useParams } from 'react-router';

import { describeError } from '../../api/client';
import { useRemediation } from '../../api/hooks/remediations';
import { Loading } from '../../components/data/states';
import { Notice } from '../../components/feedback';
import { PageHeader } from '../../components/shell/PageHeader';
import { findingHref } from '../../lib/links';
import { suggestionAnchor } from './SuggestionCard';

/** Route `/remediations/:id`: the timeline links here; it opens the suggestion on its finding. */
export function RemediationRedirect() {
  const { id = '' } = useParams();
  const query = useRemediation(id);
  if (query.data) {
    return <Navigate replace to={`${findingHref(query.data.finding_id)}#${suggestionAnchor(query.data.id)}`} />;
  }
  return (
    <Grid>
      <Column sm={4} md={8} lg={16}>
        <PageHeader title="Suggestion" />
        {query.isError ? (
          <Notice kind="error" title="Could not open the suggestion" body={describeError(query.error)} />
        ) : (
          <Loading what="the suggestion" />
        )}
      </Column>
    </Grid>
  );
}
