// Real Electron UI + IPC fixture QA for the global content-gender preference.
// Uses an isolated profile whose device identity is already committed so the
// product service starts without allocating a new upstream device identity.
import {quietElectron as electron} from './quiet-electron.mjs';
import {createHash} from 'node:crypto';
import {mkdir, readFile, rm, writeFile} from 'node:fs/promises';
import path from 'node:path';

const root = process.cwd();
const out = path.resolve(process.env.HG_QA_OUT || path.join(root, '_work', 'content-gender-qa'));
if (out === root || !out.startsWith(root + path.sep)) throw new Error('QA 输出目录必须位于当前工程内');
const data = path.join(out, 'data');
const libraryFile = path.join(data, 'library.json');
const identityFile = path.join(data, 'desktop-device.json');
const identityBackup = identityFile + '.bak';
await rm(out, {recursive: true, force: true});
await mkdir(data, {recursive: true});

const checks = [];
const runtimeErrors = [];
const screenshots = {};
function check(name, ok, detail = {}) {
  const row = {name, ok: !!ok, ...detail};
  checks.push(row);
  console.log(JSON.stringify(row));
  if (!ok) throw new Error(name);
}
const urlOf = row => new URL(row.route, 'http://local');
const summarizeRoute = row => {
  const url = urlOf(row);
  return {
    method: row.method,
    path: url.pathname,
    gender: url.searchParams.get('gender'),
    mode: url.searchParams.get('mode'),
    genre: url.searchParams.get('genre'),
    board: url.searchParams.get('board'),
    theme: url.searchParams.get('theme'),
  };
};

function sorted(value) {
  if (Array.isArray(value)) return value.map(sorted);
  if (!value || typeof value !== 'object') return value;
  return Object.fromEntries(Object.keys(value).sort().map(key => [key, sorted(value[key])]));
}
function sha256(text) {
  return createHash('sha256').update(text, 'utf8').digest('hex');
}

// Seed an old schema-2 profile: settings intentionally omit contentGender.
const legacySettings = {
  theme: 'dark', quality: '720p', rate: 1.25, autoplay: true, volume: .35,
  cacheGB: 4, closeToTray: true, bossKey: 'Control+Alt+Shift+F9', proxyMode: 'direct',
};
const retainedSeries = {
  id: '1234567890123456789',
  title: '保留收藏剧',
  cover: '',
  intro: '旧配置兼容回归',
  totalEpisodes: 8,
  tags: ['保留'],
  actors: [],
};
await writeFile(libraryFile, JSON.stringify({
  schema: 2,
  settings: legacySettings,
  libraries: {local: {history: [], favorites: [retainedSeries]}},
  outbox: {},
}), 'utf8');

const installationId = '11111111-1111-4111-8111-111111111111';
const cdid = '22222222-2222-4222-8222-222222222222';
const reqId = '33333333-3333-4333-8333-333333333333';
const identityRecord = {
  device_id: '7712345678901234567',
  iid: '7812345678901234567',
  cdid,
  registered: true,
  source: 'independent',
  protocol_profile: {},
  normal_session_id: '44444444-4444-4444-8444-444444444444#1',
  cold_start_session_id: '55555555-5555-4555-8555-555555555555',
  identity_state: {
    schema_version: 1,
    registry_revision: 2,
    generation: 2,
    phase: 'committed',
    session_validation_required: false,
    legacy_present: false,
    registration_attempts: 1,
    registration_profile: {},
    seed: {installation_id: installationId, cdid, req_id: reqId},
    registration_validated: true,
    session_validated: false,
    committed_at: 1797000000,
  },
};
const identityPayload = JSON.stringify({
  ...identityRecord,
  identity_integrity: sha256(JSON.stringify(sorted(identityRecord))),
}, null, 2) + '\n';
await writeFile(identityFile, identityPayload, 'utf8');
await writeFile(identityBackup, identityPayload, 'utf8');
const seededIdentityHash = sha256(identityPayload);

const fixture = {version: JSON.parse(await readFile(path.join(root, 'package.json'), 'utf8')).version};
async function installFixture(instance) {
  await instance.evaluate(({ipcMain, BrowserWindow}, input) => {
    const state = {requests: [], version: input.version};
    globalThis.__contentGenderQA = state;
    const filters = {
      themes: ['动作', '爱情'],
      themeOptions: [{id: 'cate_5000', name: '动作'}, {id: 'cate_5001', name: '爱情'}],
      groups: [
        {type: 'category_dim_theme', name: '题材', items: [{id: 'cate_5000', name: '动作'}, {id: 'cate_5001', name: '爱情'}]},
        {type: 'gender', name: '受众', items: [{id: '1', name: '男频'}, {id: '0', name: '女频'}]},
      ],
    };
    const makeSeries = title => {
      let hash = 17;
      for (const char of title) hash = ((hash * 31) + char.codePointAt(0)) >>> 0;
      return {
        id: String(8000000000000000000n + BigInt(hash)),
        title,
        cover: '',
        intro: '内容偏好回归片单',
        totalEpisodes: 12,
        tags: ['回归'],
        actors: [],
      };
    };
    const responseFor = url => {
      const gender = url.searchParams.get('gender') || '';
      const label = gender === '1' ? '男频' : gender === '0' ? '女频' : '全部';
      if (url.pathname === '/account/session') return {loggedIn: false, uid: '', nickname: '', avatar: '', mobile: ''};
      if (url.pathname === '/account/favorites') return {items: []};
      if (url.pathname === '/account/history') return {items: [], total: 0, nextCursor: null};
      if (url.pathname === '/catalog/filters') return {items: [], filters};
      if (url.pathname === '/catalog/home') {
        const mode = url.searchParams.get('mode') === 'recommend' ? '推荐' : '发现';
        return {items: [makeSeries(`${label}${mode}剧`)], hasMore: false, cursor: ''};
      }
      if (url.pathname === '/catalog/rank') {
        const genre = url.searchParams.get('genre');
        const title = genre === 'series' ? '系列榜单剧' : `${label}榜单剧`;
        return {items: [makeSeries(title)], hasMore: false, cursor: ''};
      }
      if (url.pathname === '/catalog/browse') {
        const theme = url.searchParams.get('theme');
        const themeName = theme === 'cate_5000' ? '动作' : theme === 'cate_5001' ? '爱情' : '';
        return {items: [makeSeries(`${label}${themeName}片库剧`)], filters, hasMore: false, cursor: ''};
      }
      if (url.pathname === '/catalog/search') return {items: [makeSeries('搜索剧')], hasMore: false, cursor: ''};
      if (url.pathname === '/catalog/search/suggestions') return {items: [], suggestions: []};
      if (url.pathname === '/health') return {ok: true, signer: true, version: state.version};
      if (url.pathname === '/media/cache') return {bytes: 0, limit: 4 * 1024 ** 3, entries: 0, active: 0};
      if (url.pathname === '/media/cache/settings') return {};
      throw new Error('未预期的回归请求 ' + url.pathname);
    };
    ipcMain.removeHandler('api:request');
    ipcMain.handle('api:request', (event, route, options = {}) => {
      if (!event.sender || !BrowserWindow.fromWebContents(event.sender)) throw new Error('无效请求来源');
      const url = new URL(route, 'http://local');
      const row = {at: Date.now(), route, method: String(options.method || 'GET').toUpperCase()};
      state.requests.push(row);
      return responseFor(url);
    });
    ipcMain.removeHandler('media:request');
    ipcMain.handle('media:request', (_event, route, options = {}) => ({
      ok: false,
      error: {kind: 'service', code: 'QA_NOT_PLAYBACK', message: '内容偏好验收不播放媒体', status: 503, retryable: false},
    }));
  }, fixture);
}

async function routes(instance) {
  return instance.evaluate(() => globalThis.__contentGenderQA?.requests || []);
}
async function waitRoute(instance, page, predicate, after = 0, timeout = 12000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    const rows = await routes(instance);
    const found = rows.slice(after).find(row => predicate(urlOf(row), row));
    if (found) return found;
    await page.waitForTimeout(60);
  }
  const seen = (await routes(instance)).slice(after).map(summarizeRoute);
  throw new Error('等待请求超时: ' + JSON.stringify(seen));
}
async function launch(initial = false) {
  const instance = await electron.launch({
    args: ['.'],
    cwd: root,
    env: {
      ...process.env,
      HG_TEST_DATA_DIR: data,
      HG_TEST_BACKGROUND: '1',
      TEMP: out,
      TMP: out,
    },
    timeout: 60000,
  });
  try {
    const page = await instance.firstWindow();
    await instance.evaluate(({BrowserWindow}) => {
      const window = BrowserWindow.getAllWindows()[0];
      window?.setBounds({x: 0, y: 0, width: 1280, height: 900});
    });
    await page.waitForSelector('.app-shell', {timeout: 30000});
    await installFixture(instance);
    page.on('pageerror', error => runtimeErrors.push('pageerror: ' + error.message));
    page.on('console', message => {
      if (message.type() === 'error') runtimeErrors.push('console: ' + message.text().slice(0, 300));
    });
    if (initial) {
      await page.evaluate(() => {
        localStorage.removeItem('hongguo:public-catalog-v2');
        localStorage.removeItem('hongguo:catalog-selection-v1');
      });
    }
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.waitForSelector('.app-shell', {timeout: 30000});
    return {instance, page};
  } catch (error) {
    await closeApp(instance);
    throw error;
  }
}
async function closeApp(instance) {
  if (!instance) return;
  await instance.evaluate(({app}) => app.quit()).catch(() => {});
  await instance.close().catch(() => {});
}
async function readLibrary() {
  return JSON.parse(await readFile(libraryFile, 'utf8'));
}
async function waitStoredGender(page, expected) {
  const deadline = Date.now() + 5000;
  while (Date.now() < deadline) {
    const [live, file] = await Promise.all([
      page.evaluate(() => window.hongguo.getSettings()),
      readLibrary().catch(() => null),
    ]);
    if (live?.contentGender === expected && file?.settings?.contentGender === expected) return {live, file};
    await page.waitForTimeout(80);
  }
  throw new Error('内容偏好未持久化：' + expected);
}
function preferenceSection(page) {
  return page.locator('.settings-section').filter({has: page.getByRole('heading', {name: '内容偏好', exact: true})});
}
async function openSettings(page) {
  await page.locator('button.header-settings').click();
  await page.waitForSelector('.settings-page');
  await preferenceSection(page).waitFor({state: 'visible'});
}
async function choosePreference(page, label, expected) {
  const section = preferenceSection(page);
  await section.getByRole('radio', {name: new RegExp('^' + label)}).click();
  await page.waitForFunction(text => {
    const section = [...document.querySelectorAll('.settings-section')].find(item => item.querySelector('h2')?.textContent?.trim() === '内容偏好');
    const radio = [...(section?.querySelectorAll('[role="radio"]') || [])].find(item => item.textContent?.trim().startsWith(text));
    return radio?.getAttribute('aria-checked') === 'true';
  }, label, {timeout: 10000});
  const stored = await waitStoredGender(page, expected);
  return {live: stored.live, file: stored.file.settings};
}
async function openNav(page, label) {
  await page.getByRole('navigation', {name: '主导航'}).getByRole('button', {name: label, exact: true}).click();
}
async function waitPageTitle(page, title, timeout = 12000) {
  await page.getByText(title, {exact: true}).first().waitFor({state: 'visible', timeout});
}
async function waitAudience(page, label) {
  await page.waitForFunction(expected => {
    const group = document.querySelector('[role="group"][aria-label="受众"]');
    return group?.querySelector('button[aria-pressed="true"]')?.textContent?.trim() === expected;
  }, label, {timeout: 10000});
}
async function storedBrowseSelection(page) {
  return page.evaluate(() => {
    const rows = JSON.parse(localStorage.getItem('hongguo:catalog-selection-v1') || '[]');
    return Object.fromEntries(rows)[ 'browse:short_play' ] || null;
  });
}

let instance;
try {
  let page;
  ({instance, page} = await launch(true));

  const initial = await page.evaluate(() => window.hongguo.getSettings());
  const initialLibrary = await page.evaluate(() => window.hongguo.getLibrary());
  const initialFile = await readLibrary();
  check('旧版设置缺少 contentGender 时安全回落全部且保留旧设置和收藏',
    initial.contentGender === 'all' && initialFile.settings.contentGender === 'all' &&
    initialFile.settings.quality === '720p' && initialFile.settings.rate === 1.25 &&
    initialFile.settings.volume === .35 &&
    initialLibrary.favorites.length === 1 && initialLibrary.favorites[0].id === retainedSeries.id &&
    initialFile.libraries.local.favorites[0].id === retainedSeries.id,
    {
      live: initial.contentGender, persisted: initialFile.settings.contentGender,
      preservedSettings: {quality: initialFile.settings.quality, rate: initialFile.settings.rate, volume: initialFile.settings.volume},
      favorites: initialFile.libraries.local.favorites.map(item => item.id),
    });

  await openSettings(page);
  const section = preferenceSection(page);
  const radioLabels = await section.getByRole('radio').allTextContents();
  check('设置页提供全部、男频、女频三选一且默认选中全部',
    radioLabels.length === 3 &&
    ['全部', '男频', '女频'].every(label => radioLabels.some(text => text.trim().startsWith(label))) &&
    (await section.getByRole('radio', {name: /^全部/}).getAttribute('aria-checked')) === 'true',
    {labels: radioLabels.map(text => text.trim())});

  await page.waitForTimeout(200);
  const layout = await section.evaluate(node => {
    const radios = [...node.querySelectorAll('[role="radio"]')].map(radio => {
      const rect = radio.getBoundingClientRect();
      return {
        text: radio.textContent?.trim(),
        left: Math.round(rect.left), right: Math.round(rect.right),
        top: Math.round(rect.top), bottom: Math.round(rect.bottom),
        width: Math.round(rect.width), height: Math.round(rect.height),
        fits: rect.width >= 160 && rect.height >= 60 && rect.left >= 0 && rect.right <= innerWidth + 1,
        textFits: radio.scrollWidth <= radio.clientWidth + 2 && radio.scrollHeight <= radio.clientHeight + 2,
      };
    });
    return {viewport: innerWidth, sectionWidth: node.clientWidth, scrollWidth: node.scrollWidth, radios};
  });
  check('内容偏好三张选项卡布局完整且未挤坏',
    layout.radios.length === 3 && layout.radios.every(radio => radio.fits && radio.textFits) &&
    layout.scrollWidth <= layout.sectionWidth + 2,
    layout);
  screenshots.settings = path.join(out, 'settings-content-preference.png');
  await page.screenshot({path: screenshots.settings});

  const male = await choosePreference(page, '男频', 'male');
  check('点击男频后界面、主进程设置与 library.json 同步保存',
    male.live.contentGender === 'male' && male.file.contentGender === 'male',
    {live: male.live.contentGender, persisted: male.file.contentGender});

  let before = (await routes(instance)).length;
  await openNav(page, '发现');
  const discoverMale = await waitRoute(instance, page, (url, row) =>
    url.pathname === '/catalog/home' && url.searchParams.get('mode') === 'discover' &&
    url.searchParams.get('gender') === '1' && row.method === 'GET', before);
  await waitPageTitle(page, '男频发现剧');
  const hotMale = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/rank' && url.searchParams.get('board') === 'hot' &&
    url.searchParams.get('genre') === 'short_play' && url.searchParams.get('gender') === '1', before);
  const newMale = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/rank' && url.searchParams.get('board') === 'new' &&
    url.searchParams.get('genre') === 'short_play' && url.searchParams.get('gender') === '1', before);
  check('男频偏好驱动发现页及热播/新上架真实请求和片单',
    summarizeRoute(discoverMale).gender === '1' && summarizeRoute(hotMale).gender === '1' &&
    summarizeRoute(newMale).gender === '1' &&
    await page.getByText('男频榜单剧', {exact: true}).first().isVisible(),
    {discover: summarizeRoute(discoverMale), hot: summarizeRoute(hotMale), latest: summarizeRoute(newMale)});

  before = (await routes(instance)).length;
  await openNav(page, '为你推荐');
  const recommendMale = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/home' && url.searchParams.get('mode') === 'recommend' &&
    url.searchParams.get('gender') === '1', before);
  await waitPageTitle(page, '男频推荐剧');
  check('男频偏好驱动为你推荐请求和片单',
    summarizeRoute(recommendMale).gender === '1' &&
    !(await page.getByText('女频推荐剧', {exact: true}).count()),
    {route: summarizeRoute(recommendMale)});

  before = (await routes(instance)).length;
  await openNav(page, '排行榜');
  const seriesRank = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/rank' && url.searchParams.get('genre') === 'series', before);
  await waitPageTitle(page, '系列榜单剧');
  check('系列剧榜单不伪造上游不支持的 gender 参数',
    summarizeRoute(seriesRank).gender === null,
    {route: summarizeRoute(seriesRank)});
  before = (await routes(instance)).length;
  await page.getByRole('tab', {name: '真人短剧', exact: true}).click();
  const rankMale = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/rank' && url.searchParams.get('genre') === 'short_play' &&
    url.searchParams.get('gender') === '1', before);
  await waitPageTitle(page, '男频榜单剧');
  check('男频偏好驱动真人短剧榜单请求和片单',
    summarizeRoute(rankMale).gender === '1',
    {route: summarizeRoute(rankMale)});

  await openSettings(page);
  const female = await choosePreference(page, '女频', 'female');
  check('切换到女频后设置持久化',
    female.live.contentGender === 'female' && female.file.contentGender === 'female',
    {live: female.live.contentGender, persisted: female.file.contentGender});
  before = (await routes(instance)).length;
  await openNav(page, '发现');
  const discoverFemale = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/home' && url.searchParams.get('mode') === 'discover' &&
    url.searchParams.get('gender') === '0', before);
  await waitPageTitle(page, '女频发现剧');
  before = (await routes(instance)).length;
  await openNav(page, '为你推荐');
  const recommendFemale = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/home' && url.searchParams.get('mode') === 'recommend' &&
    url.searchParams.get('gender') === '0', before);
  await waitPageTitle(page, '女频推荐剧');
  before = (await routes(instance)).length;
  await openNav(page, '排行榜');
  await waitPageTitle(page, '系列榜单剧');
  before = (await routes(instance)).length;
  await page.getByRole('tab', {name: '真人短剧', exact: true}).click();
  const rankFemale = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/rank' && url.searchParams.get('genre') === 'short_play' &&
    url.searchParams.get('gender') === '0', before);
  await waitPageTitle(page, '女频榜单剧');
  check('女频偏好驱动发现、推荐和榜单片单',
    summarizeRoute(discoverFemale).gender === '0' && summarizeRoute(recommendFemale).gender === '0' &&
    summarizeRoute(rankFemale).gender === '0' &&
    await page.getByText('女频榜单剧', {exact: true}).first().isVisible(),
    {discover: summarizeRoute(discoverFemale), recommend: summarizeRoute(recommendFemale), rank: summarizeRoute(rankFemale)});

  await openSettings(page);
  const all = await choosePreference(page, '全部', 'all');
  check('切回全部后设置持久化',
    all.live.contentGender === 'all' && all.file.contentGender === 'all',
    {live: all.live.contentGender, persisted: all.file.contentGender});
  before = (await routes(instance)).length;
  await openNav(page, '为你推荐');
  const recommendAll = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/home' && url.searchParams.get('mode') === 'recommend' &&
    !url.searchParams.has('gender'), before);
  await waitPageTitle(page, '全部推荐剧');
  before = (await routes(instance)).length;
  await openNav(page, '发现');
  const discoverAll = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/home' && url.searchParams.get('mode') === 'discover' &&
    !url.searchParams.has('gender'), before);
  await waitPageTitle(page, '全部发现剧');
  await openNav(page, '排行榜');
  await waitPageTitle(page, '系列榜单剧');
  before = (await routes(instance)).length;
  await page.getByRole('tab', {name: '真人短剧', exact: true}).click();
  const rankAll = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/rank' && url.searchParams.get('genre') === 'short_play' &&
    !url.searchParams.has('gender'), before);
  await waitPageTitle(page, '全部榜单剧');
  check('全部偏好恢复发现、推荐和榜单原始请求且不追加 gender',
    summarizeRoute(recommendAll).gender === null &&
    summarizeRoute(discoverAll).gender === null &&
    summarizeRoute(rankAll).gender === null,
    {
      discover: summarizeRoute(discoverAll),
      recommend: summarizeRoute(recommendAll),
      rank: summarizeRoute(rankAll),
    });

  // Explore library: inherited preference, non-audience filter, manual override,
  // independence from a later global setting, and restart persistence.
  before = (await routes(instance)).length;
  await openNav(page, '探索片库');
  const browseAll = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/browse' && url.searchParams.get('genre') === 'short_play' &&
    !url.searchParams.has('gender'), before);
  await waitPageTitle(page, '全部片库剧');
  await waitAudience(page, '全部');
  check('探索片库在全部偏好下不伪造 gender',
    summarizeRoute(browseAll).gender === null,
    {route: summarizeRoute(browseAll)});

  before = (await routes(instance)).length;
  await page.getByRole('group', {name: '题材', exact: true}).getByRole('button', {name: '动作', exact: true}).click();
  const themeAll = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/browse' && url.searchParams.get('theme') === 'cate_5000' &&
    !url.searchParams.has('gender'), before);
  await waitPageTitle(page, '全部动作片库剧');
  const inherited = await storedBrowseSelection(page);
  check('非受众筛选不会固定手动状态',
    inherited?.theme === 'cate_5000' && inherited.genderManual !== true && !inherited.gender,
    {selection: inherited, route: summarizeRoute(themeAll)});

  await openSettings(page);
  await choosePreference(page, '男频', 'male');
  before = (await routes(instance)).length;
  await openNav(page, '探索片库');
  const themeInheritedMale = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/browse' && url.searchParams.get('theme') === 'cate_5000' &&
    url.searchParams.get('gender') === '1', before);
  await waitPageTitle(page, '男频动作片库剧');
  await waitAudience(page, '男频');
  const inheritedMale = await storedBrowseSelection(page);
  check('探索片库未手动选择时跟随全局男频',
    summarizeRoute(themeInheritedMale).gender === '1' && inheritedMale.genderManual !== true,
    {selection: inheritedMale, route: summarizeRoute(themeInheritedMale)});

  before = (await routes(instance)).length;
  await page.getByRole('group', {name: '受众', exact: true}).getByRole('button', {name: '女频', exact: true}).click();
  const manualFemale = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/browse' && url.searchParams.get('theme') === 'cate_5000' &&
    url.searchParams.get('gender') === '0', before);
  await waitPageTitle(page, '女频动作片库剧');
  await waitAudience(page, '女频');
  const manualSelection = await storedBrowseSelection(page);
  check('探索片库手动选择女频会生效并记录手动状态',
    summarizeRoute(manualFemale).gender === '0' && manualSelection.gender === '0' &&
    manualSelection.genderManual === true,
    {selection: manualSelection, route: summarizeRoute(manualFemale)});

  await openSettings(page);
  await choosePreference(page, '全部', 'all');
  before = (await routes(instance)).length;
  await openNav(page, '探索片库');
  const manualPersisted = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/browse' && url.searchParams.get('theme') === 'cate_5000' &&
    url.searchParams.get('gender') === '0', before);
  await waitPageTitle(page, '女频动作片库剧');
  await waitAudience(page, '女频');
  check('后续把全局偏好改为全部不会覆盖探索片库手动女频',
    summarizeRoute(manualPersisted).gender === '0',
    {route: summarizeRoute(manualPersisted)});
  screenshots.browse = path.join(out, 'browse-manual-female.png');
  await page.screenshot({path: screenshots.browse});

  before = (await routes(instance)).length;
  await page.getByRole('group', {name: '题材', exact: true}).getByRole('button', {name: '爱情', exact: true}).click();
  const manualTheme = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/browse' && url.searchParams.get('theme') === 'cate_5001' &&
    url.searchParams.get('gender') === '0', before);
  await waitPageTitle(page, '女频爱情片库剧');
  const manualThemeSelection = await storedBrowseSelection(page);
  check('手动受众后继续切题材仍保留女频和手动标记',
    summarizeRoute(manualTheme).gender === '0' && manualThemeSelection.theme === 'cate_5001' &&
    manualThemeSelection.genderManual === true,
    {selection: manualThemeSelection, route: summarizeRoute(manualTheme)});

  await closeApp(instance);
  instance = undefined;
  ({instance, page} = await launch(false));
  const restartedSettings = await page.evaluate(() => window.hongguo.getSettings());
  const restartedLibrary = await page.evaluate(() => window.hongguo.getLibrary());
  check('重启后保留全局全部偏好和原有收藏',
    restartedSettings.contentGender === 'all' && restartedSettings.quality === '720p' &&
    restartedLibrary.favorites.some(item => item.id === retainedSeries.id),
    {
      contentGender: restartedSettings.contentGender,
      quality: restartedSettings.quality,
      favorites: restartedLibrary.favorites.map(item => item.id),
    });
  before = (await routes(instance)).length;
  await openNav(page, '探索片库');
  const restoredBrowse = await waitRoute(instance, page, url =>
    url.pathname === '/catalog/browse' && url.searchParams.get('theme') === 'cate_5001' &&
    url.searchParams.get('gender') === '0', before);
  await waitPageTitle(page, '女频爱情片库剧');
  await waitAudience(page, '女频');
  const restoredSelection = await storedBrowseSelection(page);
  check('重启后保留探索片库手动女频与题材筛选',
    summarizeRoute(restoredBrowse).theme === 'cate_5001' &&
    summarizeRoute(restoredBrowse).gender === '0' && restoredSelection.genderManual === true,
    {selection: restoredSelection, route: summarizeRoute(restoredBrowse)});

  const identityAfter = await readFile(identityFile, 'utf8');
  const identityState = JSON.parse(identityAfter).identity_state;
  check('验收未触发新设备注册且未改写合成设备身份',
    sha256(identityAfter) === seededIdentityHash &&
    identityState.phase === 'committed' && identityState.registration_attempts === 1,
    {phase: identityState.phase, registrationAttempts: identityState.registration_attempts});
  check('页面无运行时或控制台错误', runtimeErrors.length === 0, {errors: runtimeErrors});
} catch (error) {
  const detail = {error: error instanceof Error ? error.message : String(error)};
  if (!checks.some(row => !row.ok && row.error === detail.error)) checks.push({name: 'QA 执行', ok: false, ...detail});
  console.error(error);
  process.exitCode = 1;
} finally {
  await closeApp(instance);
  await writeFile(path.join(out, 'result.json'), JSON.stringify({
    checks,
    screenshots,
    runtimeErrors,
  }, null, 2), 'utf8');
}
