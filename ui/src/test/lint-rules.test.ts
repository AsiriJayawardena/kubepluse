// @vitest-environment node
//
// Runs the project's real eslint.config.js on small fixtures to prove that Carbon notification
// components can only be imported inside src/components/feedback/ (docs/specs/ui-design.md,
// "Enforcement").
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { ESLint } from 'eslint';
import { describe, expect, it } from 'vitest';

const uiRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const eslint = new ESLint({ cwd: uiRoot });

const VIEW = 'src/views/overview/LintFixture.tsx';
const FEEDBACK = 'src/components/feedback/LintFixture.tsx';

async function restrictedImports(code: string, file: string) {
  const [result] = await eslint.lintText(code, { filePath: path.join(uiRoot, file) });
  if (!result) throw new Error('ESLint returned no result');
  return result.messages.filter((message) => message.ruleId === 'no-restricted-imports');
}

describe('no-restricted-imports: Carbon notifications', { timeout: 60_000 }, () => {
  it.each([
    'InlineNotification',
    'ToastNotification',
    'ActionableNotification',
    'Callout',
    'StaticNotification',
    'NotificationActionButton',
    'NotificationButton',
  ])('blocks %s outside src/components/feedback/', async (name) => {
    const messages = await restrictedImports(`import { ${name} } from '@carbon/react';\nexport const used = ${name};\n`, VIEW);

    expect(messages).toHaveLength(1);
    expect(messages[0]?.message).toContain('src/components/feedback/');
  });

  it('blocks aliased imports, namespace imports and re-exports', async () => {
    const aliased = await restrictedImports(
      `import { InlineNotification as Note } from '@carbon/react';\nexport const used = Note;\n`,
      VIEW,
    );
    const namespace = await restrictedImports(`import * as Carbon from '@carbon/react';\nexport const used = Carbon;\n`, VIEW);
    const reexport = await restrictedImports(`export { ToastNotification } from '@carbon/react';\n`, VIEW);

    expect(aliased).toHaveLength(1);
    expect(namespace).toHaveLength(1);
    expect(reexport).toHaveLength(1);
  });

  it('blocks deep imports of Carbon internals, wrappers included', async () => {
    const code = `import { InlineNotification } from '@carbon/react/es/components/Notification';\nexport const used = InlineNotification;\n`;

    expect(await restrictedImports(code, VIEW)).toHaveLength(1);
    expect(await restrictedImports(code, FEEDBACK)).toHaveLength(1);
  });

  it('allows Carbon notifications inside src/components/feedback/', async () => {
    const code = `import { InlineNotification, ToastNotification, ActionableNotification, Callout } from '@carbon/react';\nexport const used = [InlineNotification, ToastNotification, ActionableNotification, Callout];\n`;

    expect(await restrictedImports(code, FEEDBACK)).toHaveLength(0);
  });

  it('allows other Carbon components in views', async () => {
    const code = `import { Button, DataTable } from '@carbon/react';\nexport const used = [Button, DataTable];\n`;

    expect(await restrictedImports(code, VIEW)).toHaveLength(0);
  });
});
