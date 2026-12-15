// Real Electron + real local service QA for the direct/system proxy setting.
// Uses an isolated profile and never changes Windows proxy settings or user data.
import {quietElectron as electron} from './quiet-electron.mjs';
import {execFile} from 'node:child_process';
import {mkdir, readFile, writeFile} from 'node:fs/promises';
import path from 'node:path';
import {promisify} from 'node:util';

const root = process.cwd();
const out = path.resolve(process.env.HG_QA_OUT || '_work/proxy-settings-qa');
const data = path.join(out, 'data');
const executable = process.env.HG_QA_EXECUTABLE ? path.resolve(process.env.HG_QA_EXECUTABLE) : '';
await mkdir(data, {recursive: true});

const checks = [];
function check(name, ok, detail = {}) {
  checks.push({ name, ok: !!ok, ...detail });
  console.log(JSON.stringify(checks.at(-1)));
  if (!ok) process.exitCode = 1;
}

async function descendants(pid) {
  const command = `
$all = Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name
$out = @()
$frontier = @(${pid})
while ($frontier.Count -gt 0) {
  $next = @()
  foreach ($parent in $frontier) {
    foreach ($child in $all | Where-Object { $_.ParentProcessId -eq $parent }) {
      $out += $child.ProcessId
      $next += $child.ProcessId
    }
  }
  $frontier = $next
}
$out -join ','
`;
  const result = await promisify(execFile)(path.join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
    ['-NoProfile', '-NonInteractive', '-Command', command], { windowsHide: true, timeout: 15000, maxBuffer: 8192 });
  return result.stdout.trim().split(',').filter(Boolean).map(Number);
}

async function servicePid(appPid) {
  const ids = await descendants(appPid);
  if (!ids.length) return 0;
  const command = `
$ids = @(${ids.join(',')})
Get-CimInstance Win32_Process | Where-Object { $ids -contains $_.ProcessId -and $_.CommandLine -match 'gateway\\.py' } | Select-Object -First 1 -ExpandProperty ProcessId
`;
  const result = await promisify(execFile)(path.join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe'),
    ['-NoProfile', '-NonInteractive', '-Command', command], { windowsHide: true, timeout: 15000, maxBuffer: 8192 });
  return Number(result.stdout.trim()) || 0;
}

async function health(page) {
  return page.evaluate(async () => {
    const [health, settings] = await Promise.all([
      window.hongguo.request('/health'),
      window.hongguo.getSettings(),
    ]);
    return { health, settings };
  });
}

async function settingsPage(page) {
  await page.getByRole('button', { name: '设置', exact: true }).click();
  await page.waitForSelector('.settings-page');
}

// Unreachable environment proxies prove direct mode does not fall back to env proxy.
const env = {
  ...process.env,
  HG_TEST_DATA_DIR: data,
  TEMP: out,
  TMP: out,
  TMPDIR: out,
  HTTP_PROXY: 'http://127.0.0.1:1',
  HTTPS_PROXY: 'http://127.0.0.1:1',
  ALL_PROXY: 'http://127.0.0.1:1',
  http_proxy: 'http://127.0.0.1:1',
  https_proxy: 'http://127.0.0.1:1',
  all_proxy: 'http://127.0.0.1:1',
};

let instance, page;
const launch = () => electron.launch(executable
  ? { executablePath: executable, args: [], env, timeout: 60000 }
  : { args: ['.'], cwd: root, env, timeout: 60000 });
try {
  instance = await launch();
  page = await instance.firstWindow();
  const pageErrors = [];
  page.on('pageerror', error => pageErrors.push(error.message));
  await page.waitForSelector('.app-shell', { timeout: 20000 });

  const initialSettings = await page.evaluate(() => window.hongguo.getSettings());
  check('默认网络模式为直连', initialSettings.proxyMode === 'direct', { proxyMode: initialSettings.proxyMode });
  await settingsPage(page);
  const directRadio = page.getByRole('radio', { name: /直连/ });
  const systemRadio = page.getByRole('radio', { name: /跟随系统代理/ });
  check('设置页显示两种网络模式且默认选中直连',
    (await directRadio.getAttribute('aria-checked')) === 'true' &&
    (await systemRadio.getAttribute('aria-checked')) === 'false');
  await page.screenshot({ path: path.join(out, 'settings-network.png') });

  // Switch before any service request completes, exercising startup vs restart.
  await systemRadio.click();
  await page.waitForFunction(() => [...document.querySelectorAll('[role="radio"][aria-checked="true"]')].some((node) => node.textContent?.includes('跟随系统代理')),
    undefined, { timeout: 90000 });
  const earlySystem = await page.evaluate(() => window.hongguo.getSettings());
  check('启动阶段可切换到跟随系统代理', earlySystem.proxyMode === 'system', { proxyMode: earlySystem.proxyMode });
  await directRadio.click();
  await page.waitForFunction(() => [...document.querySelectorAll('[role="radio"][aria-checked="true"]')].some((node) => node.textContent?.includes('直连')),
    undefined, { timeout: 90000 });
  const initial = await health(page);
  check('启动阶段切回直连后服务可用', initial.settings.proxyMode === 'direct' && initial.health.ok === true && initial.health.signer === true,
    { proxyMode: initial.settings.proxyMode, ok: initial.health.ok, signer: initial.health.signer });

  await page.getByRole('navigation', { name: '主导航' }).getByRole('button', { name: '探索片库', exact: true }).click();
  await page.locator('.catalog-browse .series-card').first().waitFor({ timeout: 90000 });
  const catalogCards = await page.locator('.catalog-browse .series-card').count();
  check('直连模式真实探索片库加载', catalogCards > 0, { cards: catalogCards });

  await settingsPage(page);
  const appPid = instance.process().pid;
  const firstServicePid = await servicePid(appPid);
  check('找到本地内容服务进程', firstServicePid > 0, { pid: firstServicePid });

  await systemRadio.click();
  await page.waitForFunction(() => [...document.querySelectorAll('[role="radio"][aria-checked="true"]')].some((node) => node.textContent?.includes('跟随系统代理')),
    undefined, { timeout: 90000 });
  const switched = await health(page);
  check('切换到跟随系统代理后保存并恢复服务', switched.settings.proxyMode === 'system' && switched.health.ok === true,
    { proxyMode: switched.settings.proxyMode, health: switched.health.ok });
  const secondServicePid = await servicePid(appPid);
  check('切换网络模式后本地内容服务已重建', secondServicePid > 0 && secondServicePid !== firstServicePid,
    { before: firstServicePid, after: secondServicePid });

  await directRadio.click();
  await page.waitForFunction(() => [...document.querySelectorAll('[role="radio"][aria-checked="true"]')].some((node) => node.textContent?.includes('直连')),
    undefined, { timeout: 90000 });
  const restored = await health(page);
  check('切回直连后设置持久化且服务可用', restored.settings.proxyMode === 'direct' && restored.health.ok === true,
    { proxyMode: restored.settings.proxyMode, health: restored.health.ok });
  const thirdServicePid = await servicePid(appPid);
  check('切回直连再次重建本地内容服务', thirdServicePid > 0 && thirdServicePid !== secondServicePid,
    { before: secondServicePid, after: thirdServicePid });

  const queued = await page.evaluate(async () => {
    const [proxy, rate] = await Promise.allSettled([
      window.hongguo.saveSettings({ proxyMode: 'system' }),
      window.hongguo.saveSettings({ rate: 1.5 }),
    ]);
    return { proxy: proxy.status, rate: rate.status, settings: await window.hongguo.getSettings() };
  });
  check('切换代理期间并发保存其它设置会串行落盘',
    queued.proxy === 'fulfilled' && queued.rate === 'fulfilled' &&
    queued.settings.proxyMode === 'system' && queued.settings.rate === 1.5, queued);
  await page.evaluate(() => window.hongguo.saveSettings({ proxyMode: 'direct', rate: 1 }));
  await page.reload();
  await page.waitForSelector('.app-shell', { timeout: 20000 });

  const persisted = JSON.parse(await readFile(path.join(data, 'library.json'), 'utf8'));
  check('设置写入本机 library.json 且不改动账号片库', persisted.settings.proxyMode === 'direct', { proxyMode: persisted.settings.proxyMode });

  // Restart the app and confirm the stored mode is applied before any API call.
  await instance.evaluate(({ app }) => app.quit());
  await instance.close().catch(() => {});
  instance = await launch();
  page = await instance.firstWindow();
  await page.waitForSelector('.app-shell', { timeout: 20000 });
  const afterRestart = await health(page);
  check('重启后保留网络模式设置', afterRestart.settings.proxyMode === 'direct' && afterRestart.health.ok === true,
    { proxyMode: afterRestart.settings.proxyMode, health: afterRestart.health.ok });

  await page.getByRole('navigation', { name: '主导航' }).getByRole('button', { name: '发现', exact: true }).click();
  const search = page.getByLabel('搜索剧名、演员或关键词');
  await search.fill('总裁');
  await search.press('Enter');
  await page.locator('.catalog-search .series-card').first().waitFor({ timeout: 90000 });
  const searchCards = await page.locator('.catalog-search .series-card').count();
  check('直连模式真实搜索可用', searchCards > 0, { cards: searchCards });

  check('页面无运行时异常', pageErrors.length === 0, { errors: pageErrors });
} catch (error) {
  check('QA 执行', false, { error: error instanceof Error ? error.message : String(error) });
} finally {
  await writeFile(path.join(out, 'result.json'), JSON.stringify({ checks }, null, 2), 'utf8');
  if (instance) {
    await instance.evaluate(({ app }) => app.quit()).catch(() => {});
    await instance.close().catch(() => {});
  }
}
