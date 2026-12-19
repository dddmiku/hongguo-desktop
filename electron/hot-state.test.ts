import fs from 'node:fs/promises';
import path from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import { bootHotEntry } from './hot-boot';
import {
  hotPaths,
  markHotBootOk,
  prepareHotBoot,
  readHotJsonSync,
  validHotPointer,
  writeHotJsonSync,
} from './hot-state';
import { HOT_REQUIRED_FILES } from '../shared/hot';

const runtimeKey = 'a'.repeat(64);
const options = { baseVersion: '1.5.39', runtimeKey, protocol: 1 };

async function fakeVersion(stateRoot: string, version: string, fields: { runtimeKey?: string; protocol?: number } = {}) {
  const pointer = {
    schema: 1 as const,
    protocol: fields.protocol ?? 1,
    runtimeKey: fields.runtimeKey ?? runtimeKey,
    version,
    directory: `${version}-${'e'.repeat(12)}`,
    sha256: 'f'.repeat(64),
    installedAt: '2026-12-19T00:00:00.000Z',
  };
  const root = path.join(stateRoot, 'versions', pointer.directory);
  await fs.mkdir(path.join(root, 'out'), { recursive: true });
  await fs.mkdir(path.join(root, 'dist'), { recursive: true });
  await fs.mkdir(path.join(root, 'service'), { recursive: true });
  const files = Object.fromEntries(HOT_REQUIRED_FILES.map(file => [file, 'd'.repeat(64)]));
  await fs.writeFile(path.join(root, 'manifest.json'), JSON.stringify({
    schema: 1, protocol: pointer.protocol, version, runtimeKey: pointer.runtimeKey, files,
  }));
  for (const file of HOT_REQUIRED_FILES) {
    const target = path.join(root, file);
    await fs.mkdir(path.dirname(target), { recursive: true });
    await fs.writeFile(target, `content-${version}`);
  }
  return pointer;
}

async function inWorkspace(run: (directory: string) => Promise<void>) {
  const root = path.resolve('_work');
  await fs.mkdir(root, { recursive: true });
  const directory = await fs.mkdtemp(path.join(root, 'hot-state-test-'));
  try { await run(directory); } finally { await fs.rm(directory, { recursive: true, force: true }); }
}

describe('热更新启动与回滚状态', () => {
  it('无热更新时启动基础版本', () => inWorkspace(async directory => {
    expect(prepareHotBoot(path.join(directory, 'hot'), options).activeRoot).toBeUndefined();
  }));

  it('记录启动尝试，主进程确认后视为成功，下次启动继续使用同一版本', () => inWorkspace(async directory => {
    const stateRoot = path.join(directory, 'hot');
    const pointer = await fakeVersion(stateRoot, '1.5.40');
    writeHotJsonSync(hotPaths(stateRoot).current, pointer);
    const first = prepareHotBoot(stateRoot, options);
    expect(first.activeRoot).toBe(path.join(stateRoot, 'versions', pointer.directory));
    expect(readHotJsonSync(hotPaths(stateRoot).attempt)).toMatchObject({ version: '1.5.40', directory: pointer.directory });
    expect(markHotBootOk(stateRoot)).toBe(true);
    const second = prepareHotBoot(stateRoot, options);
    expect(second.activeRoot).toBe(first.activeRoot);
    expect(readHotJsonSync(hotPaths(stateRoot).lastRollback)).toBeUndefined();
  }));

  it('上次启动未确认时自动回滚到上一热版本，再失败则回退基础版本', () => inWorkspace(async directory => {
    const stateRoot = path.join(directory, 'hot');
    const older = await fakeVersion(stateRoot, '1.5.40');
    const newer = await fakeVersion(stateRoot, '1.5.41');
    writeHotJsonSync(hotPaths(stateRoot).current, newer);
    writeHotJsonSync(hotPaths(stateRoot).previous, older);
    const attempted = prepareHotBoot(stateRoot, options);
    expect(attempted.pointer?.version).toBe('1.5.41');
    // No markHotBootOk: the process died before confirming.
    const rolled = prepareHotBoot(stateRoot, options);
    expect(rolled.pointer?.version).toBe('1.5.40');
    expect(readHotJsonSync(hotPaths(stateRoot).previous)).toBeUndefined();
    expect(readHotJsonSync(hotPaths(stateRoot).lastRollback)).toMatchObject({
      reason: 'boot-not-confirmed', from: { version: '1.5.41' }, to: { version: '1.5.40' },
    });
    // The fallback version also never confirms: next launch returns to base.
    expect(prepareHotBoot(stateRoot, options).activeRoot).toBeUndefined();
    expect(readHotJsonSync(hotPaths(stateRoot).current)).toBeUndefined();
  }));

  it('运行组件、启动协议或基础版本不兼容时拒绝热更新并清理指针', () => inWorkspace(async directory => {
    const stateRoot = path.join(directory, 'hot');
    const pointer = await fakeVersion(stateRoot, '1.5.40');
    writeHotJsonSync(hotPaths(stateRoot).current, pointer);
    expect(prepareHotBoot(stateRoot, { ...options, runtimeKey: 'b'.repeat(64) }).activeRoot).toBeUndefined();
    expect(readHotJsonSync(hotPaths(stateRoot).current)).toBeUndefined();

    const older = await fakeVersion(stateRoot, '1.5.40');
    writeHotJsonSync(hotPaths(stateRoot).current, older);
    expect(prepareHotBoot(stateRoot, { ...options, baseVersion: '1.5.41' }).activeRoot).toBeUndefined();

    const protocolOne = await fakeVersion(stateRoot, '1.5.40');
    const protocolTwo = await fakeVersion(stateRoot, '1.5.41', { protocol: 2 });
    writeHotJsonSync(hotPaths(stateRoot).current, protocolTwo);
    writeHotJsonSync(hotPaths(stateRoot).previous, protocolOne);
    expect(prepareHotBoot(stateRoot, options).pointer?.version).toBe('1.5.40');
  }));

  it('损坏或越界指针不会被信任', () => inWorkspace(async directory => {
    expect(validHotPointer({ ...({ schema: 1, protocol: 1, runtimeKey, version: '1.5.40',
      directory: '../escape', sha256: 'f'.repeat(64), installedAt: 'x' }) })).toBeUndefined();
    const stateRoot = path.join(directory, 'hot');
    writeHotJsonSync(hotPaths(stateRoot).current, { schema: 1, directory: '../escape' });
    expect(prepareHotBoot(stateRoot, options).activeRoot).toBeUndefined();
    expect(readHotJsonSync(hotPaths(stateRoot).current)).toBeUndefined();
  }));

  it('同步加载失败时在同一进程回退上一热版本或基础版本', () => inWorkspace(async directory => {
    const stateRoot = path.join(directory, 'hot');
    const older = await fakeVersion(stateRoot, '1.5.40');
    const newer = await fakeVersion(stateRoot, '1.5.41');
    writeHotJsonSync(hotPaths(stateRoot).current, newer);
    writeHotJsonSync(hotPaths(stateRoot).previous, older);
    const loaded: string[] = [];
    const log = vi.fn();
    bootHotEntry(stateRoot, { ...options, enabled: true, log }, root => {
      if (!root) { loaded.push('base'); return; }
      loaded.push(path.basename(root));
      if (path.basename(root) === newer.directory) throw new Error('broken hot main');
    });
    expect(loaded).toEqual([newer.directory, older.directory]);
    expect(log).toHaveBeenCalledWith(expect.stringContaining('正在回退'), expect.any(Error));
    expect(readHotJsonSync(hotPaths(stateRoot).previous)).toBeUndefined();
  }));

  it('禁用热更新或全部加载失败时只加载基础版本', () => inWorkspace(async directory => {
    const stateRoot = path.join(directory, 'hot');
    const broken = await fakeVersion(stateRoot, '1.5.40');
    writeHotJsonSync(hotPaths(stateRoot).current, broken);
    const loaded: Array<string | null> = [];
    bootHotEntry(stateRoot, { ...options, enabled: false }, root => { loaded.push(root); });
    expect(loaded).toEqual([null]);
    const again: Array<string | null> = [];
    bootHotEntry(stateRoot, { ...options, enabled: true, log: vi.fn() }, root => {
      again.push(root);
      if (root) throw new Error('always broken');
    });
    expect(again).toEqual([path.join(stateRoot, 'versions', broken.directory), null]);
  }));
});
