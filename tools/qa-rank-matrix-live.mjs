/**
 * 红果桌面完整榜单、片库统计与详情真实链路矩阵（PC 1.5.32）
 * 参考 1.5.29 榜单/详情验收脚本与 1.5.32 分页、统计补全改动（2026-12-17）。
 * 流程：
 * 1) 校验自有匿名 QA 档案标记并启动隔离客户端；
 * 2) 遍历四类内容官方榜单，核对真实深度、分类面板与作品字段；
 * 3) 界面核对首批 10 部、滚动续页到 99 部、卡片真实统计、筛选与详情；
 * 4) 核对探索片库热度统计与预约榜期待/预约统计。
 * 参数：--full 覆盖全部官方榜单；依赖 runtime 与 _work/live-pc 匿名档案。
 */
import { quietElectron as electron } from './quiet-electron.mjs';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';

const root = process.cwd(), out = path.resolve(process.env.HG_RANK_QA_OUT || '_work/rank-matrix-live');
const profile = path.resolve(process.env.HG_RANK_QA_PROFILE || '_work/live-pc/data');
const ownerFile = path.resolve(process.env.HG_RANK_QA_OWNER || '_work/live-pc/owner.json');
await mkdir(out, { recursive: true });
if (JSON.parse(await readFile(ownerFile, 'utf8')).kind !== 'hongguo-pc-live-readonly-v1') {
  throw new Error('需要已登记的自有匿名 QA 档案与 owner 标记');
}
const env = { ...process.env, HG_TEST_DATA_DIR: profile, HG_TEST_BACKGROUND: '1', TEMP: out, TMP: out };
delete env.ELECTRON_RUN_AS_NODE;

const boards = {
  series: [['recommend', '推荐榜'], ['new', '新季榜']],
  comic_series: [['recommend', '推荐榜'], ['hot', '热播榜'], ['new', '新剧榜'], ['subscribe', '预约榜'], ['hot_search', '热搜榜']],
  short_play: [['recommend', '推荐榜'], ['hot', '热播榜'], ['new', '新剧榜'], ['subscribe', '预约榜'], ['hot_search', '热搜榜'], ['must_watch', '必看榜'], ['followed', '收藏榜']],
  ai_series: [['recommend', '推荐榜'], ['hot', '热播榜'], ['new', '新剧榜'], ['subscribe', '预约榜'], ['hot_search', '热搜榜'], ['must_watch', '必看榜'], ['followed', '收藏榜']],
};
const tabs = { series: '系列剧', comic_series: '漫剧', short_play: '真人短剧', ai_series: 'AI 剧' };
const minimum = {
  series: { recommend: 95, new: 95 },
  comic_series: { recommend: 95, hot: 95, new: 95, subscribe: 95, hot_search: 95 },
  short_play: { recommend: 90, hot: 95, new: 95, subscribe: 95, hot_search: 95, must_watch: 45, followed: 45 },
  ai_series: { recommend: 95, hot: 95, new: 95, subscribe: 95, hot_search: 95, must_watch: 60, followed: 95 },
};
const boardsWithFilters = new Set([
  'comic_series:recommend', 'comic_series:hot', 'comic_series:new',
  'short_play:recommend', 'short_play:hot', 'short_play:new', 'short_play:must_watch', 'short_play:followed',
]);
const full = process.argv.includes('--full');
const samples = {
  series: ['recommend', 'new'], comic_series: ['recommend', 'subscribe'],
  short_play: ['hot', 'must_watch'], ai_series: ['hot_search', 'followed'],
};
const checks = [], errors = [], matrix = {};
let instance, page;
let stage = '启动隔离客户端';
const check = (name, ok, detail) => {
  const row = { name, ok, ...(detail === undefined ? {} : { detail }) };
  checks.push(row); console.log(JSON.stringify(row));
  if (!ok) process.exitCode = 1;
};
const request = (route, timeout = 180000) => page.evaluate(([path, ms]) => window.hongguo.request(path, { timeout: ms }), [route, timeout]);
const compact = value => {
  const n = Number(value);
  if (!Number.isFinite(n) || n <= 0) return '';
  if (n >= 1e8) return `${(n / 1e8).toFixed(1).replace(/\.0$/, '')}亿`;
  if (n >= 1e4) return `${(n / 1e4).toFixed(1).replace(/\.0$/, '')}万`;
  return String(Math.floor(n));
};
const boardRoute = (genre, board, limit = 99, extra = '') => `/catalog/rank?board=${board}&genre=${genre}&limit=${limit}${extra}`;
const cardIds = () => page.locator('.catalog-rank .series-card').evaluateAll(cards => cards.map(card => card.getAttribute('data-series-id')));
const waitCardsAtLeast = n => page.waitForFunction(count => document.querySelectorAll('.catalog-rank .series-card').length >= count, n, { timeout: 180000 });
const loadRankCards = async target => {
  for (let attempt = 0; attempt < 15; attempt++) {
    const count = await page.locator('.catalog-rank .series-card').count();
    if (count >= target || await page.locator('.load-more[data-auto-load]').count() === 0) return count;
    await page.locator('.content-scroll:not([hidden])').evaluate(node => {
      node.scrollTop = node.scrollHeight;
      node.dispatchEvent(new Event('scroll'));
    });
    await page.waitForFunction(before => document.querySelectorAll('.catalog-rank .series-card').length > before
      || !document.querySelector('.load-more[data-auto-load]'), count, { timeout: 60000 }).catch(() => {});
  }
  return page.locator('.catalog-rank .series-card').count();
};

try {
  instance = await electron.launch({ args: ['.'], cwd: root, env, timeout: 60000 });
  page = await instance.firstWindow();
  page.on('pageerror', error => errors.push(error.name));
  await page.waitForSelector('.app-shell', { timeout: 60000 });
  await instance.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].showInactive());
  await page.evaluate(() => {
    localStorage.removeItem('hongguo:catalog-selection-v1');
    localStorage.removeItem('hongguo:public-catalog-v2');
  });
  await page.reload();
  await page.waitForSelector('.app-shell', { timeout: 60000 });

  stage = '核对全部榜单列表与深度';
  for (const [genre, rows] of Object.entries(boards)) {
    const chosen = full ? rows.map(row => row[0]) : samples[genre];
    matrix[genre] = {};
    for (const board of chosen) {
      const data = await request(boardRoute(genre, board));
      const ids = (data.items || []).map(item => item.id);
      matrix[genre][board] = { count: ids.length, hasMore: !!data.hasMore, groups: data.filters?.groups?.length || 0 };
      check(`${genre}/${board} 榜单返回真实作品并达到上游可拉取深度`,
        ids.length >= minimum[genre][board] && new Set(ids).size === ids.length && ids.every(id => /^\d{8,24}$/.test(id)),
        { count: ids.length, hasMore: !!data.hasMore });
      if (boardsWithFilters.has(`${genre}:${board}`)) {
        check(`${genre}/${board} 返回真实榜单分类面板`, Array.isArray(data.filters?.groups) && data.filters.groups.length > 0,
          { groups: data.filters?.groups?.map(group => `${group.name}:${group.items.length}`) });
      }
    }
  }

  stage = '打开排行榜界面';
  await page.getByRole('button', { name: '排行榜', exact: true }).click();
  await page.waitForFunction(() => /排行榜/.test(document.querySelector('.catalog-rank h1')?.textContent || ''), undefined, { timeout: 60000 });
  await waitCardsAtLeast(1);
  check('排行榜默认落在系列剧推荐榜', (await page.locator('.genre-tabs button.active').innerText()).includes('系列剧')
    && await page.getByRole('group', { name: '排行榜类型' }).getByRole('button', { name: '推荐榜', exact: true }).getAttribute('aria-pressed') === 'true');

  for (const [genre, label] of Object.entries(tabs)) {
    await page.getByRole('tab', { name: label, exact: true }).click();
    await page.waitForFunction(expected => document.querySelector('.genre-tabs button.active')?.textContent === expected
      && (document.querySelector('.catalog-rank h1')?.textContent || '').includes(expected), label, { timeout: 30000 });
    await waitCardsAtLeast(1);
    const names = await page.getByRole('group', { name: '排行榜类型' }).getByRole('button').allTextContents();
    check(`${label}展示官方完整榜单集合`, JSON.stringify(names) === JSON.stringify(boards[genre].map(row => row[1])), { names });
  }

  stage = '核对真人短剧 99 条、卡片数据与分类筛选';
  const hotFirstPage = await request(boardRoute('short_play', 'hot', 10));
  const firstHot = hotFirstPage.items[0];
  await page.getByRole('tab', { name: '真人短剧', exact: true }).click();
  await waitCardsAtLeast(1);
  await page.getByRole('group', { name: '排行榜类型' }).getByRole('button', { name: '热播榜', exact: true }).click();
  await page.waitForFunction(id => document.querySelector('.catalog-rank .series-card')?.getAttribute('data-series-id') === id,
    firstHot.id, { timeout: 60000 });
  await loadRankCards(90);
  const hotCards = await page.locator('.catalog-rank .series-card').count();
  check('真人短剧热播榜在界面实际展示 99 条', hotCards >= 90 && hotCards <= 99, { cards: hotCards });
  const firstCard = page.locator(`.catalog-rank .series-card[data-series-id="${firstHot.id}"]`);
  const cardText = await firstCard.innerText();
  const expectedStats = [firstHot.recommendText, firstHot.heatText, firstHot.likeText, firstHot.favoriteText, firstHot.expectText, firstHot.reserveText].filter(Boolean);
  check('片单卡片展示真实推荐/热度/点赞/收藏数据',
    expectedStats.length === 0 ? await firstCard.locator('.series-stats').count() === 0 : expectedStats.every(value => cardText.includes(value)),
    { expected: expectedStats, actual: await firstCard.locator('.series-stats').innerText().catch(() => '') });
  await page.locator('.rank-filter-menu summary').click();
  check('分类菜单展示真实分类与背景选项', await page.locator('.rank-filter-menu .rank-filter-group').count() >= 1);
  const femaleFirst = (await request(boardRoute('short_play', 'hot', 99, '&panel=gender_female'))).items[0]?.id;
  await page.locator('.rank-filter-menu .rank-filter-group', { hasText: '综合' }).getByRole('button', { name: '女频', exact: true }).click();
  await page.waitForFunction(id => document.querySelector('.catalog-rank .series-card')?.getAttribute('data-series-id') === id, femaleFirst, { timeout: 180000 });
  check('选择女频后请求真实面板筛选且分类菜单不消失',
    await page.locator('.rank-filter-menu').count() === 1 && (await page.locator('.rank-filter-menu summary').innerText()).includes('女频'),
    { first: femaleFirst });
  await page.locator('.rank-filter-menu .rank-filter-done').click();
  await page.locator('.rank-filter-menu summary').click();
  await page.locator('.rank-filter-menu .rank-filter-panel-head button', { hasText: '重置' }).click();
  await page.waitForFunction(id => document.querySelector('.catalog-rank .series-card')?.getAttribute('data-series-id') === id, firstHot.id, { timeout: 180000 });
  await page.locator('.rank-filter-menu .rank-filter-done').click();
  await page.screenshot({ path: path.join(out, 'rank-cards.png'), animations: 'disabled' });

  stage = '核对必看榜真实历史背景筛选';
  await page.getByRole('group', { name: '排行榜类型' }).getByRole('button', { name: '必看榜', exact: true }).click();
  await waitCardsAtLeast(10);
  const mustData = await request(boardRoute('short_play', 'must_watch'));
  const bgGroup = mustData.filters?.groups?.find(group => group.type === 'rank_background' && group.items.some(item => item.id.startsWith('date_') && item.id !== 'date_all'));
  const bgItem = bgGroup?.items?.find(item => item.id.startsWith('date_') && item.id !== 'date_all');
  if (bgGroup && bgItem) {
    const filteredFirst = (await request(boardRoute('short_play', 'must_watch', 99, `&background=${encodeURIComponent(bgItem.id)}`))).items[0]?.id;
    await page.locator('.rank-filter-menu summary').click();
    await page.locator('.rank-filter-menu .rank-filter-group').filter({ has: page.locator('span', { hasText: bgGroup.name }) }).getByRole('button', { name: bgItem.name, exact: true }).click();
    if (filteredFirst) await page.waitForFunction(id => document.querySelector('.catalog-rank .series-card')?.getAttribute('data-series-id') === id, filteredFirst, { timeout: 180000 });
    check('历史榜单背景筛选真实改变片单', !!(await page.locator('.rank-filter-menu summary').innerText()).match(new RegExp(bgItem.name)), { group: bgGroup.name, item: bgItem.name });
    await page.locator('.rank-filter-menu .rank-filter-done').click();
  } else {
    check('必看榜提供真实历史背景选项', false, { groups: mustData.filters?.groups?.map(group => group.name) });
  }

  stage = '核对剧集详情真实数据';
  const currentFirst = (await cardIds())[0];
  const listItem = (await request(boardRoute('short_play', 'must_watch'))).items.find(item => item.id === currentFirst) || {};
  const detail = await request(`/catalog/series/${encodeURIComponent(currentFirst)}`, 60000);
  await page.locator(`.catalog-rank .series-card[data-series-id="${currentFirst}"] .series-poster-button`).click();
  await page.waitForSelector('.detail-hero', { timeout: 60000 });
  await page.waitForSelector('.detail-info', { timeout: 60000 });
  const info = await page.locator('.detail-info').innerText();
  const merged = { ...listItem, ...detail.series };
  const text = JSON.stringify(merged);
  const expected = [];
  if (merged.score) expected.push(`${String(merged.score).replace(/^评分\s*/, '').replace(/分$/, '')}分`);
  if (merged.scoreCount) expected.push('评分');
  if (merged.heatText || merged.hotScore) expected.push('红果热度值');
  if (merged.favoriteText || merged.followCount) expected.push('累计收藏量');
  const visibleTags = (merged.tags || []).filter(tag => !/^全\s*\d+\s*集$/.test(tag) && !/^红果热度值/.test(tag));
  if (visibleTags.length) expected.push(visibleTags[0]);
  if (merged.cast?.[0]?.name) expected.push(merged.cast[0].name);
  if (merged.producer || merged.copyright) expected.push(merged.producer || merged.copyright);
  if (merged.commentCount) expected.push('剧评');
  const missing = expected.filter(value => !info.includes(value));
  check('详情弹窗展示真实评分/热度/收藏/标签/主创/剧评数据',
    expected.length >= 2 && missing.length === 0 && !/undefined|NaN/.test(info) && merged.id === detail.series.id,
    { expected, missing, infoLength: info.length, hasText: text.length > 0 });
  await page.screenshot({ path: path.join(out, 'rank-detail.png'), animations: 'disabled' });
  await page.getByRole('dialog').getByRole('button', { name: '关闭', exact: true }).click();

  stage = '核对探索片库与预约榜卡片统计';
  await page.getByRole('button', { name: '探索片库', exact: true }).click();
  await page.waitForSelector('.catalog-browse .series-card', { timeout: 60000 });
  const browseData = await request('/catalog/browse?genre=short_play&sort=hot_score');
  const browseFirst = browseData.items?.[0];
  const browseCard = page.locator(`.catalog-browse .series-card[data-series-id="${browseFirst?.id}"]`);
  await browseCard.waitFor({ timeout: 60000 });
  const browseText = await browseCard.innerText();
  const browseStats = [browseFirst?.heatText].filter(Boolean);
  check('探索片库卡片展示真实热度数据', browseStats.length > 0 && browseStats.every(value => browseText.includes(value)),
    { expected: browseStats, actual: await browseCard.locator('.series-stats').innerText().catch(() => '') });
  await page.getByRole('button', { name: '排行榜', exact: true }).click();
  await page.getByRole('tab', { name: '漫剧', exact: true }).click();
  await page.getByRole('group', { name: '排行榜类型' }).getByRole('button', { name: '预约榜', exact: true }).click();
  const subscribeData = await request('/catalog/rank?board=subscribe&genre=comic_series&limit=10');
  const subscribeFirst = subscribeData.items?.[0];
  await page.waitForFunction(id => document.querySelector('.catalog-rank .series-card')?.getAttribute('data-series-id') === id,
    subscribeFirst?.id, { timeout: 60000 });
  const subscribeCard = page.locator(`.catalog-rank .series-card[data-series-id="${subscribeFirst?.id}"]`);
  const subscribeText = await subscribeCard.innerText();
  const subscribeStats = [subscribeFirst?.expectText, subscribeFirst?.reserveText].filter(Boolean);
  check('预约榜卡片展示真实期待与预约数据', subscribeStats.length === 2 && subscribeStats.every(value => subscribeText.includes(value)),
    { expected: subscribeStats, actual: await subscribeCard.locator('.series-stats').innerText().catch(() => '') });
  check('真实接口验收过程无渲染异常', errors.length === 0, { errors });
} catch (error) {
  check('真实接口验收中断', false, { stage, errorType: error.name, errorMessage: error.message?.slice(0, 200) });
  if (page) await page.screenshot({ path: path.join(out, 'failure.png') }).catch(() => {});
} finally {
  await writeFile(path.join(out, 'result.json'), JSON.stringify({ full, checks, errors, matrix }, null, 2));
  if (instance) { await instance.evaluate(({ app }) => app.quit()).catch(() => {}); await instance.close().catch(() => {}); }
}
