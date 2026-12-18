// Real App renderer regression: opening/closing playback must retain every list session.
// Standalone fixture main blocks external requests and never opens the product/user profile.
import { quietElectron as electron } from './quiet-electron.mjs';
import { expect } from '@playwright/test';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

const root = process.cwd(), out = path.resolve(process.env.HG_QA_OUT || path.join(root, '_work/browse-retention'));
await mkdir(out, { recursive: true });
const renderer = path.resolve(process.env.HG_QA_INDEX_PATH || path.join(root, 'dist/index.html'));
const preload = path.join(out, 'preload.cjs'), main = path.join(out, 'main.cjs');
function fixturePreload() {
  const { contextBridge, ipcRenderer } = require('electron');
  const bridge = { request: (route, options) => ipcRenderer.invoke('fixture:request', route, options) };
  for (const name of ['getSettings', 'saveSettings', 'getLibrary', 'getHistory', 'saveProgress', 'toggleFavorite', 'removeHistory', 'syncLibrary', 'setOnline', 'recordPlaybackDiagnostics', 'window']) bridge[name] = (...args) => ipcRenderer.invoke('fixture:call', name, args);
  bridge.mediaRequestResult = async () => ({ ok: false, error: { code: 'FIXTURE_NO_MEDIA', message: 'List lifecycle fixture' } });
  for (const name of ['onUpdate', 'onVisibility', 'onShutdown', 'onSettings', 'onSession']) bridge[name] = () => () => {};
  bridge.onLibrary = listener => {
    const forward = (_event, library) => listener(library);
    ipcRenderer.on('fixture:library', forward);
    return () => ipcRenderer.off('fixture:library', forward);
  };
  contextBridge.exposeInMainWorld('hongguo', bridge);
}
function fixtureMain(data) {
  const { app, BrowserWindow, ipcMain } = require('electron');
  app.setPath('userData', data.profile);
  const state = globalThis.__retentionQa = { requests: [], calls: [], unexpected: [], blockedNetwork: 0 };
  const settings = { theme: 'dark', quality: 'auto', rate: 1, autoplay: false, volume: 0, cacheGB: 4, closeToTray: false, bossKey: 'Ctrl+Shift+B' };
  const rows = Array.from({ length: 180 }, (_, i) => ({ id: String(99000001 + i), title: '保留样片 ' + String(i + 1).padStart(3, '0'), cover: '', intro: 'Synthetic list lifecycle fixture', totalEpisodes: 10, tags: ['动作'], actors: [] }));
  const history = rows.slice(0, 140).map((series, i) => ({ series, episode: 1, position: 5, duration: 100, watchedAt: Date.now() - i * 1000, uid: '' }));
  const library = { history: history.slice(0, 50), historyTotal: history.length, favorites: rows.slice(0, 80) };
  const groups = [{ type: 'category_dim_theme', name: '题材', items: [{ id: 'action', name: '动作' }, { id: 'romance', name: '爱情' }] }];
  ipcMain.handle('fixture:request', async (_event, route) => {
    const url = new URL(route, 'https://fixture.invalid'), params = Object.fromEntries(url.searchParams);
    state.requests.push({ path: url.pathname, params });
    if (url.pathname === '/account/session') return { loggedIn: false, uid: '', nickname: '', avatar: '', mobile: '' };
    if (url.pathname === '/catalog/filters') return { filters: { groups } };
    if (url.pathname === '/catalog/search/suggestions') return { items: [], queries: [] };
    const detail = url.pathname.match(/^\/catalog\/series\/(\d+)(?:\/(seasons|next-season|comments|enrichment))?$/);
    if (detail) {
      const series = rows.find(row => row.id === detail[1]);
      if (detail[2] === 'seasons') return { seriesId: series.id, status: 'single', source: null, currentSeason: null, seasons: [], complete: true };
      if (detail[2] === 'next-season') return { seriesId: series.id, status: 'none', next: null, season: null, nextSeason: null, firstEpisode: null, source: null };
      if (detail[2] === 'comments') return { items: [], total: 0, cursor: '', hasMore: false };
      if (detail[2] === 'enrichment') return { score: '8.6', scoreCount: 12 };
      return { series, episodes: [{ index: 1, vid: 'fixture-video', title: '第 1 集', duration: 100 }] };
    }
    if (['/catalog/home', '/catalog/browse', '/catalog/rank', '/catalog/search'].includes(url.pathname)) {
      const start = Number(params.cursor || 0), end = Math.min(rows.length, start + 24);
      return { items: rows.slice(start, end), hasMore: end < rows.length, cursor: String(end), filters: { groups } };
    }
    if (url.pathname === '/media/cache/settings') return {};
    if (url.pathname.includes('danmaku')) return { items: [], start: 0, end: 30, hasMore: false, source: 'mobile' };
    state.unexpected.push(url.pathname);
    throw new Error('Unexpected fixture route: ' + url.pathname);
  });
  ipcMain.handle('fixture:call', async (_event, name, args) => {
    state.calls.push({ name, ...(name === 'getHistory' ? { query: args[0] } : {}) });
    if (name === 'getSettings') return settings;
    if (name === 'saveSettings') return Object.assign(settings, args[0]);
    if (name === 'getLibrary' || name === 'removeHistory' || name === 'toggleFavorite') return library;
    if (name === 'syncLibrary') return { library, warnings: [] };
    if (name === 'getHistory') {
      const query = args[0] || {}, start = Number(query.cursor || 0), end = Math.min(history.length, start + (query.limit || 50));
      return { items: history.slice(start, end), total: history.length, nextCursor: end < history.length ? String(end) : null };
    }
    if (['setOnline', 'saveProgress', 'recordPlaybackDiagnostics', 'window'].includes(name)) return {};
    state.unexpected.push(name);
    throw new Error('Unexpected fixture method: ' + name);
  });
  app.whenReady().then(() => {
    const window = new BrowserWindow({ width: 1280, height: 820, show: false, frame: false, webPreferences: { preload: data.preload, contextIsolation: true, nodeIntegration: false, sandbox: true, backgroundThrottling: false, offscreen: true } });
    window.webContents.setAudioMuted(true);
    globalThis.__fixtureProgress = position => {
      history[0].position = position;
      window.webContents.send('fixture:library', library);
    };
    window.webContents.session.webRequest.onBeforeRequest({ urls: ['http://*/*', 'https://*/*', 'ws://*/*', 'wss://*/*'] }, (_details, callback) => { state.blockedNetwork++; callback({ cancel: true }); });
    window.loadFile(data.renderer);
  });
  app.on('window-all-closed', () => app.quit());
}
await writeFile(preload, '(' + fixturePreload.toString() + ')();');
await writeFile(main, '(' + fixtureMain.toString() + ')(' + JSON.stringify({ profile: path.join(out, 'profile'), preload, renderer }) + ');');
const checks = [], errors = [];
const check = (name, ok, detail) => { const value = { name, ok, ...(detail ? { detail } : {}) }; checks.push(value); console.log(JSON.stringify(value)); if (!ok) process.exitCode = 1; };
let instance, page;
try {
  const env = { ...process.env, TEMP: out, TMP: out };
  for (const key of Object.keys(env)) if (key.toUpperCase() === 'ELECTRON_RUN_AS_NODE') delete env[key];
  instance = await electron.launch({ args: [main], cwd: root, env, timeout: 30000 });
  page = await instance.firstWindow();
  page.on('pageerror', error => errors.push({ name: error.name, message: error.message.slice(0, 200) }));
  await expect(page.locator('.catalog-discover .discovery-hero')).toBeVisible();
  await page.evaluate(() => localStorage.clear());
  await page.reload();
  await expect(page.locator('.catalog-discover .discovery-hero')).toBeVisible();
  const header = page.locator('.app-header');
  const state = () => instance.evaluate(() => globalThis.__retentionQa);
  const historyQueries = async () => (await state()).calls.filter(row => row.name === 'getHistory');
  const snapshot = selector => page.evaluate(selector => {
    const list = document.querySelector(selector), scroll = document.querySelector('.content-scroll:not([hidden])');
    return { ids: [...list.querySelectorAll('.series-card')].map(node => node.dataset.seriesId), historyCount: list.querySelectorAll('.history-card').length, scroll: scroll.scrollTop, filters: [...list.querySelectorAll('[aria-pressed=true],[aria-selected=true]')].map(node => node.textContent), input: [...list.querySelectorAll('input,select')].map(node => node.value) };
  }, selector);
  const autoLoad = async selector => {
    await page.waitForTimeout(80);
    await page.waitForFunction(selector => {
      const list = document.querySelector(selector), button = list?.querySelector('.refresh-button');
      return !!document.querySelector('.content-scroll:not([hidden])') && !!list && (!button || !button.disabled)
        && !list.querySelector('.load-more.loading');
    }, selector, { timeout: 10000 });
    await page.locator('.content-scroll:not([hidden])').evaluate(async node => {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      node.scrollTop = node.scrollHeight;
      node.dispatchEvent(new Event('scroll', { bubbles: true }));
    });
  };
  async function roundTrip(label, selector, opener, autoplay = false) {
    if (label === 'discover') await page.locator('.content-scroll:not([hidden])').evaluate(node => { node.scrollTop = 650; });
    else await opener.scrollIntoViewIfNeeded();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const before = await snapshot(selector), requestBefore = (await state()).requests.filter(row => ['/catalog/home', '/catalog/browse', '/catalog/rank', '/catalog/search', '/catalog/filters'].includes(row.path)).length;
    await page.evaluate(selector => { window.__retentionList = document.querySelector(selector); }, selector);
    if (label === 'discover') await opener.evaluate(node => node.click());
    else await opener.click();
    if (!autoplay) {
      await expect(page.getByRole('dialog').getByRole('button', { name: '播放第 1 集', exact: true })).toBeVisible();
      await page.getByRole('dialog').getByRole('button', { name: '播放第 1 集', exact: true }).click();
    }
    await expect(page.locator('.playback-page:not([hidden]) .player-page')).toBeVisible();
    await page.locator('.player-heading').getByRole('button', { name: '返回', exact: true }).click();
    await expect(page.locator(selector)).toBeVisible();
    await expect(page.locator('.playback-page')).toHaveCount(0);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const after = await snapshot(selector), requestAfter = (await state()).requests.filter(row => ['/catalog/home', '/catalog/browse', '/catalog/rank', '/catalog/search', '/catalog/filters'].includes(row.path)).length;
    check(label + '保留原列表组件及全部已加载项目', await page.evaluate(selector => document.querySelector(selector) === window.__retentionList, selector) && before.ids.join() === after.ids.join() && before.historyCount === after.historyCount, { before: before.ids.length || before.historyCount, after: after.ids.length || after.historyCount });
    check(label + '保留筛选、输入及滚动位置', before.scroll > 0 && JSON.stringify(before.filters) === JSON.stringify(after.filters) && JSON.stringify(before.input) === JSON.stringify(after.input) && Math.abs(before.scroll - after.scroll) <= 1, { beforeScroll: before.scroll, afterScroll: after.scroll, beforeFilters: before.filters, afterFilters: after.filters, beforeInput: before.input, afterInput: after.input });
    check(label + '返回时不重复请求片单或分类', requestBefore === requestAfter, { before: requestBefore, after: requestAfter });
  }
  for (const mode of ['browse', 'rank', 'recommend', 'search']) {
    const selector = '.catalog-' + mode;
    if (mode === 'search') {
      await page.getByLabel('搜索剧名、演员或关键词').fill('保留样片');
      await page.getByLabel('搜索剧名、演员或关键词').press('Enter');
    } else await header.getByRole('button', { name: { browse: '探索片库', rank: '排行榜', recommend: '为你推荐' }[mode], exact: true }).click();
    await expect(page.locator(selector + ' .series-grid .series-card')).toHaveCount(24);
    if (mode === 'browse') {
      await page.getByRole('group', { name: '题材', exact: true }).getByRole('button', { name: '动作', exact: true }).click();
      await expect(page.locator(selector + ' .refresh-button')).toBeEnabled();
    }
    if (mode === 'rank') {
      await page.getByRole('tab', { name: '漫剧', exact: true }).click();
      await page.getByRole('button', { name: '新剧榜', exact: true }).click();
      await expect(page.locator(selector + ' .refresh-button')).toBeEnabled();
    }
    for (const count of [48, 72]) {
      await autoLoad(selector);
      await expect(page.locator(selector + ' .series-grid .series-card')).toHaveCount(count);
    }
    await roundTrip(mode, selector, page.locator(selector + ' .series-grid .series-poster-button').nth(35));
    const current = await page.locator(selector + ' .series-grid .series-card').count();
    await autoLoad(selector);
    await expect(page.locator(selector + ' .series-grid .series-card')).toHaveCount(current + 24);
    const requests = (await state()).requests.filter(row => row.path === ({ browse: '/catalog/browse', rank: '/catalog/rank', recommend: '/catalog/home', search: '/catalog/search' }[mode]));
    check(mode + '从原分页游标继续加载', current === 72 && requests.at(-1).params.cursor === '72', { current, lastCursor: requests.at(-1).params.cursor });
  }
  await header.getByRole('button', { name: '观看历史', exact: true }).click();
  await expect(page.locator('.history-card')).toHaveCount(50);
  await page.getByLabel('搜索观看历史').fill('保留样片');
  await page.getByLabel('历史观看状态').selectOption('unfinished');
  await expect.poll(async () => (await state()).calls.filter(row => row.name === 'getHistory').at(-1)?.query).toMatchObject({ search: '保留样片', status: 'unfinished' });
  await expect(page.locator('.history-overview')).toContainText('匹配');
  await page.getByRole('button', { name: '更早的观看记录' }).click();
  await expect(page.locator('.history-card')).toHaveCount(100);
  const historyBefore = (await historyQueries()).length;
  await roundTrip('history', '.history-page', page.locator('.history-poster').nth(60), true);
  const historyAfter = (await historyQueries()).length;
  check('进度未变时返回不重查历史', historyBefore === historyAfter, { before: historyBefore, after: historyAfter });
  await page.getByRole('button', { name: '更早的观看记录' }).click();
  await expect(page.locator('.history-card')).toHaveCount(140);
  check('历史从原游标继续加载', (await historyQueries()).at(-1).query.cursor === '100');
  await page.locator('.history-poster').nth(110).click();
  await expect(page.locator('.playback-page:not([hidden]) .player-page')).toBeVisible();
  const beforeProgress = (await historyQueries()).length;
  for (const position of [25, 42]) {
    await instance.evaluate((_electron, position) => globalThis.__fixtureProgress(position), position);
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  }
  const duringProgress = (await historyQueries()).length;
  check('播放期间合并多次历史更新，不重复查询隐藏列表', beforeProgress === duringProgress, { before: beforeProgress, after: duringProgress });
  await page.locator('.player-heading').getByRole('button', { name: '返回', exact: true }).click();
  await expect(page.locator('.history-page')).toBeVisible();
  await expect(page.locator('.history-progress').first()).toHaveAttribute('aria-label', '本集观看进度 42%');
  await expect(page.locator('.history-card')).toHaveCount(140);
  const progressQueries = (await historyQueries()).slice(beforeProgress);
  check('收到片库变更通知后仅刷新一次，保留历史筛选和分页', progressQueries.length === 2 && progressQueries[0].query.limit === 100 && progressQueries[1].query.cursor === '100' && progressQueries.every(row => row.query.status === 'unfinished' && row.query.search === '保留样片'), { queries: progressQueries.length });
  await header.getByRole('button', { name: '我的收藏', exact: true }).click();
  await expect(page.locator('.favorites-page .series-card')).toHaveCount(80);
  await page.getByLabel('搜索我的收藏').fill('保留样片 0');
  await roundTrip('favorites', '.favorites-page', page.locator('.favorites-page .series-poster-button').nth(35));
  const boardsBefore = (await state()).requests.filter(row => row.path === '/catalog/rank').length;
  await header.getByRole('button', { name: '发现', exact: true }).click();
  await expect(page.locator('.catalog-discover .discovery-hero')).toBeVisible();
  await expect.poll(async () => (await state()).requests.filter(row => row.path === '/catalog/rank').length).toBe(boardsBefore + 2);
  await roundTrip('discover', '.catalog-discover', page.locator('.discovery-hero-copy .discovery-detail'));
  check('无渲染异常与意外 API', errors.length === 0 && (await state()).unexpected.length === 0, { errors, unexpected: (await state()).unexpected });
} catch (error) {
  check('执行列表保留验收', false, { error: String(error.message).slice(0, 500), errors });
} finally {
  const audit = instance ? await instance.evaluate(() => globalThis.__retentionQa).catch(() => null) : null;
  if (instance) { await instance.evaluate(({ app }) => app.quit()).catch(() => {}); await instance.close().catch(() => {}); }
  await writeFile(path.join(out, 'result.json'), JSON.stringify({ checks, errors, audit }, null, 2));
}
