/**
 * 红果桌面全页排版和季数回归。参考 1.5.40 截图及 qa-catalog-compact / qa-player-seasons。
 * 流程：隔离 Electron → 注入公开片单形状的本地夹具 → 导航、换榜、收藏、搜剧、切季 → 量布局、存图及断言。
 * 用法：npm run build 后 node tools/qa-page-layout.mjs [--baseline]。依赖仓库 Electron / Playwright；
 * 可选 _work/discovery-qa 公开封面缓存。只读本地测试素材，无网、无账号、无真实媒体播放。
 */
import { quietElectron as electron } from './quiet-electron.mjs';
import { expect } from '@playwright/test';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import path from 'node:path';

const root = process.cwd(), baseline = process.argv.includes('--baseline');
const work = path.join(root, '_work/page-layout'), output = path.join(work, baseline ? 'before' : 'after');
const renderer = path.join(baseline ? path.join(work, 'baseline') : path.join(root, 'dist'), 'index.html');
await mkdir(output, { recursive: true });
const photos = [];
try {
  const cache = path.join(root, '_work/discovery-qa/profile');
  const { entries } = JSON.parse((await readFile(path.join(cache, 'catalog-cache.json'), 'utf8')).replace(/^\uFEFF/, ''));
  for (const row of entries['discover:short_play'].items) {
    const url = new URL(row.cover), asset = /^\/novel-pic\/([0-9a-f]{16,64})(?:~|$)/.exec(url.pathname);
    const key = createHash('sha256').update(asset ? 'asset\n' + asset[1] : url.hostname + '\n' + url.pathname).digest('hex');
    const file = await readFile(path.join(cache, 'cover-cache', key + '.jpg')).catch(() => null);
    if (file) photos.push({ title: row.title, cover: 'data:image/jpeg;base64,' + file.toString('base64') });
    if (photos.length === 18) break;
  }
} catch { /* A clean checkout exercises real product placeholders. */ }

function fixtureApp(profile) {
  const { app, BrowserWindow } = require('electron');
  app.setPath('userData', profile);
  app.whenReady().then(() => {
    const win = new BrowserWindow({ width: 1393, height: 792, show: false, frame: false, useContentSize: true,
      webPreferences: { nodeIntegration: false, contextIsolation: true, sandbox: true, backgroundThrottling: false, offscreen: true } });
    win.webContents.setAudioMuted(true);
    globalThis.layoutWindow = win;
    win.webContents.session.webRequest.onBeforeRequest({ urls: ['http://*/*', 'https://*/*'] }, (_request, done) => done({ cancel: true }));
    win.loadURL('about:blank');
  });
  app.on('window-all-closed', () => app.quit());
}
function fixtureBridge(covers) {
  const state = window.layoutFixture = { unexpected: [], batches: [], overviews: [], refreshes: 0, favorites: 0, theme: 'dark' };
  const series = Array.from({ length: 99 }, (_, i) => ({
    id: String(81000000 + i), title: covers[i % covers.length]?.title || ['小城与她的故事', '风停之后，下一站的约定', '一场迟到的春天'][i % 3] + (i + 1),
    cover: covers[i % covers.length]?.cover || '', intro: '一次偶然的重逢，让熟悉的街巷有了新的故事。那些彼此错过的时光，在下一个路口重新交汇。',
    totalEpisodes: i === 3 ? 0 : i === 6 ? 1000 : i === 7 ? 159 : 60 + i,
    tags: [['漫剧', '更新至第6季', '奇幻'], ['古装', '逆袭'], ['家庭', '第11季上新'], ['剧情', '现代都市']][i % 4],
    actors: ['陆月', '顾云'], score: '8.7', recommendText: (555 - i) + '万热搜', heatText: (4826 - i) + '万热度', likeText: (120 + i) + '.7万次点赞',
    ...(i % 4 === 1 ? { seasonCount: 4 } : {}),
  }));
  series[4].title = '沿着海岸线走到最后一盏灯亮起的地方：和你一起旅行';
  series[5].tags = ['远方的风和一段非常长的作品类型文案', '奇幻'];
  series[7].tags = ['奇幻', '都市'];
  series[8].tags = ['古装', '共十九季'];
  series[9].title = '回到1998'; delete series[9].seasonCount;
  series[11].tags = ['剧情', '都市'];
  series[12].tags = ['奇幻', '古装'];
  series[13].tags = ['现代']; delete series[13].seasonCount;
  const history = series.slice(0, 12).map((item, index) => ({ series: item, uid: 'local', episode: index === 7 ? 159 : 7,
    position: index === 7 ? 90 : 34, duration: 90, watchedAt: Date.now() / 1000 - index * 90 }));
  const library = { history, favorites: series.slice(0, 9), historyTotal: history.length };
  const settings = { theme: 'dark', quality: '1080p', rate: 1, autoplay: false, volume: 0, cacheGB: 4, closeToTray: false,
    bossKey: 'Ctrl+Shift+B', proxyMode: 'direct', contentGender: 'all' };
  const session = { loggedIn: false, uid: '', nickname: '', avatar: '', mobile: '' };
  const family = (sid, count) => Array.from({ length: count }, (_, i) => ({ season: i + 1, series: {
    ...series[0], id: i === 0 ? sid : String(86000000 + i), title: i === 0 ? series[0].title : '远行的日子 第' + (i + 1) + '季',
    tags: ['剧情', '都市'], totalEpisodes: 60 + i,
  }}));
  const groups = [{ type: 'category_dim_theme', name: '题材', items: ['爱情', '成长', '逆袭', '奇幻', '都市', '喜剧', '古装', '家庭', '剧情', '悬疑', '冒险', '科幻', '校园', '热血', '年代', '武侠'].map((name, i) => ({ id: 'cate_' + (i + 1), name })) },
    { type: 'category_dim_role', name: '设定', items: ['青梅竹马', '双向奔赴', '破镜重圆'].map((name, i) => ({ id: 'cate_' + (i + 101), name })) }];
  const noop = () => () => {};
  const copy = value => structuredClone(value);
  window.hongguo = {
    async request(route) {
      const { pathname: url, searchParams: params } = new URL(route, 'https://fixture.invalid');
      if (url === '/account/session') return session;
      if (url === '/health') return { ok: true, version: 'QA', signer: true };
      if (url === '/media/cache') return { bytes: 231485440, entries: 42, limit: 4294967296 };
      if (url === '/catalog/home') return { items: copy(series.slice(0, 28)) };
      if (url === '/catalog/rank') {
        if (params.has('limit')) return { items: copy(series), filters: { groups }, hasMore: false };
        return { items: copy(series.slice(params.get('board') === 'hot' ? 28 : 36, 46)) };
      }
      if (url === '/catalog/filters') return { filters: { groups } };
      if (url === '/catalog/search/suggestions') return { items: copy(series.slice(0, 6)) };
      if (['/catalog/search', '/catalog/browse'].includes(url)) return { items: copy(series.slice(0, 20)), filters: { groups } };
      const match = /^\/catalog\/series\/(\d+)(?:\/(seasons|next-season|enrichment))?$/.exec(url);
      if (match) {
        const sid = match[1], sidIndex = Number(sid) - 81000000;
        if (match[2] === 'seasons') {
          state.overviews.push(sid);
          if (params.get('refresh')) state.refreshes++;
          if (sidIndex === 11) return { seriesId: sid, status: 'ambiguous', complete: true, seasons: [] };
          if (sidIndex === 12) return { seriesId: sid, status: 'found', source: 'official', currentSeason: 1, complete: false, seasons: family(sid, 2) };
          const count = sidIndex === 7 ? 13 : 6 + state.refreshes;
          const members = family('81000000', count);
          if (!members.some(row => row.series.id === sid)) members[0].series.id = sid;
          return { seriesId: sid, status: 'found', source: 'official', complete: true, currentSeason: members.find(row => row.series.id === sid).season, seasons: members };
        }
        if (match[2] === 'next-season') return { seriesId: sid, status: 'none' };
        if (match[2] === 'enrichment') return { cast: [{ name: '陆月', role: '许清', kind: '主演' }], producer: '远景剧场', premiere: '2026-12-18', status: '完结', commentCount: 2481 };
        const item = series[sidIndex] || family('81000000', 8).find(row => row.series.id === sid).series;
        return { series: copy(item), episodes: Array.from({ length: item.totalEpisodes }, (_, i) => ({ index: i + 1, vid: String(84000000 + i), title: '第 ' + (i + 1) + ' 集', duration: 90 })) };
      }
      if (url.startsWith('/media/')) throw new Error('离线布局验收不播放媒体');
      if (url === '/catalog/danmaku' || url === '/catalog/comments') return { items: [], hasMore: false };
      state.unexpected.push(url); throw new Error('未定义的夹具路由');
    },
    async seasonSummaries(ids) {
      state.batches.push(ids);
      await new Promise(resolve => setTimeout(resolve, 45));
      return Object.fromEntries(ids.flatMap(id => {
        const n = Number(id) - 81000000;
        if (n === 9) return [];
        return [[id, n === 11 ? { multiSeason: true } : n === 12 ? { multiSeason: true, seasonIndex: 17 } : n === 7 ? { seasonCount: 13 } : { seasonCount: 1 }]];
      }));
    },
    historyBadges: async rows => Object.fromEntries(rows.flatMap(row => {
      const n = Number(row.id) - 81000000;
      if (![0, 6, 7, 8].includes(n)) return [];
      return [[row.id, { watched: n !== 8, episode: n === 7 ? 159 : 34, totalEpisodes: row.totalEpisodes, finished: n === 7,
        season: 1, watchedSeason: n === 6 ? 0 : n === 8 ? 13 : 2, multiSeason: n !== 6 }]];
    })),
    getLibrary: async () => copy(library), getSettings: async () => copy(settings), getHistory: async () => ({ items: copy(history), total: history.length, nextCursor: null }),
    saveSettings: async patch => { Object.assign(settings, patch); state.theme = settings.theme; return copy(settings); },
    toggleFavorite: async item => { state.favorites++; library.favorites = library.favorites.some(row => row.id === item.id) ? library.favorites.filter(row => row.id !== item.id) : [...library.favorites, item]; return copy(library); },
    syncLibrary: async () => ({ library: copy(library), warnings: [] }), checkUpdate: async () => ({ available: false, version: 'QA' }),
    onUpdate: noop, onLibrary: noop, onSession: noop, onSettings: noop, onShutdown: noop, onVisibility: noop,
    saveProgress: async () => {}, setOnline: async () => {}, window: async () => {}, recordPlaybackDiagnostics: async () => {},
    mediaRequestResult: async () => ({ ok: false, error: { code: 'FIXTURE_NO_MEDIA', message: '离线布局验收不播放媒体' } }),
  };
}

const entry = path.join(output, 'layout.cjs');
await writeFile(entry, '/** Isolated offscreen runner generated by qa-page-layout.mjs. No network or accounts. */\n(' + fixtureApp.toString() + ')(' + JSON.stringify(path.join(output, 'profile')) + ');');
const env = { ...process.env, TEMP: work, TMP: work, HG_TEST_BACKGROUND: '1', HG_TEST_DATA_DIR: path.join(output, 'profile') };
delete env.ELECTRON_RUN_AS_NODE;
let app, page;
const report = { checks: [], views: {}, errors: [], cachedCovers: photos.length, ok: false };
const check = (name, value) => { report.checks.push({ name, ok: !!value }); if (!value) throw new Error(name); };
const wait = async selector => page.locator(selector).first().waitFor({ state: 'visible', timeout: 8000 });
const click = async selector => page.locator(selector).first().click({ timeout: 5000 });
const nav = async name => page.locator('.top-nav').getByRole('button', { name, exact: true }).click({ timeout: 5000 });
const paint = async () => page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve()))));
async function size(w, h) {
  await app.evaluate((_, [w, h]) => globalThis.layoutWindow.setContentSize(w, h), [w, h]);
  await page.waitForFunction(([w, h]) => innerWidth === w && innerHeight === h, [w, h], { timeout: 5000 });
  await paint();
}
async function capture(name) {
  await page.waitForTimeout(260);
  await page.mouse.move(2, 2);
  await paint();
  const v = await page.evaluate(() => {
    const visible = selector => [...document.querySelectorAll(selector)].filter(n => n.getClientRects().length && n.getBoundingClientRect().width > 0);
    const rect = n => n.getBoundingClientRect();
    const overlap = (a, b) => a && b && Math.min(rect(a).right, rect(b).right) - Math.max(rect(a).left, rect(b).left) > 1 && Math.min(rect(a).bottom, rect(b).bottom) - Math.max(rect(a).top, rect(b).top) > 1;
    const cards = visible('.series-grid .series-card');
    const first = cards[0], stats = first ? [...first.querySelectorAll('.series-stat')] : [];
    const collisions = visible('.series-card').filter(c => overlap(c.querySelector('.series-title'), c.querySelector('.card-favorite')) || overlap(c.querySelector('.rank-number'), c.querySelector('.card-seasons-watched')) || overlap(c.querySelector('.card-watch-state'), c.querySelector('.card-watch-progress')));
    const overflow = visible('.app-header,.content-scroll,.catalog-page,.library-page,.detail-hero,.player-page,.history-card,.dialog,.app-main,.settings-page,.account-page,.series-info,.series-stats,.series-meta,.category-options,.season-overview,.search-suggestions,.discovery-hot-copy,.feature-main .hero-tags,.player-heading').filter(n => n.scrollWidth > n.clientWidth + 2);
    const clipped = visible('.season-count,.card-watch-progress,.series-stat-value').filter(n => n.scrollWidth > n.clientWidth + 1 || n.scrollHeight > n.clientHeight + 1);
    const count = visible('.season-count').length;
    return { width: innerWidth, height: innerHeight, overflow: [...new Set(overflow.map(n => n.className))], collisions: collisions.length, clipped: [...new Set(clipped.map(n => n.className))], count,
      ...(first ? { cols: cards.filter(n => Math.abs(rect(n).top - rect(first).top) < 1).length, firstTop: Math.round(rect(first).top), cardHeight: Math.round(rect(first).height), cardWidth: Math.round(rect(first).width),
        statRows: new Set(stats.map(n => Math.round(rect(n).top))).size } : {}) };
  });
  report.views[name] = v;
  console.log(name, JSON.stringify(v));
  await page.screenshot({ path: path.join(output, name + '.png'), animations: 'disabled', timeout: 8000 });
}
try {
  app = await electron.launch({ args: [entry], cwd: root, env, timeout: 40000 });
  page = await app.firstWindow();
  page.setDefaultTimeout(6000);
  page.on('pageerror', e => report.errors.push(e.name + ': ' + e.message.slice(0, 120)));
  await page.addInitScript(fixtureBridge, photos);
  await page.goto(new URL('file:///' + renderer.replaceAll('\\', '/')).href);
  await page.evaluate(() => localStorage.clear());
  await page.reload();
  await wait('.discovery-hot-card');
  await capture('discover');
  if (!baseline) check('发现页接着看条不显示季数', await page.locator('.discovery-continue .season-count, .discovery-continue .season-probe').count() === 0);
  await page.locator('.discovery-topics').scrollIntoViewIfNeeded();
  await capture('discover-more');
  await nav('为你推荐'); await wait('.feature-main'); await capture('recommend');
  if (!baseline) check('推荐页接着看条不显示季数', await page.locator('.continue-section .season-count, .continue-section .season-probe').count() === 0);
  await nav('排行榜'); await wait('.catalog-rank .series-card');
  await page.getByRole('tab', { name: '漫剧', exact: true }).click();
  await page.getByRole('button', { name: '热搜榜', exact: true }).click();
  await wait('.catalog-rank .series-stats'); await capture('rank');
  if (!baseline) {
    const first = page.locator('.catalog-rank .series-card').first();
    await expect(first.locator('.season-count')).toHaveText('共6季');
    await expect(first.locator('.season-count')).not.toHaveAttribute('title', '更新至第6季');
    await expect(first.locator('.card-seasons-watched')).toHaveText('看到第2季');
    await expect(first.locator('.series-meta')).toContainText('奇幻');
    check('季数与观看进度分别呈现，榜单名次保留', await first.locator('.rank-number').innerText() === '01');
    check('季数核实请求按卡片去重且数量受视口限制', await page.evaluate(() => {
      const ids = layoutFixture.overviews;
      return ids.length > 0 && new Set(ids).size === ids.length && ids.length <= 24;
    }));
    await click('.catalog-rank .card-favorite');
    await expect(first.locator('.card-favorite')).not.toHaveClass(/saved/);
    await click('.catalog-rank .card-favorite');
    await expect(first.locator('.card-favorite')).toHaveClass(/saved/);
    check('收藏双向切换确实写入隔离片库', await page.evaluate(() => layoutFixture.favorites === 2));
  }
  await size(940, 640); await capture('rank-small');
  await click('.catalog-rank .series-title'); await wait('.detail-hero'); await capture('detail-small');
  await wait('.dialog .season-overview-card');
  if (!baseline) {
    await expect(page.locator('.detail-meta .season-count')).toHaveText('共6季');
    await click('.season-overview-refresh');
    await expect(page.locator('.detail-meta .season-count')).toHaveText('共7季');
    check('刷新后详情与下方季卡片一致', await page.locator('.season-overview-card').count() === 7);
  }
  await page.locator('.dialog .season-overview').scrollIntoViewIfNeeded(); await capture('seasons-small');
  await page.locator('.dialog .season-overview-card').nth(1).click();
  await expect(page.locator('.detail-hero h2')).toContainText('第2季');
  await page.keyboard.press('Escape');
  await wait('.catalog-rank .series-card');
  if (!baseline) await expect(page.locator('.catalog-rank .series-card').first().locator('.season-count')).toHaveText('共7季');
  await nav('探索片库'); await wait('.category-shelf'); await capture('browse-small');
  await click('.category-options button:not(.active)'); await wait('.category-summary button');
  await size(1440, 960); await capture('browse');
  await click('.header-shortcut[aria-label="我的收藏"]'); await wait('.favorites-page .series-card'); await capture('favorites');
  await click('.header-shortcut[aria-label="观看历史"]'); await wait('.history-card'); await capture('history');
  await click('.my-library-button'); await wait('.drawer-history'); await capture('drawer');
  if (!baseline) check('抽屉接着看列表不显示季数', await page.locator('.drawer-history .season-count, .drawer-history .season-probe').count() === 0);
  await page.keyboard.press('Escape');
  const search = page.getByRole('combobox', { name: '搜索剧名、演员或关键词' });
  await search.fill('远方'); await wait('.search-suggestion'); await capture('suggestions');
  await click('.search-suggestions-all'); await wait('.catalog-search .series-card'); await capture('search');
  await click('.catalog-search .series-title'); await wait('.dialog .season-overview-card'); await capture('detail');
  await click('.detail-actions .primary'); await wait('.player-heading'); await capture('player');
  if (!baseline) {
    await expect(page.locator('.player-heading .season-count')).toHaveText('第1季');
    check('播放器控制栏有上一集箭头', await page.locator('.player-controls').getByRole('button', { name: '上一集', exact: true }).count() === 1);
    check('播放器控制栏上一集箭头可用', await page.locator('.player-controls').getByRole('button', { name: '上一集', exact: true }).isEnabled());
  }
  await nav('发现'); await wait('.playback-resume-bar'); await capture('resume');
  await click('.playback-resume-bar .icon-button');
  await click('.header-account'); await wait('.login-form'); await capture('account');
  await size(940, 640); await capture('account-small');
  await click('.header-settings'); await wait('.settings-section'); await capture('settings-small');
  await page.locator('.theme-option').filter({ hasText: '浅色' }).first().click();
  await page.waitForFunction(() => document.documentElement.dataset.theme === 'light');
  await size(1440, 960); await capture('settings-light');
  await nav('排行榜'); await wait('.catalog-rank .series-card'); await capture('rank-light');
  await size(1920, 1080); await capture('rank-wide');
  await size(940, 640); await nav('发现'); await wait('.discovery-hot-card'); await capture('discover-small');
  const state = await page.evaluate(() => layoutFixture);
  report.summary = { unexpected: state.unexpected, batches: state.batches.map(v => v.length), overviewCount: state.overviews.length };
  if (!baseline) {
    check('全部页面无横向溢出或控件遮挡', Object.values(report.views).every(v => !v.overflow.length && !v.collisions && !v.clipped.length));
    check('按需批量补齐，单批最多20部且去重', state.batches.length > 0 && state.batches.every(ids => ids.length > 0 && ids.length <= 20 && new Set(ids).size === ids.length));
    check('各内容入口显示季数', ['discover','discover-more','recommend','rank','browse','favorites','history','suggestions','search','detail','player','resume'].every(name => report.views[name].count > 0));
    check('1393px 榜单首卡统计严格单行', report.views.rank.statRows === 1);
    check('没有异常请求', !state.unexpected.length);
  }
  check('无渲染错误', !report.errors.length);
  check('窗口后台、静音', await app.evaluate(() => !globalThis.layoutWindow.isVisible() && globalThis.layoutWindow.webContents.isAudioMuted()));
  report.ok = true;
} finally {
  await writeFile(path.join(output, 'report.json'), JSON.stringify(report, null, 2));
  await app?.close();
}
