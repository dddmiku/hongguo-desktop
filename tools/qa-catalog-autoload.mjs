// Deterministic production-renderer QA for scroll-driven catalog continuation.
// Uses a fixture Electron main (mock IPC + blocked network) and an owned QA profile only.
import { quietElectron as electron } from './quiet-electron.mjs';
import { expect } from '@playwright/test';
import { mkdir, writeFile } from 'node:fs/promises';
import path from 'node:path';

const root = process.cwd();
const out = path.resolve(process.env.HG_AUTOLOAD_QA_OUT || '_work/catalog-autoload');
const profile = path.resolve(process.env.HG_AUTOLOAD_QA_PROFILE || path.join(out, 'profile'));
const renderer = path.resolve(process.env.HG_AUTOLOAD_QA_INDEX || path.join(root, 'dist/index.html'));
const preload = path.join(out, 'preload.cjs');
const main = path.join(out, 'main.cjs');
await mkdir(out, { recursive: true });
await mkdir(profile, { recursive: true });

function fixturePreload() {
  const { contextBridge, ipcRenderer } = require('electron');
  const bridge = {
    request: (route, options) => ipcRenderer.invoke('fixture:request', route, options),
    openExternal: () => Promise.resolve({}),
    exportDiagnostics: () => Promise.resolve({}),
    checkUpdate: () => Promise.resolve(null),
    downloadUpdate: () => Promise.resolve({}),
  };
  for (const name of [
    'getSettings', 'saveSettings', 'getLibrary', 'getHistory', 'saveProgress', 'toggleFavorite',
    'removeHistory', 'syncLibrary', 'setOnline', 'recordPlaybackDiagnostics', 'window',
  ]) bridge[name] = (...args) => ipcRenderer.invoke('fixture:call', name, args);
  bridge.mediaRequestResult = async () => ({
    ok: false,
    error: { code: 'FIXTURE_NO_MEDIA', message: 'Catalog autoload fixture' },
  });
  for (const name of ['onUpdate', 'onVisibility', 'onShutdown', 'onSettings', 'onSession']) {
    bridge[name] = () => () => {};
  }
  bridge.onLibrary = listener => {
    const forward = (_event, library) => listener(library);
    ipcRenderer.on('fixture:library', forward);
    return () => ipcRenderer.off('fixture:library', forward);
  };
  contextBridge.exposeInMainWorld('hongguo', bridge);
}

function fixtureMain(config) {
  const { app, BrowserWindow, ipcMain, session } = require('electron');
  app.setPath('userData', config.profile);
  app.commandLine.appendSwitch('disable-background-networking');
  const state = globalThis.__autoloadQa = {
    profile: app.getPath('userData'),
    requests: [],
    calls: [],
    unexpected: [],
    blockedNetwork: 0,
    controls: { holdCursor: '', failCursor: '', failRemaining: 0 },
  };
  const hold = globalThis.__autoloadHold = [];
  const byId = new Map();
  const settings = {
    theme: 'dark', quality: 'auto', rate: 1, autoplay: false, volume: 0,
    cacheGB: 4, closeToTray: false, bossKey: 'Ctrl+Shift+B',
  };
  const library = { history: [], historyTotal: 0, favorites: [] };
  const groups = [{ type: 'category_dim_theme', name: '题材', items: [{ id: 'action', name: '动作' }] }];
  const rows = (base, prefix, start, end) => Array.from({ length: end - start }, (_, offset) => {
    const index = start + offset;
    const series = {
      id: String(base + index),
      title: `${prefix} ${String(index + 1).padStart(3, '0')}`,
      cover: '',
      intro: `合成自动续页样片 ${prefix}`,
      totalEpisodes: 20,
      tags: ['测试'],
      actors: [],
    };
    byId.set(series.id, series);
    return series;
  });
  const dataPage = (base, prefix, start, end, cursor, hasMore = true, warning) => ({
    items: rows(base, prefix, start, end),
    hasMore,
    cursor,
    ...(warning ? { warning } : {}),
  });
  const failIfNeeded = cursor => {
    if (!cursor || state.controls.failCursor !== cursor || state.controls.failRemaining <= 0) return;
    state.controls.failRemaining--;
    throw new Error("Error invoking remote method 'api:request': ContentRequestError: 后续内容暂未加载，请重试");
  };
  const holdIfNeeded = async cursor => {
    if (!cursor || state.controls.holdCursor !== cursor) return;
    await new Promise(resolve => hold.push(resolve));
  };
  const record = (url, kind) => {
    const row = {
      kind,
      path: url.pathname,
      cursor: url.searchParams.get('cursor') || '',
      refresh: url.searchParams.get('refresh'),
      mode: url.searchParams.get('mode'),
      board: url.searchParams.get('board'),
      genre: url.searchParams.get('genre'),
      q: url.searchParams.get('q'),
      limit: url.searchParams.get('limit'),
      route: url.pathname + url.search,
    };
    state.requests.push(row);
    return row;
  };

  ipcMain.handle('fixture:request', async (_event, route) => {
    const url = new URL(route, 'https://fixture.invalid');
    const pathname = url.pathname, params = url.searchParams, cursor = params.get('cursor') || '';
    if (pathname === '/account/session') return { loggedIn: false, uid: '', nickname: '', avatar: '', mobile: '' };
    if (pathname === '/catalog/search/suggestions') {
      record(url, 'suggestions');
      return { items: [], queries: [] };
    }
    if (pathname === '/catalog/filters') {
      record(url, 'filters');
      return { filters: { groups } };
    }
    if (pathname === '/media/cache/settings') return {};
    if (pathname.includes('danmaku')) return { items: [], start: 0, end: 30, hasMore: false, source: 'mobile' };
    if (!pathname.startsWith('/catalog/')) {
      state.unexpected.push('request:' + pathname);
      throw new Error('Unexpected fixture route: ' + pathname);
    }

    record(url, 'catalog');
    failIfNeeded(cursor);
    await holdIfNeeded(cursor);

    const detail = pathname.match(/^\/catalog\/series\/(\d+)(?:\/(seasons|next-season|comments))?$/);
    if (detail) {
      const id = detail[1];
      const series = byId.get(id) || {
        id, title: '合成详情样片', cover: '', intro: '', totalEpisodes: 1, tags: [], actors: [],
      };
      if (detail[2] === 'seasons') {
        return { seriesId: id, status: 'single', source: null, currentSeason: null, seasons: [], complete: true };
      }
      if (detail[2] === 'next-season') {
        return { seriesId: id, status: 'none', next: null, season: null, nextSeason: null, firstEpisode: null, source: null };
      }
      if (detail[2] === 'comments') return { items: [], total: 0, cursor: '', hasMore: false };
      return { series, episodes: [{ index: 1, vid: 'fixture-video', title: '第 1 集', duration: 100 }] };
    }

    if (pathname === '/catalog/home') {
      const mode = params.get('mode');
      if (mode === 'discover') return dataPage(9000000, '发现样片', 0, 12, '', false);
      if (!cursor) return dataPage(11000000, '推荐自动续页', 0, 24, 'rec-p2');
      if (cursor === 'rec-p2') return dataPage(11000000, '推荐自动续页', 20, 48, 'rec-p3');
      if (cursor === 'rec-p3') return dataPage(11000000, '推荐自动续页', 44, 72, '', false);
      throw new Error('推荐分页游标串用');
    }

    if (pathname === '/catalog/search') {
      const query = params.get('q') || '';
      if (query === '自动搜') {
        if (!cursor) return dataPage(12000000, '自动搜索', 0, 24, 'search-a1');
        if (cursor === 'search-a1') return dataPage(12000000, '自动搜索', 20, 44, 'search-a2');
        if (cursor === 'search-a2') return dataPage(12000000, '自动搜索', 40, 60, '', false);
      }
      if (query === '自动搜二') {
        if (!cursor) return dataPage(13000000, '第二搜索', 0, 24, 'search-b1');
        if (cursor === 'search-b1') return dataPage(13000000, '第二搜索', 20, 44, '', false);
      }
      if (query === '自动放大') {
        if (!cursor) return dataPage(19000000, '放大后自动补齐', 0, 10, 'resize-p2');
        if (cursor === 'resize-p2') return dataPage(19000000, '放大后自动补齐', 10, 20, '', false);
      }
      throw new Error('搜索分页游标串用');
    }

    if (pathname === '/catalog/browse') {
      if (!cursor) return dataPage(14000000, '探索自动续页', 0, 24, 'stuck-cursor');
      if (cursor === 'stuck-cursor') return { items: [], hasMore: true, cursor: 'stuck-cursor', filters: { groups } };
      throw new Error('片库分页游标串用');
    }

    if (pathname === '/catalog/rank') {
      const board = params.get('board'), genre = params.get('genre');
      if (genre === 'series' && board === 'recommend') {
        if (!cursor) return dataPage(15000000, '推荐榜自动续页', 0, 10, 'rank-rec-1');
        if (cursor === 'rank-rec-1') return dataPage(15000000, '推荐榜自动续页', 8, 20, 'rank-rec-2');
        if (cursor === 'rank-rec-2') return dataPage(15000000, '推荐榜自动续页', 18, 23, '', false);
      }
      if (genre === 'series' && board === 'new') {
        if (!cursor) return dataPage(16000000, '新季榜自动续页', 0, 10, 'rank-new-1');
        if (cursor === 'rank-new-1') return dataPage(16000000, '新季榜自动续页', 8, 20, '', false);
      }
      if (!cursor && genre === 'short_play') {
        return dataPage(board === 'new' ? 17100000 : 17000000, '发现榜单', 0, 12, '', false);
      }
      if (!cursor) return dataPage(18000000, '其他榜单', 0, 10, '', false);
      throw new Error('榜单分页游标串用');
    }

    state.unexpected.push('route:' + pathname);
    throw new Error('Unexpected catalog route: ' + pathname);
  });

  ipcMain.handle('fixture:call', async (_event, name, args) => {
    state.calls.push({ name });
    if (name === 'getSettings') return settings;
    if (name === 'saveSettings') return Object.assign(settings, args[0]);
    if (name === 'getLibrary' || name === 'removeHistory' || name === 'toggleFavorite' || name === 'saveProgress') return library;
    if (name === 'syncLibrary') return { library, warnings: [] };
    if (name === 'getHistory') return { items: [], total: 0, nextCursor: null };
    if (name === 'setOnline') return { online: args[0] };
    if (['recordPlaybackDiagnostics', 'window'].includes(name)) return {};
    state.unexpected.push('call:' + name);
    throw new Error('Unexpected fixture method: ' + name);
  });

  app.whenReady().then(() => {
    session.defaultSession.webRequest.onBeforeRequest(
      { urls: ['http://*/*', 'https://*/*', 'ws://*/*', 'wss://*/*'] },
      (_details, done) => { state.blockedNetwork++; done({ cancel: true }); },
    );
    const window = new BrowserWindow({
      width: 1280,
      height: 760,
      show: false,
      frame: false,
      webPreferences: {
        preload: config.preload,
        contextIsolation: true,
        nodeIntegration: false,
        sandbox: true,
        backgroundThrottling: false,
        offscreen: true,
      },
    });
    window.webContents.setAudioMuted(true);
    window.loadFile(config.renderer);
  });
  app.on('window-all-closed', () => app.quit());
}

await writeFile(preload, '(' + fixturePreload.toString() + ')();', 'utf8');
await writeFile(main, '(' + fixtureMain.toString() + ')(' + JSON.stringify({ profile, preload, renderer }) + ');', 'utf8');

const checks = [], errors = [];
const check = (name, ok, detail) => {
  const row = { name, ok, ...(detail === undefined ? {} : { detail }) };
  checks.push(row);
  console.log(JSON.stringify(row));
  if (!ok) throw new Error('CHECK_FAILED: ' + name);
};

let instance, page;
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
try {
  const env = { ...process.env, TEMP: out, TMP: out, TMPDIR: out };
  for (const key of Object.keys(env)) if (key.toUpperCase() === 'ELECTRON_RUN_AS_NODE') delete env[key];
  instance = await electron.launch({ args: [main], cwd: root, env, timeout: 45000 });
  page = await instance.firstWindow();
  page.setDefaultTimeout(12000);
  page.on('pageerror', error => errors.push({ name: error.name, message: String(error.message).slice(0, 300) }));

  const actualProfile = await instance.evaluate(({ app }) => app.getPath('userData'));
  check('仅使用隔离的自动续页 QA 档案', path.resolve(actualProfile) === profile, { profile: actualProfile });

  const audit = () => instance.evaluate(() => ({
    requests: globalThis.__autoloadQa.requests,
    pending: globalThis.__autoloadHold.length,
    unexpected: globalThis.__autoloadQa.unexpected,
    blockedNetwork: globalThis.__autoloadQa.blockedNetwork,
    calls: globalThis.__autoloadQa.calls,
  }));
  const setControls = patch => instance.evaluate((_electron, patch) => {
    Object.assign(globalThis.__autoloadQa.controls, patch);
  }, patch);
  const releaseHold = () => instance.evaluate(() => {
    globalThis.__autoloadQa.controls.holdCursor = '';
    for (const resolve of globalThis.__autoloadHold.splice(0)) resolve();
  });
  const until = async (predicate, timeout = 9000, message = 'condition') => {
    const deadline = Date.now() + timeout;
    while (Date.now() < deadline) {
      if (await predicate()) return true;
      await wait(45);
    }
    throw new Error('Timed out waiting for ' + message);
  };
  const requestsMatching = (list, predicate) => list.requests.filter(predicate);
  const ids = () => page.locator('.catalog-page .series-card').evaluateAll(nodes => nodes.map(node => node.dataset.seriesId));
  const waitCardCount = async (selector, count, timeout = 10000) => {
    await page.waitForFunction(({ selector, count }) => document.querySelectorAll(selector + ' .series-card').length === count,
      { selector, count }, { timeout });
  };
  const expectedIds = (base, count) => Array.from({ length: count }, (_, index) => String(base + index));
  const sameIds = (actual, expected) => actual.length === expected.length && actual.every((value, index) => value === expected[index]);
  const noLegacyButton = async label => {
    const named = await page.getByRole('button', { name: /加载更多故事|更多故事/ }).count();
    const marker = await page.locator('.load-more button').count();
    check(label + '不显示手动加载更多按钮', named === 0 && marker === 0, { named, marker });
  };
  const scrollGeometry = () => page.evaluate(() => {
    const scroller = document.querySelector('.content-scroll:not([hidden])');
    if (!scroller) return null;
    return {
      top: scroller.scrollTop,
      clientHeight: scroller.clientHeight,
      scrollHeight: scroller.scrollHeight,
      distance: scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop,
    };
  });
  const scrollToBottom = async (events = 1) => page.evaluate(events => {
    const scroller = document.querySelector('.content-scroll:not([hidden])');
    if (!scroller) throw new Error('Missing catalog scroll container');
    for (let index = 0; index < events; index++) {
      scroller.scrollTop = scroller.scrollHeight;
      scroller.dispatchEvent(new Event('scroll', { bubbles: true }));
    }
    return scroller.scrollTop;
  }, events);

  await page.waitForSelector('.app-shell');
  await page.evaluate(() => localStorage.clear());
  await page.reload();
  await page.waitForSelector('.catalog-discover .discovery-hero');
  await wait(650);

  // 1. Recommendation: first page stays idle until a real downward scroll, then a
  // burst of scroll events while the continuation is pending must issue one request.
  await page.locator('.top-nav').getByRole('button', { name: '为你推荐', exact: true }).click();
  await page.waitForSelector('.catalog-recommend');
  await waitCardCount('.catalog-recommend', 24);
  await wait(350);
  let auditNow = await audit();
  const recommend = row => row.path === '/catalog/home' && row.mode === 'recommend';
  let recommendFirst = requestsMatching(auditNow, recommend);
  check('推荐首屏只取一次且不提前请求续页', recommendFirst.length === 1 && !recommendFirst[0].cursor,
    recommendFirst.map(row => ({ cursor: row.cursor, refresh: row.refresh })));
  await noLegacyButton('推荐页');
  const recommendGeometry = await scrollGeometry();
  check('推荐首屏足够长，滚动前确实未触底', recommendGeometry && recommendGeometry.top === 0 &&
    recommendGeometry.scrollHeight > recommendGeometry.clientHeight + 120 &&
    recommendGeometry.distance > 480, recommendGeometry);

  await setControls({ holdCursor: 'rec-p2' });
  await scrollToBottom();
  await until(async () => (await audit()).pending === 1, 7000, 'held recommendation continuation');
  await page.evaluate(() => {
    const scroller = document.querySelector('.content-scroll:not([hidden])');
    for (let index = 0; index < 12; index++) {
      scroller.scrollTop = scroller.scrollHeight - (index % 3) * 12;
      scroller.dispatchEvent(new Event('scroll', { bubbles: true }));
    }
  });
  await wait(180);
  auditNow = await audit();
  const recContinuation = requestsMatching(auditNow, row => recommend(row) && row.cursor === 'rec-p2');
  check('快速连续滚动只产生一个在途续页请求', recContinuation.length === 1 && auditNow.pending === 1,
    { requests: recContinuation.length, pending: auditNow.pending });
  await releaseHold();
  await waitCardCount('.catalog-recommend', 48);
  const recommendIds = await ids();
  check('自动续页按原顺序追加且跨页重复只保留一份', sameIds(recommendIds, expectedIds(11000000, 48)),
    { count: recommendIds.length, first: recommendIds[0], last: recommendIds.at(-1) });
  check('推荐自动续页完成后无错误提示', await page.locator('.catalog-recommend .catalog-warning').count() === 0);
  await noLegacyButton('推荐续页后');

  // 2. Search: a continuation failure must stop and expose one manual retry; retry
  // resumes from the same cursor. A new query starts a fresh continuation session.
  const search = page.getByLabel('搜索剧名、演员或关键词');
  await search.fill('自动搜');
  await search.press('Enter');
  await page.waitForSelector('.catalog-search');
  await waitCardCount('.catalog-search', 24);
  await wait(250);
  auditNow = await audit();
  const searchRow = (query, cursor) => row => row.path === '/catalog/search' && row.q === query && row.cursor === cursor;
  const searchInitial = requestsMatching(auditNow, searchRow('自动搜', ''));
  check('新搜索首批只请求一次且未自动取后续页', searchInitial.length === 1 &&
    requestsMatching(auditNow, searchRow('自动搜', 'search-a1')).length === 0, searchInitial);
  await noLegacyButton('搜索页');

  await setControls({ failCursor: 'search-a1', failRemaining: 1 });
  await scrollToBottom();
  await page.waitForSelector('.catalog-search .catalog-warning');
  const failedIds = await ids();
  auditNow = await audit();
  check('第二页失败保留已加载片单并只展示一次错误', sameIds(failedIds, expectedIds(12000000, 24)) &&
    requestsMatching(auditNow, searchRow('自动搜', 'search-a1')).length === 1 &&
    await page.locator('.catalog-search .catalog-warning').getByRole('button', { name: '重试', exact: true }).count() === 1,
    { cards: failedIds.length, warning: await page.locator('.catalog-search .catalog-warning').textContent() });
  await wait(750);
  auditNow = await audit();
  check('续页失败后不会自动循环重试', requestsMatching(auditNow, searchRow('自动搜', 'search-a1')).length === 1);
  await noLegacyButton('搜索错误状态');

  await page.locator('.catalog-search .catalog-warning').getByRole('button', { name: '重试', exact: true }).click();
  await waitCardCount('.catalog-search', 44);
  await until(async () => await page.locator('.catalog-search .catalog-warning').count() === 0, 5000, 'warning clear');
  const retriedIds = await ids();
  auditNow = await audit();
  check('手动重试成功清除错误并去重补齐', sameIds(retriedIds, expectedIds(12000000, 44)) &&
    requestsMatching(auditNow, searchRow('自动搜', 'search-a1')).length === 2,
    { count: retriedIds.length, attempts: requestsMatching(auditNow, searchRow('自动搜', 'search-a1')).length });
  await noLegacyButton('重试成功后');

  await page.locator('.content-scroll:not([hidden])').evaluate(node => { node.scrollTop = 0; });
  await search.fill('自动搜二');
  await search.press('Enter');
  await page.waitForFunction(() => document.querySelector('.catalog-search h1')?.textContent?.includes('自动搜二'));
  await waitCardCount('.catalog-search', 24);
  await wait(250);
  auditNow = await audit();
  check('切换搜索词后重置续页状态且旧结果不混入', sameIds(await ids(), expectedIds(13000000, 24)) &&
    requestsMatching(auditNow, searchRow('自动搜二', '')).length === 1 &&
    requestsMatching(auditNow, searchRow('自动搜二', 'search-b1')).length === 0,
    { query2Initial: requestsMatching(auditNow, searchRow('自动搜二', '')).length });
  await scrollToBottom();
  await waitCardCount('.catalog-search', 44);
  const secondSearchIds = await ids();
  auditNow = await audit();
  check('新搜索词可独立触发自动续页并加载至末页', sameIds(secondSearchIds, expectedIds(13000000, 44)) &&
    requestsMatching(auditNow, searchRow('自动搜二', 'search-b1')).length === 1 &&
    await page.locator('.catalog-search .load-more').count() === 0,
    { count: secondSearchIds.length });

  // 3. Playback round trip: returning to a fully loaded search page must retain
  // the exact component, loaded prefix, scroll position, and issued requests.
  await page.locator('.catalog-search .series-card').nth(25).scrollIntoViewIfNeeded();
  await wait(120);
  const beforePlay = await page.evaluate(() => {
    const pageNode = document.querySelector('.catalog-search');
    const scroller = document.querySelector('.content-scroll:not([hidden])');
    window.__autoloadList = pageNode;
    return { ids: [...pageNode.querySelectorAll('.series-card')].map(node => node.dataset.seriesId), scroll: scroller.scrollTop };
  });
  const requestsBeforePlay = (await audit()).requests.filter(row => row.path === '/catalog/search' && row.q === '自动搜二').length;
  await page.locator('.catalog-search .series-card').nth(25).locator('.series-poster-button').click();
  await expect(page.getByRole('dialog').getByRole('button', { name: '播放第 1 集', exact: true })).toBeVisible();
  await page.getByRole('dialog').getByRole('button', { name: '播放第 1 集', exact: true }).click();
  await expect(page.locator('.playback-page:not([hidden]) .player-page')).toBeVisible({ timeout: 20000 });
  await page.locator('.player-heading').getByRole('button', { name: '返回', exact: true }).click();
  await expect(page.locator('.catalog-search')).toBeVisible();
  await expect(page.locator('.playback-page')).toHaveCount(0);
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  const afterPlay = await page.evaluate(() => ({
    sameNode: window.__autoloadList === document.querySelector('.catalog-search'),
    ids: [...document.querySelectorAll('.catalog-search .series-card')].map(node => node.dataset.seriesId),
    scroll: document.querySelector('.content-scroll:not([hidden])').scrollTop,
  }));
  const requestsAfterPlay = (await audit()).requests.filter(row => row.path === '/catalog/search' && row.q === '自动搜二').length;
  check('播放返回不重建列表、不重载已有作品且保留滚动位置', afterPlay.sameNode &&
    sameIds(afterPlay.ids, beforePlay.ids) && Math.abs(afterPlay.scroll - beforePlay.scroll) <= 1 &&
    requestsAfterPlay === requestsBeforePlay,
    { beforeScroll: beforePlay.scroll, afterScroll: afterPlay.scroll, requestsBefore: requestsBeforePlay, requestsAfter: requestsAfterPlay });

  // 4. Explore: a malformed repeated cursor with no new rows must not auto-loop.
  await page.locator('.top-nav').getByRole('button', { name: '探索片库', exact: true }).click();
  await page.waitForSelector('.catalog-browse');
  await waitCardCount('.catalog-browse', 24);
  await wait(300);
  auditNow = await audit();
  check('探索片库首屏只取一次且未提前续页', requestsMatching(auditNow, row => row.path === '/catalog/browse' && !row.cursor).length === 1 &&
    requestsMatching(auditNow, row => row.path === '/catalog/browse' && row.cursor === 'stuck-cursor').length === 0);
  await noLegacyButton('探索片库');
  await scrollToBottom();
  await until(async () => requestsMatching(await audit(), row => row.path === '/catalog/browse' && row.cursor === 'stuck-cursor').length >= 1,
    7000, 'browse stuck continuation');
  await wait(1100);
  auditNow = await audit();
  check('服务端返回相同游标且无新作品时不会无限循环请求',
    requestsMatching(auditNow, row => row.path === '/catalog/browse' && row.cursor === 'stuck-cursor').length === 1 &&
    sameIds(await ids(), expectedIds(14000000, 24)),
    { attempts: requestsMatching(auditNow, row => row.path === '/catalog/browse' && row.cursor === 'stuck-cursor').length });
  await noLegacyButton('无进展保护后');

  // 5. Ranking board switch: the new board gets a clean auto-load state and its
  // own cursor, without stale rows or responses from the previous board.
  await page.locator('.top-nav').getByRole('button', { name: '排行榜', exact: true }).click();
  await page.waitForSelector('.catalog-rank');
  await waitCardCount('.catalog-rank', 10);
  await wait(250);
  auditNow = await audit();
  const seriesRank = (board, cursor) => row => row.path === '/catalog/rank' && row.genre === 'series' && row.board === board && row.cursor === cursor;
  check('系列榜默认推荐榜首批独立加载', requestsMatching(auditNow, seriesRank('recommend', '')).length === 1 &&
    sameIds(await ids(), expectedIds(15000000, 10)) &&
    requestsMatching(auditNow, seriesRank('recommend', 'rank-rec-1')).length === 0);
  await scrollToBottom();
  await waitCardCount('.catalog-rank', 20);
  check('榜单滚动自动续页且名次连续到二十', sameIds(await ids(), expectedIds(15000000, 20)) &&
    await page.locator('.catalog-rank .rank-number').allTextContents().then(ranks =>
      ranks.length === 20 && ranks.every((rank, index) => rank === String(index + 1).padStart(2, '0'))));
  await noLegacyButton('系列榜');

  await page.locator('.content-scroll:not([hidden])').evaluate(node => { node.scrollTop = 0; });
  await page.getByRole('group', { name: '排行榜类型' }).getByRole('button', { name: '新季榜', exact: true }).click();
  await page.waitForFunction(() => {
    const cards = [...document.querySelectorAll('.catalog-rank .series-card')];
    return cards.length === 10 && cards.every(card => card.dataset.seriesId.startsWith('160000'));
  });
  await wait(250);
  auditNow = await audit();
  check('切换榜单后重置自动续页状态且不混入旧榜作品',
    requestsMatching(auditNow, seriesRank('new', '')).length === 1 &&
    requestsMatching(auditNow, seriesRank('new', 'rank-new-1')).length === 0 &&
    sameIds(await ids(), expectedIds(16000000, 10)),
    { newInitial: requestsMatching(auditNow, seriesRank('new', '')).length });
  await scrollToBottom();
  await waitCardCount('.catalog-rank', 20);
  check('切换后的新榜使用独立游标自动续页', sameIds(await ids(), expectedIds(16000000, 20)) &&
    requestsMatching(await audit(), seriesRank('new', 'rank-new-1')).length === 1);
  await noLegacyButton('新季榜');

  // 6. A longer page that becomes shorter than the viewport after a window
  // resize must still expose a path to the next page even without a scroll event.
  await page.locator('.content-scroll:not([hidden])').evaluate(node => { node.scrollTop = 0; });
  await instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1100, 640));
  await wait(250);
  await search.fill('自动放大');
  await search.press('Enter');
  await page.waitForFunction(() => document.querySelector('.catalog-search h1')?.textContent?.includes('自动放大'));
  await waitCardCount('.catalog-search', 10);
  await wait(300);
  const resizeGeometry = await page.evaluate(() => {
    const node = document.querySelector('.content-scroll:not([hidden])');
    return { top: node.scrollTop, clientHeight: node.clientHeight, scrollHeight: node.scrollHeight,
      distance: node.scrollHeight - node.clientHeight - node.scrollTop };
  });
  auditNow = await audit();
  check('窗口放大前长页不会提前触发续页', resizeGeometry.distance > 120 &&
    requestsMatching(auditNow, searchRow('自动放大', 'resize-p2')).length === 0,
    { geometry: resizeGeometry, requests: requestsMatching(auditNow, searchRow('自动放大', 'resize-p2')).length });
  await instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setContentSize(1800, 2600));
  await waitCardCount('.catalog-search', 20, 12000);
  auditNow = await audit();
  check('加载后窗口放大成短页会自动补齐且不要求用户滚动',
    sameIds(await ids(), expectedIds(19000000, 20)) &&
      requestsMatching(auditNow, searchRow('自动放大', 'resize-p2')).length === 1 &&
      await page.locator('.catalog-search .load-more').count() === 0,
    { count: (await ids()).length, resizeRequests: requestsMatching(auditNow, searchRow('自动放大', 'resize-p2')).length });
  await noLegacyButton('放大补齐后');

  const finalAudit = await audit();
  check('全程无渲染异常、意外 API 或外网请求', errors.length === 0 && finalAudit.unexpected.length === 0 &&
    finalAudit.blockedNetwork === 0, {
      errors, unexpected: finalAudit.unexpected, blockedNetwork: finalAudit.blockedNetwork,
    });
  check('验收窗口隐藏静音', await instance.evaluate(({ BrowserWindow, webContents }) =>
    BrowserWindow.getAllWindows().every(window => !window.isVisible()) &&
    webContents.getAllWebContents().every(contents => contents.isAudioMuted())));
} catch (error) {
  const last = checks.at(-1);
  if (!last || last.ok) checks.push({ name: '执行目录自动续页验收', ok: false, detail: { message: String(error.message).slice(0, 500) } });
  console.error(error.name + ': ' + error.message);
  process.exitCode = 1;
} finally {
  const auditSnapshot = instance ? await instance.evaluate(() => ({
    requests: globalThis.__autoloadQa.requests,
    pending: globalThis.__autoloadHold.length,
    unexpected: globalThis.__autoloadQa.unexpected,
    blockedNetwork: globalThis.__autoloadQa.blockedNetwork,
    calls: globalThis.__autoloadQa.calls,
  })).catch(() => null) : null;
  if (instance) {
    await instance.evaluate(({ app }) => app.quit()).catch(() => {});
    await instance.close().catch(() => {});
  }
  const failed = checks.filter(row => !row.ok);
  if (failed.length) process.exitCode = 1;
  await writeFile(path.join(out, 'result.json'), JSON.stringify({
    ok: checks.length > 0 && failed.length === 0,
    passed: checks.length - failed.length,
    failed: failed.length,
    checks,
    errors,
    audit: auditSnapshot,
    scope: 'production dist renderer; fixture Electron IPC and isolated profile; blocked external network',
  }, null, 2), 'utf8');
}
