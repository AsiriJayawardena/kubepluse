/** Id of a job's card, so a refusal or the timeline can link to it. */
export function suggestionAnchor(id: string): string {
  return `suggestion-${id}`;
}

/** Id of one evidence-pack item of a job (a suggestion or an incident analysis), for citation chips. */
export function packAnchor(jobId: string, itemId: string): string {
  return `pack-${jobId}-${itemId}`;
}
