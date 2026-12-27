// Post-build checks on dist/, run by `pnpm build`.
//
// 1. The built app makes no external requests: every url() and @import in CSS and every src/href
//    in HTML stays on the same origin (docs/specs/ui-design.md, "Identity": clusters may be air-gapped).
//    It also fits core's Content-Security-Policy (script-src 'self', font-src 'self'): no inline
//    scripts or event handlers in HTML, and no data: fonts.
// 2. IBM Plex Sans and Mono are bundled: @font-face rules exist and each points at a file in dist/.
// 3. JS mentions no known font or CDN host, and neither the dev-only /__design route nor the dev-only
//    mock API (src/mock/, `pnpm dev:mock`) nor the test fixtures are shipped.
// 4. Prints bundle sizes (raw and gzip) and fails above the bundle budget (BUDGET below).
//
// JS can still build URLs at runtime; the Playwright network check in Phase 4 covers that.
import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { gzipSync } from 'node:zlib';

const dist = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', 'dist');
if (!existsSync(dist)) {
  console.error('check-dist: dist/ not found; run vite build first');
  process.exit(1);
}

/** @param {string} dir @returns {string[]} */
function walk(dir) {
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);
    return statSync(full).isDirectory() ? walk(full) : [full];
  });
}

const files = walk(dist);
const rel = (/** @type {string} */ file) => path.relative(dist, file).split(path.sep).join('/');
/** @type {string[]} */
const failures = [];

// Scheme-qualified (http:, https:, ...) or protocol-relative (//host) URLs leave the origin.
const OFF_ORIGIN = /^(?:[a-z][a-z0-9+.-]*:)?\/\//i;

const cssFiles = files.filter((f) => f.endsWith('.css'));
const htmlFiles = files.filter((f) => f.endsWith('.html'));
const jsFiles = files.filter((f) => f.endsWith('.js'));

// 1. CSS url() and @import, HTML src and href.
for (const file of cssFiles) {
  const css = readFileSync(file, 'utf8');
  for (const [, , url] of css.matchAll(/url\(\s*(['"]?)([^'")]+)\1\s*\)/g)) {
    if (url && OFF_ORIGIN.test(url)) failures.push(`${rel(file)}: off-origin url(${url})`);
  }
  for (const [, url] of css.matchAll(/@import\s+(?:url\(\s*)?['"]?([^'");\s]+)/g)) {
    if (url && OFF_ORIGIN.test(url)) failures.push(`${rel(file)}: off-origin @import ${url}`);
  }
}
for (const file of htmlFiles) {
  const html = readFileSync(file, 'utf8');
  for (const [, url] of html.matchAll(/\b(?:src|href)\s*=\s*["']([^"']+)["']/g)) {
    if (url && OFF_ORIGIN.test(url)) failures.push(`${rel(file)}: off-origin ${url}`);
  }
  // Core's CSP has `script-src 'self'`: no inline scripts and no inline event handlers.
  for (const [tag] of html.matchAll(/<script\b[^>]*>/gi)) {
    if (!/\bsrc\s*=/.test(tag)) failures.push(`${rel(file)}: inline <script> (blocked by core's CSP script-src 'self')`);
  }
  for (const [attr] of html.matchAll(/\son[a-z]+\s*=\s*["']/gi)) {
    failures.push(`${rel(file)}: inline event handler ${attr.trim()} (blocked by core's CSP)`);
  }
}

// 2. Bundled fonts.
const css = cssFiles.map((f) => readFileSync(f, 'utf8')).join('\n');
const fontFaces = css.match(/@font-face\s*\{[^}]*\}/g) ?? [];
let fontFiles = 0;
for (const face of fontFaces) {
  for (const [, , url] of face.matchAll(/url\(\s*(['"]?)([^'")]+)\1\s*\)/g)) {
    if (!url) continue;
    if (url.startsWith('data:')) {
      failures.push(`@font-face src is a data: URL, which core's CSP (font-src 'self') blocks`);
      continue;
    }
    const target = path.join(dist, url.replace(/^\.?\//, ''));
    if (!existsSync(target)) failures.push(`@font-face src ${url} is not a file in dist/`);
    else fontFiles += 1;
  }
}
for (const family of ['IBM Plex Sans', 'IBM Plex Mono']) {
  const declared = fontFaces.some((face) => face.includes(family));
  if (!declared) failures.push(`no @font-face for ${family}: IBM Plex must be bundled`);
}

// 3. JS: font or CDN hosts, and the dev-only route.
const FORBIDDEN_IN_JS = [
  ['s81c.com', "IBM's CDN"],
  ['fonts.googleapis.com', 'Google Fonts'],
  ['fonts.gstatic.com', 'Google Fonts'],
  ['__design', 'the dev-only /__design route'],
  // The dev-only mock API (`pnpm dev:mock`, src/mock/): its sentinel, its plugin name and a
  // string only the test fixtures contain. None may be shipped.
  ['kubepulse-dev-mock-api', 'the dev-only mock API (src/mock/demoData.ts MOCK_SENTINEL)'],
  ['kubepulse-mock-api', 'the dev-only mock API plugin (scripts/mockApiPlugin.ts)'],
  ['peer-with-route-reflectors', 'the test fixtures (src/test/fixtures.ts)'],
];
for (const file of jsFiles) {
  const js = readFileSync(file, 'utf8');
  for (const [needle, what] of FORBIDDEN_IN_JS) {
    if (js.includes(needle)) failures.push(`${rel(file)}: contains "${needle}" (${what})`);
  }
}

// 4. Sizes.
/** @type {Record<string, { raw: number; gzip: number; count: number }>} */
const totals = {};
const kindOf = (/** @type {string} */ f) =>
  f.endsWith('.js') ? 'js' : f.endsWith('.css') ? 'css' : /\.(woff2?|ttf|otf)$/.test(f) ? 'fonts' : 'other';
const rows = files.map((file) => {
  const buf = readFileSync(file);
  const row = { file: rel(file), kind: kindOf(file), raw: buf.length, gzip: gzipSync(buf).length };
  const total = (totals[row.kind] ??= { raw: 0, gzip: 0, count: 0 });
  total.raw += row.raw;
  total.gzip += row.gzip;
  total.count += 1;
  return row;
});
const kb = (/** @type {number} */ n) => `${(n / 1024).toFixed(1)} KiB`;
console.log('\ncheck-dist: bundle sizes (raw / gzip)');
for (const row of rows.filter((r) => r.kind === 'js' || r.kind === 'css').sort((a, b) => b.raw - a.raw)) {
  console.log(`  ${row.file.padEnd(48)} ${kb(row.raw).padStart(11)} / ${kb(row.gzip).padStart(10)}`);
}
for (const [kind, total] of Object.entries(totals)) {
  console.log(`  total ${kind.padEnd(6)} (${String(total.count).padStart(2)} files) ${kb(total.raw).padStart(11)} / ${kb(total.gzip).padStart(10)}`);
}
console.log(`  @font-face rules: ${fontFaces.length}, bundled font files referenced: ${fontFiles}`);

// The bundle budget (docs/specs/ui-design.md, "Enforcement"), gzip, in kB of 1000 bytes. The first
// two are what the first page loads: the scripts and styles index.html names. A view's own file is
// matched by the view's name, and only checked once the view exists.
const index = readFileSync(path.join(dist, 'index.html'), 'utf8');
/** @param {RegExp} tags */
const named = (tags) => [...index.matchAll(tags)].map(([, url]) => (url ?? '').replace(/^\//, ''));
/** @type {{ what: string; files: (name: string) => boolean; limit: number }[]} */
const BUDGET = [
  {
    what: 'main script',
    files: (name) => named(/<(?:script|link rel="modulepreload")[^>]*?(?:src|href)="([^"]+\.js)"/g).includes(name),
    limit: 200,
  },
  { what: 'main CSS', files: (name) => named(/<link rel="stylesheet"[^>]*?href="([^"]+\.css)"/g).includes(name), limit: 125 },
  { what: 'map view', files: (name) => /^assets\/MapView-[\w-]+\.js$/.test(name), limit: 30 },
  { what: 'fixes views', files: (name) => /^assets\/Fix(?:es|Detail)View-[\w-]+\.js$/.test(name), limit: 25 },
];
for (const { what, files: match, limit } of BUDGET) {
  const mine = rows.filter((row) => match(row.file));
  if (mine.length === 0) {
    if (what.startsWith('main')) failures.push(`${what}: not found in index.html, so its size was not checked`);
    continue;
  }
  const size = mine.reduce((sum, row) => sum + row.gzip, 0) / 1000;
  console.log(`  budget ${what.padEnd(12)} ${size.toFixed(1)} of ${limit} kB gzip`);
  if (size > limit) failures.push(`${what}: ${size.toFixed(1)} kB gzip, over the limit of ${limit} kB`);
}

if (failures.length > 0) {
  console.error(`\ncheck-dist: ${failures.length} problem(s):`);
  for (const failure of failures) console.error(`  - ${failure}`);
  process.exit(1);
}
console.log(
  'check-dist: OK (no off-origin URLs in CSS or HTML; no inline scripts or data: fonts for the CSP; Plex bundled; no /__design, mock API or test fixtures in JS)',
);
