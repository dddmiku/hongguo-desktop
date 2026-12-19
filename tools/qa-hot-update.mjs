/**
 * 红果桌面 Windows 热更新端到端验收
 * 参考：2026-12-19 热更新设计（loader / installHotArchive / BootReady）与既有 qa-installed.mjs。
 * 流程：
 * 1) 以 release/win-unpacked/红果桌面.exe 为基础版本，使用隔离 HG_TEST_DATA_DIR 启动；
 * 2) 从当前 out/dist/service/assets 构造模拟后续热包，经 Python build-hot.py 打包、Node installHotArchive 安装；
 * 3) 验证热加载的界面标记、主进程版本号与热目录服务接口；
 * 4) 制造主进程同步加载失败与界面未就绪，验证自动回退与启动确认；
 * 5) 在热版本运行中再启动第二实例，验证不会破坏当前/确认状态。
 * 参数与依赖：先运行 npm run package；依赖 @playwright/test、esbuild 与 Python 标准库。
 * 仅操作 _work/hot-update-qa 下的隔离目录，不访问用户正式数据目录。
 */
import assert from 'node:assert/strict';
import { spawn, spawnSync } from 'node:child_process';
import { buildSync } from 'esbuild';
import { existsSync } from 'node:fs';
import fs from 'node:fs/promises';
import path from 'node:path';
import { quietElectron } from './quiet-electron.mjs';

const root = process.cwd();
const work = path.resolve(root, '_work', 'hot-update-qa');
const allowedRoot = path.resolve(root, '_work') + path.sep;
if (!work.startsWith(allowedRoot)) throw new Error('验收工作目录越界');
await fs.rm(work, { recursive: true, force: true });
await fs.mkdir(work, { recursive: true });

const executable = path.join(root, 'release', 'win-unpacked', '红果桌面.exe');
if (!existsSync(executable)) throw new Error('缺少 release/win-unpacked，请先运行 npm run package');
const baseVersion = JSON.parse(await fs.readFile(path.join(root, 'package.json'), 'utf8')).version;
const bump = (version, step) => {
  const parts = version.split('.').map(Number);
  parts[2] += step;
  return parts.join('.');
};

const helperSource = `
import { installHotArchive } from './electron/hot-install';
import { HOT_RUNTIME_KEY } from './shared/hot-runtime';
import { HOT_PROTOCOL } from './shared/hot';
import fs from 'node:fs/promises';
(async () => {
  const [zip, stateRoot, version, sha256] = process.argv.slice(2);
  const pointer = await installHotArchive(zip, stateRoot, {
    version, runtimeKey: HOT_RUNTIME_KEY, protocol: HOT_PROTOCOL, archiveSha256: sha256,
  });
  process.stdout.write(JSON.stringify(pointer));
})().catch(error => { console.error(error); process.exit(1); });
`;
const helperFile = path.join(work, 'install-hot-helper.cjs');
buildSync({
  stdin: { contents: helperSource, resolveDir: root, loader: 'ts' },
  bundle: true, platform: 'node', target: 'node22', format: 'cjs', outfile: helperFile,
});

async function copyFiltered(source, target, skip = () => false) {
  await fs.cp(source, target, {
    recursive: true,
    filter: entry => {
      const relative = path.relative(source, entry);
      if (!relative) return true;
      const parts = relative.split(path.sep);
      if (skip(relative, parts, entry)) return false;
      return true;
    },
  });
}

async function buildSimulatedHot(version, mutate) {
  const buildRoot = path.join(work, 'build-' + version);
  await fs.mkdir(buildRoot, { recursive: true });
  await copyFiltered(path.join(root, 'out'), path.join(buildRoot, 'out'), relative => relative.endsWith('.map') || relative === 'loader.cjs');
  await copyFiltered(path.join(root, 'dist'), path.join(buildRoot, 'dist'), relative => relative.endsWith('.map'));
  await copyFiltered(path.join(root, 'service'), path.join(buildRoot, 'service'),
    (_relative, parts, entry) => parts.includes('__pycache__') || parts.includes('tests') || entry.endsWith('.pyc'));
  await copyFiltered(path.join(root, 'assets'), path.join(buildRoot, 'assets'));
  const metadata = JSON.parse(await fs.readFile(path.join(root, 'package.json'), 'utf8'));
  metadata.version = version;
  await fs.writeFile(path.join(buildRoot, 'package.json'), JSON.stringify(metadata));
  await fs.copyFile(path.join(root, 'runtime-manifest.json'), path.join(buildRoot, 'runtime-manifest.json'));

  const mainFile = path.join(buildRoot, 'out', 'main.cjs');
  const main = await fs.readFile(mainFile, 'utf8');
  const nextMain = main.replace(`version: "${baseVersion}"`, `version: "${version}"`);
  if (nextMain === main) throw new Error('未能更新模拟热包的主进程版本号');
  await fs.writeFile(mainFile, nextMain);

  const indexHtml = path.join(buildRoot, 'dist', 'index.html');
  const html = await fs.readFile(indexHtml, 'utf8');
  await fs.writeFile(indexHtml, html.replace('</head>', `<meta name="hg-hot-qa" content="${version}"></head>`));

  const assets = await fs.readdir(path.join(buildRoot, 'dist', 'assets'));
  const entry = assets.find(name => /^index-.*\.js$/.test(name));
  if (!entry) throw new Error('未找到前端入口脚本');
  const entryFile = path.join(buildRoot, 'dist', 'assets', entry);
  const renderer = await fs.readFile(entryFile, 'utf8');
  if (!renderer.includes(baseVersion)) throw new Error('前端入口缺少基础版本号');
  await fs.writeFile(entryFile, renderer.split(baseVersion).join(version));

  const gateway = path.join(buildRoot, 'service', 'gateway.py');
  const source = await fs.readFile(gateway, 'utf8');
  const marker = 'return {"ok": ok, "version": product_version(), "signer": ok,';
  if (!source.includes(marker)) throw new Error('未找到健康检查返回结构');
  await fs.writeFile(gateway, source.replace(marker, `return {"ok": ok, "version": product_version(), "signer": ok, "hotQa": "${version}",`));
  if (mutate) await mutate(buildRoot);

  const zip = path.join(work, `hongguo-hot-${version}.zip`);
  const python = [
    'import importlib.util,json,pathlib,sys',
    "spec=importlib.util.spec_from_file_location('bh','tools/build-hot.py')",
    'module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)',
    'result=module.build_hot_archive(pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2]), sys.argv[3])',
    "print(json.dumps({key:(str(value) if key=='path' else value) for key,value in result.items() if key!='files'}))",
  ].join('; ');
  const built = spawnSync('python', ['-X', 'utf8', '-B', '-c', python, buildRoot, zip, version],
    { cwd: root, encoding: 'utf8' });
  if (built.status !== 0) throw new Error('构建模拟热包失败：' + (built.stderr || built.stdout));
  const result = JSON.parse(built.stdout.trim().split(/\r?\n/).at(-1));
  return { ...result, version, zip };
}

async function installHot(profile, hot) {
  const stateRoot = path.join(profile, 'hot');
  const installed = spawnSync(process.execPath, [helperFile, hot.zip, stateRoot, hot.version, hot.sha256],
    { cwd: root, encoding: 'utf8' });
  if (installed.status !== 0) throw new Error('安装模拟热包失败：' + (installed.stderr || installed.stdout));
  return JSON.parse(installed.stdout.trim().split(/\r?\n/).at(-1));
}

function appEnv(profile) {
  const temp = path.join(work, 'temp');
  return { ...process.env, HG_TEST_DATA_DIR: profile, HG_TEST_BACKGROUND: '1', TEMP: temp, TMP: temp };
}

async function launch(profile) {
  const instance = await quietElectron.launch({
    executablePath: executable, args: [], cwd: root, env: appEnv(profile), timeout: 90000,
  });
  const page = await instance.firstWindow();
  return { instance, page };
}

async function close(instance) {
  await instance.evaluate(({ app }) => app.quit()).catch(() => {});
  await instance.close().catch(() => {});
}

async function waitForFile(file, timeout = 8000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    try { await fs.access(file); return; } catch {}
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw new Error('等待文件失败：' + file);
}

async function verifyLaunch(profile, expected) {
  const { instance, page } = await launch(profile);
  try {
    await page.waitForSelector('.app-shell', { timeout: 90000 });
    const meta = await page.evaluate(() => document.querySelector('meta[name="hg-hot-qa"]')?.getAttribute('content') ?? null);
    assert.equal(meta, expected.meta);
    const health = await page.evaluate(() => window.hongguo.request('/health'));
    assert.equal(health.ok, true);
    assert.equal(health.version, expected.version);
    assert.equal(health.hotQa ?? null, expected.hotQa);
    if (expected.requireOk) await waitForFile(path.join(profile, 'hot', 'ok.json'));
    return { version: health.version, hotQa: health.hotQa ?? null, meta: expected.meta };
  } finally {
    await close(instance);
  }
}

const results = { baseVersion, checks: [] };
const profile = path.join(work, 'profile');
await fs.mkdir(path.join(profile), { recursive: true });

const base = await verifyLaunch(profile, { version: baseVersion, meta: null, hotQa: null, requireOk: false });
results.checks.push({ name: 'base-launch', ...base });

const hot1Version = bump(baseVersion, 1);
const hot1 = await buildSimulatedHot(hot1Version);
await installHot(profile, hot1);
const hot1Result = await verifyLaunch(profile, { version: hot1Version, meta: hot1Version, hotQa: hot1Version, requireOk: true });
results.checks.push({ name: 'hot-load', ...hot1Result, zipBytes: hot1.size });

const hot2Version = bump(baseVersion, 2);
const hot2 = await buildSimulatedHot(hot2Version);
const hot2Pointer = await installHot(profile, hot2);
await fs.writeFile(path.join(profile, 'hot', 'versions', hot2Pointer.directory, 'out', 'main.cjs'),
  'throw new Error("qa broken hot main");');
const syncRollback = await verifyLaunch(profile, { version: hot1Version, meta: hot1Version, hotQa: hot1Version, requireOk: true });
const syncRollbackLog = JSON.parse(await fs.readFile(path.join(profile, 'hot', 'last-rollback.json'), 'utf8'));
assert.equal(syncRollbackLog.reason, 'load-failed');
assert.equal(syncRollbackLog.from.version, hot2Version);
assert.equal(syncRollbackLog.to.version, hot1Version);
assert.equal(JSON.parse(await fs.readFile(path.join(profile, 'hot', 'current.json'), 'utf8')).version, hot1Version);
results.checks.push({ name: 'sync-load-rollback', ...syncRollback, rollback: syncRollbackLog });

const hot3Version = bump(baseVersion, 3);
const hot3 = await buildSimulatedHot(hot3Version);
const hot3Pointer = await installHot(profile, hot3);
const rendererDir = path.join(profile, 'hot', 'versions', hot3Pointer.directory, 'dist', 'assets');
const rendererEntry = (await fs.readdir(rendererDir)).find(name => /^index-.*\.js$/.test(name));
if (!rendererEntry) throw new Error('模拟热包缺少前端入口');
await fs.writeFile(path.join(rendererDir, rendererEntry), 'this is an intentionally broken renderer;');
const broken = await launch(profile);
await broken.page.waitForTimeout(3000);
await close(broken.instance);
assert.equal(existsSync(path.join(profile, 'hot', 'ok.json')), false, '未就绪界面不应写入启动确认');
const rendererRollback = await verifyLaunch(profile, { version: hot1Version, meta: hot1Version, hotQa: hot1Version, requireOk: true });
const rendererRollbackLog = JSON.parse(await fs.readFile(path.join(profile, 'hot', 'last-rollback.json'), 'utf8'));
assert.equal(rendererRollbackLog.reason, 'boot-not-confirmed');
assert.equal(rendererRollbackLog.from.version, hot3Version);
assert.equal(rendererRollbackLog.to.version, hot1Version);
results.checks.push({ name: 'unconfirmed-renderer-rollback', ...rendererRollback, rollback: rendererRollbackLog });

const primary = await launch(profile);
await primary.page.waitForSelector('.app-shell', { timeout: 90000 });
await fs.access(path.join(profile, 'hot', 'ok.json'));
const beforeSecond = {
  current: await fs.readFile(path.join(profile, 'hot', 'current.json'), 'utf8'),
  ok: await fs.readFile(path.join(profile, 'hot', 'ok.json'), 'utf8'),
};
const second = spawn(executable, [], { cwd: root, env: appEnv(profile), stdio: 'ignore', windowsHide: true });
const secondExit = await Promise.race([
  new Promise(resolve => second.once('exit', code => resolve({ exited: true, code }))),
  new Promise(resolve => setTimeout(() => resolve({ exited: false }), 15000)),
]);
if (!secondExit.exited) second.kill();
assert.equal(secondExit.exited, true, '第二实例应因单实例锁立即退出');
assert.equal(await fs.readFile(path.join(profile, 'hot', 'current.json'), 'utf8'), beforeSecond.current);
assert.equal(await fs.readFile(path.join(profile, 'hot', 'ok.json'), 'utf8'), beforeSecond.ok);
await close(primary.instance);
const afterSecond = await verifyLaunch(profile, { version: hot1Version, meta: hot1Version, hotQa: hot1Version, requireOk: true });
results.checks.push({ name: 'second-instance-isolation', ...afterSecond, secondExit });

results.ok = true;
await fs.writeFile(path.join(work, 'result.json'), JSON.stringify(results, null, 2));
console.log(JSON.stringify(results, null, 2));
