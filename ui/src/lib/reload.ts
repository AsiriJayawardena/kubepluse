/** Loads the page again, for the error pages. Its own module so tests can replace it (jsdom has no navigation). */
export function reloadPage(): void {
  window.location.reload();
}
