/** Id of a job's card, so a refusal or the timeline can link to it. */
export function suggestionAnchor(id: string): string {
  return `suggestion-${id}`;
}
