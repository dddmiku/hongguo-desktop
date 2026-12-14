// Live public-catalog check on the production Electron app and local service.
// Reuses only the owned anonymous QA profile; never opens a user's profile.
import { quietElectron as electron } from './quiet-electron.mjs';
import { expect } from '@playwright/test';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';

const root = process.cwd();
const out = path.resolve(process.env.HG_AUTOLOAD_LIVE_OUT || '_work/catalog-autoload-live');
const profile = path.resolve(process.env.HG_AUTOLOAD_LIVE_PROFILE || '_work/live-pc/data');
const ownerFile = path.resolve(process.env.HG_AUTOLOAD_LIVE_OWNER || '_work/live-pc/owner.json');
const executable = process.env.HG_AUTOLOAD_LIVE_EXECUTABLE;
await mkdir(out, { recursive: true });
if (JSON.parse(await readFile(ownerFile, 'utf8')).kind !== 'hongguo-pc-live-readonly-v1') {
  throw new Error('需要已登记的自有匿名 QA 档案与 owner 标记');
}
const env = { ...process.env, HG_TEST_DATA_DIR: profile, HG_TEST_BACKGROUND: '1', TEMP: out, TMP: out };
for (const key of Object.keys(env)) if (key.toUpperCase() === 'ELECTRON_RUN_AS_NODE') delete env[key];

const checks = [], errors = [];
let instance, page;
const check = (name, ok, detail) => {
  const row = { name, ok, ...(detail === undefined ? {} : { detail }) };
  checks.push(row); console.log(JSON.stringify(row));
  if (!ok) process.exitCode = 1;
};
const audit = () => instance.evaluate(() => globalThis.__liveAutoload.catalog);
const scrollBottom = () => page.locator('.content-scroll:not([hidden])').evaluate(async node => {
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  node.scrollTop = node.scrollHeight;
  node.dispatchEvent(new Event('scroll', { bubbles: true }));
});
const waitSettled = async (timeout = 45000) => {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const pending = await instance.evaluate(() => globalThis.__liveAutoload.catalog.filter(row => !row.done).length);
    if (!pending) return true;
    await page.waitForTimeout(120);
  }
  return false;
};

try {
  instance = executable
    ? await electron.launch({ executablePath: path.resolve(executable), args: [], env, timeout: 60000 })
    : await electron.launch({ args: ['.'], cwd: root, env, timeout: 60000 });
  page = await instance.firstWindow();
  page.on('pageerror', error => errors.push(error.name));
  await instance.evaluate(() => {
    globalThis.__liveAutoload = { catalog: [] };
    const original = globalThis.fetch;
    globalThis.fetch = async (...args) => {
      const url = new URL(String(args[0]));
      if (!url.pathname.startsWith('/catalog/')) return original(...args);
      const row = { path: url.pathname, cursor: url.searchParams.get('cursor') || '',
        query: url.searchParams.get('q') || '', started: Date.now(), done: false };
      globalThis.__liveAutoload.catalog.push(row);
      try {
        const response = await original(...args);
        row.status = response.status; row.ms = Date.now() - row.started; row.done = true;
        return response;
      } catch {
        row.error = true; row.ms = Date.now() - row.started; row.done = true;
        throw new Error('catalog request failed');
      }
    };
  });
  await page.waitForSelector('.app-shell', { timeout: 60000 });
  await instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1000, 640));
  await page.waitForTimeout(150);
  const search = page.getByLabel('搜索剧名、演员或关键词');
  await search.fill('总裁');
  await search.press('Enter');
  await page.waitForSelector('.catalog-search', { timeout: 15000 });
  await expect(page.locator('.catalog-search .series-card').first()).toBeVisible({ timeout: 90000 });
  await expect(page.locator('.catalog-search .refresh-button')).toBeEnabled({ timeout: 90000 });
  await page.waitForTimeout(200);

  const initialCount = await page.locator('.catalog-search .series-card').count();
  const initial = (await audit()).filter(row => row.path === '/catalog/search' && row.query === '总裁');
  const initialFirstPage = initial.filter(row => !row.cursor);
  const geometry = await page.evaluate(() => {
    const node = document.querySelector('.content-scroll:not([hidden])');
    return { scrollTop: node.scrollTop, clientHeight: node.clientHeight, scrollHeight: node.scrollHeight,
      distance: node.scrollHeight - node.clientHeight - node.scrollTop };
  });
  check('真实搜索首屏成功且不显示手动加载更多按钮',
    initialCount > 0 && initialFirstPage.length === 1 && initialFirstPage[0].status === 200
      && initial.every(row => !row.cursor) && geometry.distance > 120
      && await page.getByRole('button', { name: '加载更多故事', exact: true }).count() === 0
      && await page.locator('.catalog-search .load-more[data-auto-load]').count() === 1,
    { initialCount, geometry, requests: initial.map(row => ({ status: row.status, ms: row.ms, cursor: row.cursor })) });

  await scrollBottom();
  await expect.poll(async () => {
    const count = await page.locator('.catalog-search .series-card').count();
    const warning = await page.locator('.catalog-search .catalog-warning').count();
    const sentinel = await page.locator('.catalog-search .load-more[data-auto-load]').count();
    return count > initialCount || warning > 0 || sentinel === 0;
  }, { timeout: 60000 }).toBe(true);
  await waitSettled();
  const afterCount = await page.locator('.catalog-search .series-card').count();
  const requests = (await audit()).filter(row => row.path === '/catalog/search' && row.query === '总裁');
  const continuation = requests.find(row => row.cursor);
  const warning = await page.locator('.catalog-search .catalog-warning').count();
  check('真实搜索滚动到底部自动发出游标请求并追加后续作品',
    !!continuation && continuation.status === 200 && continuation.ms >= 0 && afterCount > initialCount && warning === 0,
    { initialCount, afterCount, continuation: continuation ? { status: continuation.status, ms: continuation.ms } : null, warning });
  await page.locator('.catalog-search').screenshot({ path: path.join(out, 'search-after-auto-load.png') });
  check('真实目录自动续页无渲染异常', errors.length === 0, { errors });
} catch (error) {
  check('执行真实目录自动续页验收', false, { errorType: error.name, message: String(error.message).slice(0, 400) });
} finally {
  if (instance) {
    await instance.evaluate(({ app }) => app.quit()).catch(() => {});
    await instance.close().catch(() => {});
  }
  await writeFile(path.join(out, 'result.json'), JSON.stringify({
    scope: 'production Electron main/renderer and local service; owned anonymous QA profile; live public search',
    userProfileUsed: false, checks, errors,
  }, null, 2));
}
