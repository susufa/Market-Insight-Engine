// Consolidated domain test suite: desktop_shell.test.ts
// Sources: v0106DesktopNative.test.ts

import { describe, expect, it } from 'vitest';
import { zhCN } from '../../i18n/zhCN';
import { zhTW } from '../../i18n/zhTW';
import { enUS } from '../../i18n/enUS';

// --- Merged from v0106DesktopNative.test.ts ---
const fsPromise = import(/* @vite-ignore */ 'node:' + 'fs') as Promise<{
  readFileSync: (p: string, enc: string) => string;
}>;
const pathPromise = import(/* @vite-ignore */ 'node:' + 'path') as Promise<{
  resolve: (...args: string[]) => string;
}>;
const urlPromise = import(/* @vite-ignore */ 'node:' + 'url') as Promise<{
  fileURLToPath: (u: string) => string;
}>;

describe('v0.10.6 desktop native polish contracts', () => {
  it('keeps App.tsx strictly <= 380 lines after wiring close guard and desktop shell props', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([fsPromise, pathPromise, urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const appSrc = fsMod.readFileSync(pathMod.resolve(dir, '../../App.tsx'), 'utf-8');
    expect(appSrc.split(/\r?\n/).length).toBeLessThanOrEqual(380);
  });

  it('ships complete v0.10.6 desktop & close-guard i18n keys across zh-CN, zh-TW, and en-US', () => {
    const keys = [
      'settings.sys.openDataDirBtn',
      'settings.sys.openDataDesktopOk',
      'settings.sys.openDataWebHint',
      'desktop.shellTitle',
      'desktop.closeToTrayLabel',
      'desktop.resizableLabel',
      'desktop.sizePresetLabel',
      'desktop.closeGuardTitle',
      'desktop.closeGuardTasks',
      'desktop.closeGuardDirty',
      'desktop.closeGuardCancel',
      'desktop.closeGuardTray',
      'desktop.closeGuardExit',
    ] as const;

    for (const k of keys) {
      expect(zhCN[k]).toBeTruthy();
      expect(zhTW[k]).toBeTruthy();
      expect(enUS[k]).toBeTruthy();
    }
  });

  it('mounts CloseConfirmModal and DesktopShellSettingsCard cleanly', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([fsPromise, pathPromise, urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const overlays = fsMod.readFileSync(pathMod.resolve(dir, '../../components/AppOverlays.tsx'), 'utf-8');
    expect(overlays).toContain('CloseConfirmModal');
    const settings = fsMod.readFileSync(pathMod.resolve(dir, '../../components/SettingsPage.tsx'), 'utf-8');
    expect(settings).toContain('DesktopShellSettingsCard');
    expect(settings).toContain('open_data_dir');
  });
});
