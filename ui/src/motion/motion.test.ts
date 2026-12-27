// @vitest-environment node
//
// Two rules of docs/specs/ui-design.md ("Motion", "Enforcement"): motion lives in one place, and the
// times and curves used from script are Carbon's.
import { readdirSync, readFileSync, realpathSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { compileString } from 'sass';
import { describe, expect, it } from 'vitest';

import { CURVE, DURATION } from './play';

const src = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');

/** App sources: no tests, no demo data, no generated types. */
function sources(folder: string): string[] {
  return readdirSync(folder, { withFileTypes: true }).flatMap((entry) => {
    const file = path.join(folder, entry.name);
    if (entry.isDirectory()) return ['test', 'mock'].includes(entry.name) ? [] : sources(file);
    return /\.(scss|ts|tsx)$/.test(entry.name) && !/\.test\.|schema\.d\.ts$/.test(entry.name) ? [file] : [];
  });
}

const MOVES = {
  '.scss': /@keyframes|(^|[\s;{])(transition|animation)(-[a-z-]+)?\s*:|scroll-behavior/m,
  '.ts': /\.animate\(|startViewTransition|\b(transition|animation)\s*:|['"`]smooth['"`]/,
};

function movesByItself(file: string): boolean {
  const code = readFileSync(file, 'utf-8').replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, '');
  return (file.endsWith('.scss') ? MOVES['.scss'] : MOVES['.ts']).test(code);
}

describe('motion lives in one place', () => {
  it('is written only in motion/ and theme/', () => {
    const files = sources(src).filter(movesByItself).map((file) => path.relative(src, file).replaceAll('\\', '/'));
    expect(files.filter((file) => !/^(motion|theme)\//.test(file))).toEqual([]);
    // The check itself works: it finds the places that may.
    expect(files).toEqual(expect.arrayContaining(['motion/_motion.scss', 'motion/play.ts', 'theme/reduced-motion.scss']));
  });

  it('with less motion, gives no transition to a part that has none of its own', () => {
    // Without it, what script moves shows at its old place for one frame: `transition-property` is `all` by default.
    const rule = readFileSync(path.join(src, 'theme/reduced-motion.scss'), 'utf-8');
    expect(rule).toMatch(/transition-property: none;/);
  });
});

describe('times and curves', () => {
  it("are Carbon's motion tokens", () => {
    const modules = path.resolve(src, '../node_modules');
    // Where @carbon/styles finds its own dependencies (pnpm keeps them beside it).
    const besideStyles = path.resolve(realpathSync(path.join(modules, '@carbon/styles')), '../..');
    const { css } = compileString(
      `@use '@carbon/styles/scss/motion' as *;
      a {
        --row: #{$duration-fast-02}; --page: #{$duration-moderate-01}; --panel: #{$duration-moderate-02};
        --view: #{$duration-slow-01}; --tint: #{$duration-slow-02};
        --standard: #{motion(standard, productive)}; --entrance: #{motion(entrance, productive)}; --exit: #{motion(exit, productive)};
      }`,
      { loadPaths: [modules, besideStyles], quietDeps: true },
    );
    const token = (name: string) => new RegExp(`--${name}: ([^;]+);`).exec(css)?.[1]?.trim();

    for (const [name, ms] of Object.entries(DURATION)) expect(token(name), name).toBe(`${ms}ms`);
    for (const [name, curve] of Object.entries(CURVE)) expect(token(name), name).toBe(curve);
  });
});
