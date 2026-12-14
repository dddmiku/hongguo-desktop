// Live HEIC cover recovery on the production Electron main + renderer.
// Reuses only an owned anonymous QA profile; never opens the user's profile.
import { quietElectron as electron } from './quiet-electron.mjs';
import { expect } from '@playwright/test';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';

const root = process.cwd();
const out = path.resolve(process.env.HG_COVER_QA_OUT || '_work/cover-images');
const profile = path.resolve(process.env.HG_COVER_QA_PROFILE || '_work/live-pc/data');
const ownerFile = path.resolve(process.env.HG_COVER_QA_OWNER || '_work/live-pc/owner.json');
const executable = process.env.HG_COVER_QA_EXECUTABLE;
await mkdir(out, { recursive: true });
if (JSON.parse(await readFile(ownerFile, 'utf8')).kind !== 'hongguo-pc-live-readonly-v1') {
  throw new Error('需要已登记的自有匿名QA档案与owner标记');
}
const env = { ...process.env, HG_TEST_DATA_DIR: profile, HG_TEST_BACKGROUND: '1', TEMP: out, TMP: out };
for (const key of Object.keys(env)) if (key.toUpperCase() === 'ELECTRON_RUN_AS_NODE') delete env[key];

const checks = [], failures = [], errors = [];
let instance, page;
const check = (name, ok, detail) => {
  const row = { name, ok, ...(detail === undefined ? {} : { detail }) };
  checks.push(row); console.log(JSON.stringify(row)); if (!ok) failures.push(name);
};
const imageState = selector => page.evaluate(rootSelector => {
  const cards = [...document.querySelectorAll(rootSelector)];
  const images = cards.map(card => card.querySelector('img.poster,img')).filter(Boolean);
  const schemes = {};
  for (const image of images) {
    const scheme = image.src.split(':', 1)[0];
    schemes[scheme] = (schemes[scheme] || 0) + 1;
  }
  return {
    cards: cards.length,
    images: images.length,
    loaded: images.filter(image => image.complete && image.naturalWidth > 0).length,
    failed: images.filter(image => image.complete && image.naturalWidth === 0).length,
    placeholders: cards.filter(card => card.querySelector('.poster-placeholder')).length,
    schemes,
    dimensions: images.filter(image => image.naturalWidth > 0).slice(0, 3)
      .map(image => [image.naturalWidth, image.naturalHeight]),
  };
}, selector);
const scrollUntilLoaded = async selector => {
  const scroller = page.locator('.content-scroll');
  const height = await scroller.evaluate(node => node.scrollHeight);
  for (let y = 0; y <= Math.min(height, 12000); y += 450) {
    await scroller.evaluate((node, top) => { node.scrollTop = top; }, y);
    await page.waitForTimeout(200);
  }
  await scroller.evaluate(node => { node.scrollTop = node.scrollHeight; });
  await page.waitForTimeout(350);
  await page.waitForFunction(locator => {
    const images = [...document.querySelectorAll(locator + ' img.poster,' + locator + ' img')];
    return images.length > 0 && images.every(image => image.complete);
  }, selector, { timeout: 45000 }).catch(() => {});
  await scroller.evaluate(node => { node.scrollTop = 0; });
  await page.waitForTimeout(250);
  return imageState(selector);
};
const goodImages = (state, minimum, convertedRequired = false) => state.cards >= minimum
  && state.images === state.cards && state.loaded === state.images && state.failed === 0
  && state.placeholders === 0
  && (state.schemes['hongguo-cover'] || 0) + (state.schemes.https || 0) === state.images
  && (!convertedRequired || (state.schemes['hongguo-cover'] || 0) > 0);

try {
  instance = await electron.launch(executable
    ? { executablePath: path.resolve(executable), args: [], env, timeout: 60000 }
    : { args: ['.'], cwd: root, env, timeout: 60000 });
  page = await instance.firstWindow();
  page.on('pageerror', error => errors.push(error.name));
  await instance.evaluate(() => {
    globalThis.__coverQa = { catalog: [], covers: [] };
    const original = globalThis.fetch;
    globalThis.fetch = async (...args) => {
      const url = new URL(String(args[0])), started = Date.now();
      if (!url.pathname.startsWith('/catalog/')) return original(...args);
      const row = { path: url.pathname, started };
      row.done = false;
      if (url.pathname === '/catalog/cover') globalThis.__coverQa.covers.push(row);
      else globalThis.__coverQa.catalog.push(row);
      try {
        const response = await original(...args);
        row.status = response.status;
        row.ms = Date.now() - started;
        if (row.path === '/catalog/cover') {
          row.type = response.headers.get('content-type');
          row.bytes = Number(response.headers.get('content-length')) || 0;
        }
        row.done = true;
        return response;
      } catch {
        row.error = true;
        row.ms = Date.now() - started;
        row.done = true;
        throw new Error('catalog request failed');
      }
    };
  });
  const settleRequests = async (timeout = 45000) => {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      const pending = await instance.evaluate(() => [
        ...globalThis.__coverQa.catalog, ...globalThis.__coverQa.covers,
      ].filter(row => row.done === false).length);
      if (!pending) return true;
      await page.waitForTimeout(120);
    }
    return false;
  };
  await page.waitForSelector('.app-shell', { timeout: 60000 });
  await page.waitForSelector('.discovery-hero-copy h2', { timeout: 90000 });
  await page.locator('.discovery-latest-strip .series-card').first().waitFor({ timeout: 30000 });
  const discovery = await scrollUntilLoaded('.discovery-content [data-series-id]');
  check('发现页全部封面从缓存/新接口恢复', discovery.cards >= 20 && discovery.images === discovery.cards
    && discovery.loaded === discovery.images && discovery.failed === 0 && discovery.placeholders === 0
    && discovery.schemes['hongguo-cover'] > 0, discovery);
  await page.screenshot({ path: path.join(out, 'discover.png') });

  await page.locator('.top-nav button[aria-label="探索片库"]').click();
  await expect(page.locator('.catalog-browse .series-card').first()).toBeVisible({ timeout: 60000 });
  const initialBrowse = await scrollUntilLoaded('.catalog-browse .series-card');
  check('探索片库首屏及向下滚动封面全部可见', goodImages(initialBrowse, 18), initialBrowse);
  await page.screenshot({ path: path.join(out, 'browse.png') });

  const beforeRefresh = await instance.evaluate(() => globalThis.__coverQa.catalog
    .filter(row => row.path === '/catalog/browse').length);
  await expect(page.locator('.catalog-browse .refresh-button')).toBeEnabled({ timeout: 30000 });
  await page.locator('.catalog-browse .refresh-button').click();
  const refreshDeadline = Date.now() + 30000;
  let afterRefresh = beforeRefresh;
  while (Date.now() < refreshDeadline) {
    afterRefresh = await instance.evaluate(() => globalThis.__coverQa.catalog
      .filter(row => row.path === '/catalog/browse').length);
    if (afterRefresh > beforeRefresh) break;
    await page.waitForTimeout(100);
  }
  check('片库刷新请求实际发出', afterRefresh > beforeRefresh, { before: beforeRefresh, after: afterRefresh });
  check('片库刷新请求完成', await settleRequests(), { settled: true });
  await expect(page.locator('.catalog-browse .series-card').first()).toBeVisible();
  const refreshed = await scrollUntilLoaded('.catalog-browse .series-card');
  check('刷新片库后封面仍无占位图且无失败请求', goodImages(refreshed, 18, true), refreshed);

  const firstCard = page.locator('.catalog-browse .series-card').first();
  await firstCard.locator('.series-poster-button').click();
  await expect(page.locator('.detail-hero')).toBeVisible({ timeout: 60000 });
  await page.waitForFunction(() => {
    const image = document.querySelector('.detail-hero img');
    return !!image && image.complete && image.naturalWidth > 0;
  }, undefined, { timeout: 20000 }).catch(() => {});
  const detail = await imageState('.detail-hero');
  check('详情页通行证封面正常', detail.loaded >= 1 && detail.failed === 0
    && detail.placeholders === 0 && (detail.schemes['hongguo-cover'] || 0) >= 1, detail);
  await page.getByRole('dialog').getByRole('button', { name: '关闭', exact: true }).click();

  await page.locator('.top-nav button[aria-label="排行榜"]').click();
  await expect(page.locator('.catalog-rank .series-card').first()).toBeVisible({ timeout: 60000 });
  const rank = await scrollUntilLoaded('.catalog-rank .series-card');
  check('排行榜封面从同一转换链路加载', goodImages(rank, 1), rank);
  await page.screenshot({ path: path.join(out, 'rank.png') });

  const rankBefore = await instance.evaluate(() => globalThis.__coverQa.catalog
    .filter(row => row.path === '/catalog/rank').length);
  await expect(page.locator('.catalog-rank .refresh-button')).toBeEnabled({ timeout: 30000 });
  await page.locator('.catalog-rank .refresh-button').click();
  const rankDeadline = Date.now() + 45000;
  let rankAfter = rankBefore;
  while (Date.now() < rankDeadline) {
    rankAfter = await instance.evaluate(() => globalThis.__coverQa.catalog
      .filter(row => row.path === '/catalog/rank').length);
    if (rankAfter > rankBefore) break;
    await page.waitForTimeout(120);
  }
  check('排行榜刷新请求实际发出', rankAfter > rankBefore, { before: rankBefore, after: rankAfter });
  check('排行榜刷新请求完成', await settleRequests(), { settled: true });
  await expect(page.locator('.catalog-rank .refresh-button')).toBeEnabled({ timeout: 30000 });
  const freshRank = await scrollUntilLoaded('.catalog-rank .series-card');
  check('刷新排行榜后封面保持可见', goodImages(freshRank, 1), freshRank);
  await page.screenshot({ path: path.join(out, 'rank-fresh.png') });

  const coversBeforeRejected = await instance.evaluate(() => globalThis.__coverQa.covers.length);
  const rejected = await page.evaluate(() => new Promise(resolve => {
    const image = new Image();
    image.onerror = () => resolve(true);
    image.onload = () => resolve(false);
    image.src = 'hongguo-cover://image?url=' + encodeURIComponent('https://example.com/outside.heic');
    document.body.append(image);
    setTimeout(() => { image.remove(); resolve(false); }, 4000);
  }));
  const coversAfterRejected = await instance.evaluate(() => globalThis.__coverQa.covers.length);
  check('自定义协议拒绝白名单外地址且不调用转码后端',
    rejected && coversAfterRejected === coversBeforeRejected,
    { rejected, backendCalls: coversAfterRejected - coversBeforeRejected });

  await settleRequests();
  const audit = await instance.evaluate(() => globalThis.__coverQa);
  const covers = audit.covers;
  const failedCovers = covers.filter(row => row.status !== 200
    || !String(row.type).startsWith('image/jpeg') || row.error).slice(0, 12)
    .map(row => ({ status: row.status, type: row.type, bytes: row.bytes, ms: row.ms, error: !!row.error }));
  const coverSummary = {
    requests: covers.length,
    ok: covers.filter(row => row.status === 200 && String(row.type).startsWith('image/jpeg')).length,
    failures: covers.filter(row => row.status !== 200 || !String(row.type).startsWith('image/jpeg') || row.error).length,
    maxMs: covers.reduce((max, row) => Math.max(max, row.ms || 0), 0),
    bytesMin: Math.min(...covers.filter(row => row.bytes > 0).map(row => row.bytes)),
    bytesMax: Math.max(...covers.filter(row => row.bytes > 0).map(row => row.bytes)),
  };
  check('目录封面请求均为有界JPEG且无失败', covers.length > 0 && coverSummary.failures === 0
    && coverSummary.ok === coverSummary.requests && covers.every(row => row.bytes > 0 && row.bytes <= 4 * 1024 * 1024),
    { ...coverSummary, failedCovers });
  check('生产渲染无页面异常', errors.length === 0, { errors: errors.length });
  check('匿名QA未出现登录态', await page.locator('.header-account.signed-in').count() === 0);
  await writeFile(path.join(out, 'result.json'), JSON.stringify({
    scope: executable ? 'packaged production executable, owned anonymous QA profile, live public catalog images'
      : 'source-built production main/renderer, owned anonymous QA profile, live public catalog images',
    userProfileUsed: false, checks, failures, errors, coverSummary,
    catalogRoutes: audit.catalog.map(row => ({ path: row.path, status: row.status, ms: row.ms })),
  }, null, 2));
} catch (error) {
  failures.push('harness');
  errors.push(error instanceof Error ? error.name : 'unknown');
  if (page) await page.screenshot({ path: path.join(out, 'failure.png') }).catch(() => {});
  await writeFile(path.join(out, 'result.json'), JSON.stringify({
    scope: 'production main/renderer, owned anonymous QA profile',
    complete: false, failures, errors, checks,
  }, null, 2));
  console.error('cover image QA failed: ' + (error instanceof Error ? error.name : 'unknown'));
  process.exitCode = 1;
} finally {
  await instance?.evaluate(({ app }) => app.quit()).catch(() => {});
  await instance?.close().catch(() => {});
}
if (failures.length) process.exitCode = 1;
