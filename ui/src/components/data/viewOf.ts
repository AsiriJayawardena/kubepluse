/** The `view` of a live list (LiveList.tsx): its filters and how many pages of it are loaded. */
export function viewOf(query: { data?: object; isPlaceholderData: boolean }, filters: unknown = null): string {
  const pages = query.data && 'pages' in query.data && Array.isArray(query.data.pages) ? query.data.pages.length : 1;
  // While the rows of the last filter still stand there, the view is not yet that of the new one.
  return JSON.stringify([filters, pages, query.isPlaceholderData]);
}
