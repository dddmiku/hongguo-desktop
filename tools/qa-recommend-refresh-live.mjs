/**
 * 红果桌面 1.5.36 「为你推荐 · 换一批」真实匿名 QA 回归
 * 参考 _work/recommend-refresh-probe.mjs 的匿名 QA 流程（2026-12-19）与 tools/qa-catalog-autoload-live.mjs 的档案约定。
 * 流程：
 * 1) 只使用 _work/live-pc 匿名 QA 档案启动客户端，在主进程记录 /catalog/home 请求及返回作品 ID；
 * 2) 进入「为你推荐」，依次切到 漫剧 / 真人短剧 / AI 剧，记录当前卡片 ID；
 * 3) 每个类型点击「换一批」，等待带 refresh=true 的请求完成；
 * 4) 校验新一批作品非空且与上一批不重复；漫剧额外连续换两批校验两轮都不重复。
 * 依赖：_work/live-pc 匿名档案与 owner.json；只读公开推荐数据，不含账号、Cookie 或设备身份。
 */
import { quietElectron as electron } from './quiet-electron.mjs';
import { expect } from '@playwright/test';
import { mkdir, readFile, writeFile } from 'node:fs/promises';
import path from 'node:path';

const root = process.cwd();
const out = path.resolve(process.env.HG_RECOMMEND_LIVE_OUT || '_work/recommend-refresh-live');
const profile = path.resolve(process.env.HG_RECOMMEND_LIVE_PROFILE || '_work/live-pc/data');
const ownerFile = path.resolve('_work/live-pc/owner.json');
await mkdir(out, { recursive: true });
if (JSON.parse(await readFile(ownerFile, 'utf8')).kind !== 'hongguo-pc-live-readonly-v1') {
  throw new Error('需要已登记的自有匿名 QA 档案与 owner 标记');
}
const env = { ...process.env, HG_TEST_DATA_DIR: profile, HG_TEST_BACKGROUND: '1', TEMP: out, TMP: out };
delete env.ELECTRON_RUN_AS_NODE;

const checks = [], errors = [];
const check = (name, ok, detail) => {
  checks.push({ name, ok, ...(detail === undefined ? {} : { detail }) });
  console.log(JSON.stringify(checks.at(-1)));
  if (!ok) process.exitCode = 1;
};

let instance, page;
try {
  instance = await electron.launch({ args: ['.'], cwd: root, env, timeout: 60000 });
  await instance.evaluate(() => {
    globalThis.__recommendQa = { homes: [], mark: 0 };
    const original = globalThis.fetch;
    globalThis.fetch = async (...args) => {
      const url = new URL(String(args[0]));
      if (url.pathname !== '/catalog/home') return original(...args);
      const row = { query: url.search, done: false };
      globalThis.__recommendQa.homes.push(row);
      try {
        const response = await original(...args);
        row.status = response.status;
        try {
          const body = await response.clone().json();
          row.ids = (body.items || []).map(item => String(item.id));
        } catch { /* 无法解析时只保留状态码 */ }
        row.done = true;
        return response;
      } catch (error) {
        row.error = true; row.done = true; throw error;
      }
    };
  });
  page = await instance.firstWindow();
  page.on('pageerror', error => errors.push(error.name));
  await page.waitForSelector('.app-shell', { timeout: 60000 });
  await page.getByRole('button', { name: '为你推荐', exact: true }).click();
  await page.waitForSelector('.catalog-recommend .series-card', { timeout: 60000 });

  for (const tab of ['漫剧', '真人短剧', 'AI 剧']) {
    await page.getByRole('tab', { name: tab, exact: true }).click();
    await page.waitForSelector('.catalog-recommend .series-card', { timeout: 60000 });
    await expect(page.locator('.catalog-recommend .refresh-button')).toBeEnabled({ timeout: 60000 });
    const batches = [await page.locator('.catalog-recommend .series-card').evaluateAll(nodes => nodes.map(node => node.dataset.seriesId))];
    for (const round of tab === '漫剧' ? [1, 2] : [1]) {
      await instance.evaluate(() => { globalThis.__recommendQa.mark = globalThis.__recommendQa.homes.length; });
      await page.locator('.catalog-recommend .refresh-button').click();
      const deadline = Date.now() + 90000;
      let done = false;
      while (Date.now() < deadline) {
        done = await instance.evaluate(() => {
          const rows = globalThis.__recommendQa.homes;
          return rows.length > globalThis.__recommendQa.mark && rows.at(-1).done;
        });
        if (done) break;
        await page.waitForTimeout(250);
      }
      check(`${tab} 第 ${round} 次换一批请求完成`, done, await instance.evaluate(() => {
        const row = globalThis.__recommendQa.homes.at(-1) || {};
        return { query: row.query, status: row.status, count: row.ids?.length };
      }));
      await page.waitForTimeout(800);
      const after = await page.locator('.catalog-recommend .series-card').evaluateAll(nodes => nodes.map(node => node.dataset.seriesId));
      const previous = batches.at(-1);
      batches.push(after);
      check(`${tab} 第 ${round} 次换一批出现新作品`, after.length > 0 && after.some(id => !previous.includes(id)),
        { before: previous.length, after: after.length, overlap: after.filter(id => previous.includes(id)).length });
    }
    const lastRequest = await instance.evaluate(() => globalThis.__recommendQa.homes.at(-1) || {});
    check(`${tab} 换一批请求携带 refresh 参数`, String(lastRequest.query || '').includes('refresh=true') && lastRequest.status === 200,
      { query: lastRequest.query, status: lastRequest.status });
  }
  check('运行无页面渲染异常', errors.length === 0, { errors });
} catch (error) {
  check('推荐换一批回归执行', false, { errorType: error.name, message: String(error.message).slice(0, 300) });
} finally {
  await writeFile(path.join(out, 'result.json'), JSON.stringify({
    ok: checks.length > 0 && checks.every(item => item.ok), passed: checks.filter(item => item.ok).length,
    failed: checks.filter(item => !item.ok).length, checks, errors,
    fixture: 'production Electron app and local service; owned anonymous QA profile; real /catalog/home rotation',
  }, null, 2));
  if (instance) { await instance.evaluate(({ app }) => app.quit()).catch(() => {}); await instance.close().catch(() => {}); }
}
