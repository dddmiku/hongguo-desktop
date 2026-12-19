import { createHash } from 'node:crypto';
import fs from 'node:fs/promises';
import path from 'node:path';
import {
  HOT_MAX_BYTES,
  HOT_PROTOCOL,
  HOT_REQUIRED_FILES,
  HOT_SHA256_PATTERN,
  HOT_VERSION_PATTERN,
} from '../shared/hot';
import {
  type HotPointer,
  hotPaths,
  parseHotManifest,
  readHotJsonSync,
  validHotPointer,
  writeHotJsonSync,
} from './hot-state';
import { readZipEntries, readZipEntry } from './zip';

export interface HotInstallExpectation {
  version: string;
  runtimeKey: string;
  protocol: number;
  archiveSha256: string;
}

/**
 * Verifies and extracts a hot package into an immutable version directory, then
 * atomically switches the boot pointer. The currently active directory is kept
 * as the single rollback target.
 */
export async function installHotArchive(zipFile: string, stateRoot: string, expected: HotInstallExpectation) {
  if (!HOT_VERSION_PATTERN.test(expected.version) || !HOT_SHA256_PATTERN.test(expected.runtimeKey)
      || !/^[a-f0-9]{64}$/.test(expected.archiveSha256) || expected.protocol !== HOT_PROTOCOL) {
    throw new Error('热更新信息无效');
  }
  let stat;
  try { stat = await fs.stat(zipFile); } catch { throw new Error('热更新包不存在'); }
  if (!stat.isFile() || stat.size <= 0 || stat.size > HOT_MAX_BYTES) throw new Error('热更新包大小异常');
  const archive = await fs.readFile(zipFile);
  if (createHash('sha256').update(archive).digest('hex') !== expected.archiveSha256) {
    throw new Error('热更新包校验失败');
  }
  const entries = readZipEntries(archive);
  const byName = new Map(entries.map(entry => [entry.name, entry]));
  if (byName.size !== entries.length || !byName.has('manifest.json')) throw new Error('热更新包缺少清单');
  const manifestBytes = readZipEntry(archive, byName.get('manifest.json')!, 2 * 1024 * 1024);
  let manifestValue: unknown;
  try { manifestValue = JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(manifestBytes)); }
  catch { throw new Error('热更新清单无效'); }
  const manifest = parseHotManifest(manifestValue);
  if (!manifest) throw new Error('热更新清单无效');
  if (manifest.protocol !== HOT_PROTOCOL || manifest.protocol !== expected.protocol) throw new Error('热更新协议不兼容');
  if (manifest.version !== expected.version) throw new Error('热更新版本不一致');
  if (manifest.runtimeKey !== expected.runtimeKey.toLowerCase()) throw new Error('热更新运行组件不匹配');
  const expectedNames = new Set(['manifest.json', ...Object.keys(manifest.files)]);
  if (expectedNames.size !== entries.length || entries.some(entry => !expectedNames.has(entry.name))) {
    throw new Error('热更新包文件清单不一致');
  }

  const paths = hotPaths(stateRoot);
  await fs.mkdir(paths.versions, { recursive: true });
  let staging = await fs.mkdtemp(path.join(stateRoot, '.staging-'));
  try {
    for (const relative of Object.keys(manifest.files).sort()) {
      const bytes = readZipEntry(archive, byName.get(relative)!);
      if (createHash('sha256').update(bytes).digest('hex') !== manifest.files[relative]) {
        throw new Error('热更新文件校验失败');
      }
      const destination = path.resolve(staging, ...relative.split('/'));
      if (!destination.startsWith(path.resolve(staging) + path.sep)) throw new Error('热更新路径无效');
      await fs.mkdir(path.dirname(destination), { recursive: true });
      await fs.writeFile(destination, bytes, { flag: 'wx' });
    }
    await fs.writeFile(path.join(staging, 'manifest.json'), manifestBytes, { flag: 'wx' });

    const targetName = `${expected.version}-${expected.archiveSha256.slice(0, 12)}`;
    const target = path.join(paths.versions, targetName);
    const oldCurrent = validHotPointer(readHotJsonSync(paths.current));
    if (oldCurrent?.directory === targetName) {
      let complete = true;
      for (const relative of HOT_REQUIRED_FILES) {
        try {
          const stat = await fs.stat(path.join(target, relative));
          if (!stat.isFile() || stat.size <= 0) complete = false;
        } catch { complete = false; }
      }
      if (complete) return oldCurrent;
    }
    await fs.rm(target, { recursive: true, force: true, maxRetries: 3, retryDelay: 100 });
    await fs.rename(staging, target);
    staging = '';

    if (oldCurrent && oldCurrent.directory !== targetName) {
      writeHotJsonSync(paths.previous, oldCurrent, true);
    } else {
      try { await fs.rm(paths.previous, { force: true }); } catch {}
    }
    const pointer: HotPointer = {
      schema: 1,
      protocol: expected.protocol,
      runtimeKey: expected.runtimeKey.toLowerCase(),
      version: expected.version,
      directory: targetName,
      sha256: expected.archiveSha256,
      installedAt: new Date().toISOString(),
    };
    writeHotJsonSync(paths.current, pointer, true);
    for (const transient of [paths.attempt, paths.ok]) {
      try { await fs.rm(transient, { force: true }); } catch {}
    }
    const keep = new Set([targetName, oldCurrent?.directory].filter(Boolean));
    try {
      for (const name of await fs.readdir(paths.versions)) {
        if (!keep.has(name)) await fs.rm(path.join(paths.versions, name), { recursive: true, force: true, maxRetries: 2 }).catch(() => {});
      }
    } catch {}
    return pointer;
  } finally {
    if (staging) await fs.rm(staging, { recursive: true, force: true }).catch(() => {});
  }
}
