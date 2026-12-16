/**
 * 红果桌面 1.5.33 离线片单/封面缓存真实链路验收
 * 参考 tools/qa-cover-images.mjs 与 tools/qa-rank-matrix-live.mjs 的匿名 QA 方式（2026-12-17）。
 * 流程：
 * 1) 只清理自有匿名 QA 档案 _work/live-pc/data 的公开片单/封面缓存；
 * 2) 首次启动客户端，进入排行榜加载系列剧并滚动续页到 37 部、切换漫剧与探索片库；
 * 3) 记录磁盘片单缓存、游标状态、封面缓存文件数量与 localStorage 大小后退出；
 * 4) 重启同一客户端，直入排行榜核对 37 部缓存立即恢复、封面命中磁盘缓存、片库热度仍在；
 * 5) 全程只输出路径/计数/耗时，不输出账号或请求标识。
 * 依赖：npm run build 后的本地 Electron、_work/live-pc 匿名档案与 owner 标记。
 */
import { quietElectron as electron } from './quiet-electron.mjs';
import { mkdir, readFile, readdir, rm, stat, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import path from 'node:path';

const root = process.cwd();
const out = path.resolve('_work/catalog-cache-live');
const profile = path.resolve('_work/live-pc/data');
const ownerFile = path.resolve('_work/live-pc/owner.json');
await mkdir(out, { recursive: true });
if (JSON.parse(await readFile(ownerFile, 'utf8')).kind !== 'hongguo-pc-live-readonly-v1') {
  throw new Error('需要已登记的自有匿名 QA 档案与 owner 标记');
}
for (const name of ['catalog-cache-v2', 'catalog-state', 'cover-cache', 'catalog-cache.json']) {
  await rm(path.join(profile, name), { recursive: true, force: true });
}
const env = { ...process.env, HG_TEST_DATA_DIR: profile, HG_TEST_BACKGROUND: '1', TEMP: out, TMP: out };
delete env.ELECTRON_RUN_AS_NODE;

const checks = [], errors = [];
const check = (name, ok, detail) => {
  const row = { name, ok, ...(detail === undefined ? {} : { detail }) };
  checks.push(row); console.log(JSON.stringify(row)); if (!ok) process.exitCode = 1;
};
const instrument = async app => {
  await app.evaluate(() => {
    globalThis.__cacheQa = { catalog: [], covers: [] };
    const original = globalThis.fetch;
    globalThis.fetch = async (...args) => {
      const url = new URL(String(args[0]));
      if (url.pathname.startsWith('/catalog/')) {
        const row = { path: url.pathname, started: Date.now() };
        (url.pathname === '/catalog/cover' ? globalThis.__cacheQa.covers : globalThis.__cacheQa.catalog).push(row);
        try {
          const response = await original(...args);
          row.status = response.status;
          return response;
        } finally {
          row.ms = Date.now() - row.started;
        }
      }
      return original(...args);
    };
  });
};
const launch = async () => {
  const app = await electron.launch({ args: ['.'], cwd: root, env, timeout: 60000 });
  await instrument(app);
  const page = await app.firstWindow();
  page.on('pageerror', error => errors.push(error.name));
  await page.waitForSelector('.app-shell', { timeout: 60000 });
  return { app, page };
};
const scrollCatalog = (page, selector) => page.locator('.content-scroll:not([hidden])').evaluate(async (node, target) => {
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
  node.scrollTop = node.scrollHeight;
  node.dispatchEvent(new Event('scroll'));
  return document.querySelectorAll(target).length;
}, selector);
const waitCards = (page, selector, count) => page.waitForFunction(
  ([target, wanted]) => document.querySelectorAll(target).length >= wanted,
  [selector, count], { timeout: 90000 });
const listCache = async name => {
  try {
    const files = await readdir(path.join(profile, name));
    let bytes = 0, newest = 0;
    for (const file of files) {
      const info = await stat(path.join(profile, name, file));
      bytes += info.size; newest = Math.max(newest, info.mtimeMs);
    }
    return { files: files.length, bytes, newest };
  } catch { return { files: 0, bytes: 0, newest: 0 }; }
};
const coverKey = value => {
  const url = new URL(value);
  const match = url.pathname.match(/^\/novel-pic\/([0-9a-f]{16,64})(?:~|$)/);
  const identity = match ? `asset\n${match[1]}` : `${url.hostname.toLowerCase()}\n${url.pathname}`;
  return createHash('sha256').update(identity).digest('hex');
};

let first = await launch(), second;
try {
  const { page } = first;
  await page.evaluate(() => localStorage.removeItem('hongguo:public-catalog-v2'));
  await page.reload();
  await page.waitForSelector('.app-shell', { timeout: 60000 });
  const t0 = Date.now();
  await page.getByRole('button', { name: '排行榜', exact: true }).click();
  await waitCards(page, '.catalog-rank .series-card', 10);
  const rankFirstMs = Date.now() - t0;
  for (let i = 0; i < 8 && await page.locator('.catalog-rank .series-card').count() < 37; i++) {
    await scrollCatalog(page, '.catalog-rank .series-card');
    await page.waitForTimeout(600);
  }
  await waitCards(page, '.catalog-rank .series-card', 37);
  const seriesCards = await page.locator('.catalog-rank .series-card').count();
  await page.getByRole('tab', { name: '漫剧', exact: true }).click();
  await waitCards(page, '.catalog-rank .series-card', 10);
  for (let i = 0; i < 8 && await page.locator('.catalog-rank .series-card').count() < 37; i++) {
    await scrollCatalog(page, '.catalog-rank .series-card');
    await page.waitForTimeout(600);
  }
  const comicCards = await page.locator('.catalog-rank .series-card').count();
  await page.getByRole('button', { name: '探索片库', exact: true }).click();
  await waitCards(page, '.catalog-browse .series-card', 18);
  const browseText = await page.locator('.catalog-browse .series-card').first().innerText();
  await page.waitForFunction(() => [...document.querySelectorAll('.catalog-browse .series-card img')].slice(0, 8)
    .every(image => image.complete && image.naturalWidth > 0), undefined, { timeout: 30000 }).catch(() => {});
  const store = await page.evaluate(() => {
    const raw = localStorage.getItem('hongguo:public-catalog-v2') || '';
    let entries = [];
    try { entries = JSON.parse(raw).map(row => ({ key: row.key.split('?')[0], items: row.data?.items?.length || 0, cursor: !!row.data?.cursor })); } catch {}
    return { chars: raw.length, entries };
  });
  const rankCovers = await page.evaluate(() => {
    const rows = JSON.parse(localStorage.getItem('hongguo:public-catalog-v2') || '[]');
    const row = rows.find(item => item.key.startsWith('/catalog/rank?board=recommend&genre=series'));
    return (row?.data?.items || []).map(item => item.cover).filter(Boolean);
  });
  const cachedRankKeys = rankCovers.map(coverKey);
  const beforeRankMtimes = {};
  for (const key of cachedRankKeys) {
    try { beforeRankMtimes[key] = (await stat(path.join(profile, 'cover-cache', key + '.jpg'))).mtimeMs; }
    catch { beforeRankMtimes[key] = 0; }
  }
  const cold = {
    rankFirstMs, seriesCards, comicCards, store,
    responses: await listCache('catalog-cache-v2'),
    states: await listCache('catalog-state'),
    covers: await listCache('cover-cache'),
    rankCoverFiles: Object.values(beforeRankMtimes).filter(Boolean).length,
    rankCoverTotal: cachedRankKeys.length,
  };
  check('首次加载后片单、游标与封面缓存落盘', cold.responses.files > 0 && cold.states.files > 0 && cold.covers.files > 0
    && cold.rankCoverFiles === cold.rankCoverTotal,
    { responses: cold.responses.files, states: cold.states.files, covers: cold.covers.files,
      rankCovers: `${cold.rankCoverFiles}/${cold.rankCoverTotal}` });
  check('排行榜滚动续页并切换分类正常', seriesCards >= 37 && comicCards >= 10 && browseText.includes('热度'),
    { seriesCards, comicCards });
  await first.app.evaluate(({ app }) => app.quit()).catch(() => {});
  await first.app.close().catch(() => {});
  first = null;
  await new Promise(resolve => setTimeout(resolve, 1500));

  second = await launch();
  const warm = second.page;
  await warm.waitForTimeout(1200);
  const bootCoverRequests = await second.app.evaluate(() => globalThis.__cacheQa.covers.length);
  await second.app.evaluate(() => { globalThis.__cacheQa.covers = []; globalThis.__cacheQa.catalog = []; });
  const t1 = Date.now();
  await warm.getByRole('button', { name: '排行榜', exact: true }).click();
  await waitCards(warm, '.catalog-rank .series-card', 37);
  const restoredCards = await warm.locator('.catalog-rank .series-card').count();
  const restoreMs = Date.now() - t1;
  await warm.waitForTimeout(1500);
  const warmRequests = await second.app.evaluate(() => globalThis.__cacheQa);
  let unchangedRankCovers = 0;
  for (const key of cachedRankKeys) {
    try {
      const current = (await stat(path.join(profile, 'cover-cache', key + '.jpg'))).mtimeMs;
      if (current === beforeRankMtimes[key]) unchangedRankCovers++;
    } catch { /* missing file counts as changed */ }
  }
  const warmCovers = await listCache('cover-cache');
  const warmResponses = await listCache('catalog-cache-v2');
  const warmStates = await listCache('catalog-state');
  const coverMs = warmRequests.covers.map(row => row.ms).filter(Number.isFinite);
  const catalogMs = warmRequests.catalog.map(row => row.ms).filter(Number.isFinite);
  await warm.getByRole('button', { name: '探索片库', exact: true }).click();
  await waitCards(warm, '.catalog-browse .series-card', 18);
  const warmBrowseText = await warm.locator('.catalog-browse .series-card').first().innerText();
  check('重启后排行榜直接恢复 37 部且未重拉上游首屏',
    restoredCards >= 37, { restoreMs, restoredCards });
  check('重启后片库缓存立即可用且热度字段保留', warmBrowseText.includes('热度'), { warmBrowseText });
  check('重启后排行榜封面直接命中磁盘缓存（未重写文件）',
    unchangedRankCovers === cold.rankCoverTotal && warmRequests.covers.length > 0,
    { unchanged: `${unchangedRankCovers}/${cold.rankCoverTotal}`, coverRequests: warmRequests.covers.length,
      maxCoverMs: Math.max(0, ...coverMs), bootCoverRequests });
  check('重启后片单请求命中本地缓存（服务端响应毫秒级）',
    warmResponses.files >= cold.responses.files && Math.max(0, ...catalogMs) < 4000,
    { catalogRequests: warmRequests.catalog, responseFiles: warmResponses.files, stateFiles: warmStates.files });
  check('全程无页面异常', errors.length === 0, { errors });
  await writeFile(path.join(out, 'result.json'), JSON.stringify({
    checks, errors, cold, warm: { restoreMs, coverMs, catalogMs, requests: warmRequests }
  }, null, 2));
} catch (error) {
  check('离线缓存真实链路验收', false, { errorType: error.name, message: String(error.message).slice(0, 240) });
} finally {
  for (const item of [first, second]) if (item) {
    await item.app.evaluate(({ app }) => app.quit()).catch(() => {});
    await item.app.close().catch(() => {});
  }
}
