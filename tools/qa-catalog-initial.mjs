// Exercise the production renderer with isolated local data, without starting the service.
import { expect } from '@playwright/test';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';
import { quietElectron } from './quiet-electron.mjs';

const root = process.cwd();
const out = path.resolve(process.env.HG_QA_OUT || '_work/catalog-initial');
const renderer = path.resolve(process.env.HG_QA_INDEX_PATH || 'dist/index.html');
const main = path.join(out, 'main.cjs'), preload = path.join(out, 'preload.cjs');
await mkdir(out, { recursive: true });

function bridge() {
  const { contextBridge, ipcRenderer } = require('electron');
  const off = () => () => {};
  contextBridge.exposeInMainWorld('hongguo', {
    request: route => ipcRenderer.invoke('fixture:request', route),
    getSettings: async () => ({ theme: 'dark', quality: 'auto', rate: 1, autoplay: false, volume: 0 }),
    getLibrary: async () => ({ history: [], historyTotal: 0, favorites: [] }),
    onLibrary: off, onSettings: off, onSession: off, onUpdate: off, setOnline: async () => {},
  });
}

function fixture({ profile, preload, renderer }) {
  const { app, BrowserWindow, ipcMain, session } = require('electron');
  app.setPath('userData', profile);
  app.commandLine.appendSwitch('disable-background-networking');
  const audit = globalThis.audit = { requests: [], blocked: 0, unexpected: 0, released: false };
  const sample = n => ({ id: String(91000000 + n), title: `样片 ${n}`, totalEpisodes: 3, cover: '', intro: '', actors: [], tags: [] });
  const result = (...numbers) => ({ items: numbers.map(sample), hasMore: false, cursor: '' });
  ipcMain.handle('fixture:request', async (_event, route) => {
    const { pathname, searchParams } = new URL(route, 'https://fixture.invalid');
    if (pathname === '/account/session') return { loggedIn: false, uid: '' };
    if (pathname === '/catalog/home' || pathname === '/catalog/rank') return result(1, 2, 3);
    if (pathname === '/catalog/search/suggestions') return { items: [] };
    if (pathname === '/catalog/search') {
      const q = searchParams.get('q'), cursor = searchParams.get('cursor'), refresh = searchParams.has('refresh');
      audit.requests.push({ q, cursor, refresh });
      const n = audit.requests.filter(r => r.q === q).length;
      if (q === '首屏重复') {
        if (cursor === 'after-three' && !audit.released) {
          return await new Promise(resolve => {
            audit.releaseContinuation = () => { audit.released = true; resolve(result(1, 3, 3)); };
          });
        }
        if (cursor === 'after-three') return result(1, 3, 3);
        return { items: [sample(2), sample(1), { ...sample(2), title: '不应显示' }], hasMore: true, cursor: 'after-three' };
      }
      if (q === '其他关键词') return result(4);
      if (q === '刷新为空' || q === '暂时警告') {
        if (n === 1) return result(5, 6);
        if (refresh) return q === '刷新为空' ? result() : { ...result(), warning: '暂时没有完整数据' };
        throw new Error('模拟离线');
      }
    }
    audit.unexpected++;
    throw new Error('Unexpected local request');
  });
  app.whenReady().then(() => {
    session.defaultSession.webRequest.onBeforeRequest({ urls: ['http://*/*', 'https://*/*', 'ws://*/*', 'wss://*/*'] }, (_details, done) => {
      audit.blocked++;
      done({ cancel: true });
    });
    const win = new BrowserWindow({ width: 1280, height: 850, show: false, webPreferences: {
      preload, sandbox: true, contextIsolation: true, nodeIntegration: false, backgroundThrottling: false, offscreen: true,
    } });
    win.webContents.setAudioMuted(true);
    win.loadFile(renderer);
  });
  app.on('window-all-closed', () => app.quit());
}

const config = { renderer, preload, profile: path.join(out, 'profile') };
await writeFile(preload, `(${bridge.toString()})();`);
await writeFile(main, `(${fixture.toString()})(${JSON.stringify(config)});`);
const env = { ...process.env, TEMP: out, TMP: out, TMPDIR: out };
for (const name of Object.keys(env)) if (name.toUpperCase() === 'ELECTRON_RUN_AS_NODE') delete env[name];
const checks = [];
let instance, errors = 0;
function check(name, ok, detail) {
  checks.push({ name, ok, detail });
  console.log(JSON.stringify(checks.at(-1)));
  if (!ok) process.exitCode = 1;
}
try {
  instance = await quietElectron.launch({ args: [main], cwd: root, env, timeout: 30000 });
  const page = await instance.firstWindow();
  page.on('pageerror', () => errors++);
  await expect(page.locator('.discovery-hero')).toBeVisible();
  const search = page.getByLabel('搜索剧名、演员或关键词');
  const full = page.locator('.catalog-search');
  const titles = () => full.locator('.series-title').allTextContents();
  const submit = async q => {
    await search.fill(q);
    await search.press('Enter');
    await expect(full.locator('h1')).toContainText(q);
  };
  const snapshot = name => page.screenshot({ path: path.join(out, name + '.png') });
  for (const q of ['刷新为空', '暂时警告']) {
    await submit(q);
    await expect(full.locator('.series-title')).toHaveText(['样片 5', '样片 6']);
    await full.locator('.refresh-button').click();
    const empty = q === '刷新为空';
    await expect(full).toContainText(empty ? '没有找到相关作品' : '暂时没有完整数据');
    const refreshed = await titles();
    check(q + ' / 刷新时只清理已确认的空结果', refreshed.join() === (empty ? '' : '样片 5,样片 6'), refreshed);
    await submit('其他关键词');
    await expect(full.locator('.series-title')).toHaveText(['样片 4']);
    await submit(q);
    await expect(full).toContainText('模拟离线');
    const restored = await titles();
    check(q + ' / 切回时请求失败只恢复有效片单', restored.join() === (empty ? '' : '样片 5,样片 6'), restored);
    await snapshot(empty ? 'empty-revisit' : 'warning-revisit');
  }
  await submit('首屏重复');
  const manualMore = full.getByRole('button', { name: '加载更多故事' });
  await expect(manualMore).toHaveCount(0);
  await expect.poll(() => instance.evaluate(() => !!globalThis.audit.releaseContinuation)).toBe(true);
  const first = await titles();
  check('首屏保留先出现的记录和顺序', first.join() === '样片 2,样片 1', first);
  check('短页自动续页且不显示加载更多按钮', await full.locator('.load-more.loading[data-auto-load]').count() === 1
    && await manualMore.count() === 0, await instance.evaluate(() => globalThis.audit.requests));
  await snapshot('initial');
  await instance.evaluate(() => globalThis.audit.releaseContinuation());
  await expect(full.locator('.load-more')).toHaveCount(0);
  await expect(full).toContainText('样片 3');
  const merged = await titles();
  check('自动续页使用原游标且不重复显示', merged.join() === '样片 2,样片 1,样片 3' &&
    await instance.evaluate(() => globalThis.audit.requests.at(-1).cursor === 'after-three'), merged);
} finally {
  const audit = instance ? await instance.evaluate(() => globalThis.audit).catch(() => null) : null;
  if (instance) await instance.close().catch(() => {});
  check('无渲染异常、意外调用或外部请求', errors === 0 && audit?.blocked === 0 && audit.unexpected === 0);
  await writeFile(path.join(out, 'result.json'), JSON.stringify({ checks, errors, audit }, null, 2));
}
