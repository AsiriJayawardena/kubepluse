// @vitest-environment node
//
// theme/carbon.scss loads the styles of the Carbon components we use instead of all of Carbon's. A style that
// is missing there breaks a part of a page without any error, so this test follows the imports inside Carbon,
// from every component the dashboard imports, and asks for the styles of all that it reaches.
import { existsSync, readdirSync, readFileSync, realpathSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const modules = path.resolve(src, '../node_modules/@carbon');
const react = realpathSync(path.join(modules, 'react/es'));
const styles = realpathSync(path.join(modules, 'styles'));

/** Parts of Carbon that a component we use can show, and that ours never show. Style folder: why. */
const NEVER_SHOWN: Readonly<Record<string, string>> = {
  'ai-label': 'no component gets an AI label (`aiLabel`, `decorator`)',
  'badge-indicator': 'no icon button gets a `badgeCount`',
  dialog: "Modal uses it only with Carbon's flag `enable-dialog-element`",
  toggletip: 'opens from an AI label only',
};

/** Component folders whose styles have another name than the folder. */
const STYLES_OF: Readonly<Record<string, string>> = {
  AILabel: 'ai-label',
  SkeletonPlaceholder: 'skeleton-styles',
  SkeletonText: 'skeleton-styles',
  UIShell: 'ui-shell',
};

/** App sources: no tests, no demo data, no generated types. */
function sources(folder: string): string[] {
  return readdirSync(folder, { withFileTypes: true }).flatMap((entry) => {
    const file = path.join(folder, entry.name);
    if (entry.isDirectory()) return ['test', 'mock'].includes(entry.name) ? [] : sources(file);
    return /\.tsx?$/.test(entry.name) && !/\.test\.|schema\.d\.ts$/.test(entry.name) ? [file] : [];
  });
}

const names = (list: string): string[] =>
  list
    .split(',')
    .map((name) => name.trim())
    .filter((name) => name !== '' && !name.startsWith('type '));

/** The components of `@carbon/react` that the dashboard imports. */
function imported(): string[] {
  const found = new Set<string>();
  for (const file of sources(src)) {
    for (const match of readFileSync(file, 'utf-8').matchAll(/import\s+\{([^}]*)\}\s+from\s+'@carbon\/react'/g)) {
      for (const name of names(match[1] ?? '')) found.add((name.split(' as ')[0] ?? name).trim());
    }
  }
  return [...found].sort();
}

/** Component name → the file in Carbon that holds it, read from Carbon's index. */
function homes(): Map<string, string> {
  const found = new Map<string, string>();
  const index = readFileSync(path.join(react, 'index.js'), 'utf-8');
  for (const match of index.matchAll(/import\s+(?:(\w+)\s*,?\s*)?(?:\{([^}]*)\})?\s*from\s*"([^"]+)"/g)) {
    const file = path.resolve(react, match[3] ?? '');
    if (match[1]) found.set(match[1], file);
    for (const name of names(match[2] ?? '')) found.set((name.split(' as ').at(-1) ?? name).trim(), file);
  }
  // Some leave under another name: `GridAsGridComponent as Grid`.
  for (const name of names(/^export \{([^}]*)\};/m.exec(index)?.[1] ?? '')) {
    const [inside = '', outside = inside] = name.split(' as ').map((part) => part.trim());
    const file = found.get(inside);
    if (file !== undefined) found.set(outside, file);
  }
  return found;
}

/** Every component folder that is loaded with these files, directly or through another component. */
function reached(from: readonly string[]): string[] {
  const files = new Set<string>();
  const next = [...from];
  for (let file = next.pop(); file !== undefined; file = next.pop()) {
    if (files.has(file) || !existsSync(file)) continue;
    files.add(file);
    for (const match of readFileSync(file, 'utf-8').matchAll(/(?:from|import)\s*"(\.[^"]+)"/g)) {
      next.push(path.resolve(path.dirname(file), match[1] ?? ''));
    }
  }
  const folders = [...files].map((file) => /^components\/([^/]+)\//.exec(path.relative(react, file).replaceAll('\\', '/'))?.[1]);
  return [...new Set(folders.filter((folder) => folder !== undefined))].sort();
}

const styleOf = (folder: string): string =>
  STYLES_OF[folder] ?? folder.replace(/([a-z0-9])([A-Z])/g, '$1-$2').toLowerCase();

const used = (file: string): string[] =>
  [...readFileSync(file, 'utf-8').matchAll(/^@(?:use|forward) '([^']+)'/gm)].map((match) => match[1] ?? '');

/** The style files in the order in which Sass writes them out: what a file loads comes before the file itself. */
function loaded(entry: string, seen = new Set<string>()): string[] {
  if (seen.has(entry)) return [];
  seen.add(entry);
  return [
    ...used(entry).flatMap((name) => {
      // Carbon's other packages hold functions and mixins only; they write nothing by themselves.
      const place = name.startsWith('@carbon/styles/')
        ? path.join(styles, name.slice('@carbon/styles/'.length))
        : path.resolve(path.dirname(entry), name);
      const file = [`${place}.scss`, path.join(path.dirname(place), `_${path.basename(place)}.scss`), path.join(place, '_index.scss')].find(existsSync);
      return file === undefined ? [] : loaded(file, seen);
    }),
    entry,
  ];
}

const named = (file: string): string => path.relative(styles, file).replaceAll('\\', '/');

const ours = used(path.join(src, 'theme/carbon.scss')).map((name) => name.replace('@carbon/styles/scss/', ''));
const components = new Set(ours.map((name) => /^components\/([\w-]+)/.exec(name)?.[1]).filter((name) => name !== undefined));

describe("Carbon's styles", () => {
  const carbon = homes();
  const needed = reached(imported().map((name) => carbon.get(name) ?? ''))
    .map(styleOf)
    .filter((name) => existsSync(path.join(styles, 'scss/components', name)));

  it('are found for every component we import', () => {
    expect(imported().length).toBeGreaterThan(40);
    expect(imported().filter((name) => !carbon.has(name))).toEqual([]);
  });

  it('are all loaded, also for the components that Carbon uses inside another', () => {
    // A name here needs its line in theme/carbon.scss, at the place that the next test but one asks for.
    expect([...new Set(needed)].filter((name) => !components.has(name) && !(name in NEVER_SHOWN))).toEqual([]);
  });

  it('are loaded for nothing else', () => {
    expect([...components].filter((name) => !needed.includes(name))).toEqual([]);
    expect(Object.keys(NEVER_SHOWN).filter((name) => components.has(name) || !needed.includes(name))).toEqual([]);
  });

  it("keep the order in which Carbon loads them, on which its own overrides depend", () => {
    // The files that write styles; the others hold functions and mixins, and their place changes nothing.
    const writers = (entry: string): string[] =>
      loaded(entry).map(named).filter((file) => /^scss\/(components\/.*\/_index|grid\/_index|_reset|_layer|_layout)\.scss$/.test(file));
    const carbonsOwn = writers(path.join(styles, 'index.scss'));
    const own = writers(path.join(src, 'theme/carbon.scss'));
    expect(own.length).toBeGreaterThan(35);
    expect(own).toEqual(carbonsOwn.filter((file) => own.includes(file)));
  });

  it('are not loaded as a whole anywhere', () => {
    expect(readFileSync(path.join(src, 'main.scss'), 'utf-8')).not.toMatch(/@use '@carbon\/styles';/);
  });
});
