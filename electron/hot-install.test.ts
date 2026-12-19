import { createHash } from 'node:crypto';
import { existsSync } from 'node:fs';
import fs from 'node:fs/promises';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import { installHotArchive } from './hot-install';
import { readHotJsonSync, validHotPointer } from './hot-state';
import { makeZip } from './test-zip';

const runtimeKey = 'a'.repeat(64);
const baseFiles = (version: string) => ({
  'out/main.cjs': `console.log(${JSON.stringify(version)})`,
  'out/preload.cjs': 'preload',
  'dist/index.html': '<div id="root"></div>',
  'service/gateway.py': 'print("gateway")',
  'assets/icon.png': Buffer.from('png'),
});

function hotArchive(version = '1.5.40', mutate?: {
  manifest?: Record<string, unknown>;
  files?: Record<string, Buffer | string>;
}) {
  const files = mutate?.files ?? baseFiles(version);
  const hashes = Object.fromEntries(Object.entries(files)
    .map(([name, value]) => [name, createHash('sha256').update(value).digest('hex')]));
  const manifest = {
    schema: 1, protocol: 1, version, runtimeKey, files: hashes,
    ...(mutate?.manifest ?? {}),
  };
  const archive = makeZip({ 'manifest.json': JSON.stringify(manifest), ...files });
  return {
    buffer: archive,
    sha256: createHash('sha256').update(archive).digest('hex'),
    manifest,
  };
}

async function inWorkspace(run: (directory: string) => Promise<void>) {
  const root = path.resolve('_work');
  await fs.mkdir(root, { recursive: true });
  const directory = await fs.mkdtemp(path.join(root, 'hot-install-test-'));
  try { await run(directory); }
  finally { await fs.rm(directory, { recursive: true, force: true }); }
}

async function writeArchive(directory: string, name: string, buffer: Buffer) {
  const file = path.join(directory, name);
  await fs.writeFile(file, buffer);
  return file;
}

describe('热更新包安装', () => {
  it('校验清单与每个文件后原子切换，并保留上一版本用于回滚', () => inWorkspace(async directory => {
    const stateRoot = path.join(directory, 'hot');
    const first = hotArchive('1.5.40');
    const second = hotArchive('1.5.41');
    const one = await installHotArchive(await writeArchive(directory, 'one.zip', first.buffer), stateRoot, {
      version: '1.5.40', runtimeKey, protocol: 1, archiveSha256: first.sha256,
    });
    expect(one.directory).toBe(`1.5.40-${first.sha256.slice(0, 12)}`);
    expect(await fs.readFile(path.join(stateRoot, 'versions', one.directory, 'out', 'main.cjs'), 'utf8'))
      .toContain('1.5.40');
    expect(readHotJsonSync(path.join(stateRoot, 'current.json'))).toEqual(one);

    const two = await installHotArchive(await writeArchive(directory, 'two.zip', second.buffer), stateRoot, {
      version: '1.5.41', runtimeKey, protocol: 1, archiveSha256: second.sha256,
    });
    expect(two.version).toBe('1.5.41');
    expect(readHotJsonSync(path.join(stateRoot, 'current.json'))).toEqual(two);
    expect(readHotJsonSync(path.join(stateRoot, 'previous.json'))).toEqual(one);
    const entries = await fs.readdir(path.join(stateRoot, 'versions'));
    expect(entries.sort()).toEqual([one.directory, two.directory].sort());
    const rootEntries = await fs.readdir(stateRoot);
    expect(rootEntries.filter(name => name.startsWith('.staging-'))).toEqual([]);
  }));

  it('同版本重装复用当前目录，不把自己写成回滚目标', () => inWorkspace(async directory => {
    const stateRoot = path.join(directory, 'hot');
    const archive = hotArchive('1.5.40');
    const expectation = { version: '1.5.40', runtimeKey, protocol: 1, archiveSha256: archive.sha256 };
    const first = await installHotArchive(await writeArchive(directory, 'a.zip', archive.buffer), stateRoot, expectation);
    const again = await installHotArchive(await writeArchive(directory, 'b.zip', archive.buffer), stateRoot, expectation);
    expect(again.directory).toBe(first.directory);
    expect(readHotJsonSync(path.join(stateRoot, 'previous.json'))).toBeUndefined();
  }));

  it('拒绝版本、运行组件、文件摘要或清单集合不一致的包', () => inWorkspace(async directory => {
    const stateRoot = path.join(directory, 'hot');
    const good = hotArchive('1.5.40');
    const failing: Array<{ buffer: Buffer; sha256: string; expectedVersion: string; expectRuntime?: string; error: string }> = [
      { ...hotArchive('1.5.41') , expectedVersion: '1.5.40', error: '版本不一致' },
      { ...hotArchive('1.5.40'), expectedVersion: '1.5.40', expectRuntime: 'b'.repeat(64), error: '运行组件不匹配' },
    ];
    for (const item of failing) {
      const file = await writeArchive(directory, `bad-${item.error}.zip`, item.buffer);
      await expect(installHotArchive(file, stateRoot, {
        version: item.expectedVersion, runtimeKey: item.expectRuntime ?? runtimeKey,
        protocol: 1, archiveSha256: item.sha256,
      })).rejects.toThrow(item.error);
    }
    // Replace manifest file map with one that omits extra.txt but leaves it inside the zip.
    const rawFiles = { ...baseFiles('1.5.40'), 'extra.txt': 'x' };
    const hashes = Object.fromEntries(Object.entries(baseFiles('1.5.40'))
      .map(([name, value]) => [name, createHash('sha256').update(value).digest('hex')]));
    const extra = makeZip({ 'manifest.json': JSON.stringify({
      schema: 1, protocol: 1, version: '1.5.40', runtimeKey, files: hashes,
    }), ...rawFiles });
    const extraSha = createHash('sha256').update(extra).digest('hex');
    await expect(installHotArchive(await writeArchive(directory, 'extra.zip', extra), stateRoot, {
      version: '1.5.40', runtimeKey, protocol: 1, archiveSha256: extraSha,
    })).rejects.toThrow('文件清单不一致');

    const wrongHashFiles = baseFiles('1.5.40');
    const wrongHashes = Object.fromEntries(Object.entries(wrongHashFiles)
      .map(([name, value]) => [name, createHash('sha256').update(value).digest('hex')]));
    wrongHashes['dist/index.html'] = '0'.repeat(64);
    const wrongHash = makeZip({ 'manifest.json': JSON.stringify({
      schema: 1, protocol: 1, version: '1.5.40', runtimeKey, files: wrongHashes,
    }), ...wrongHashFiles });
    const wrongSha = createHash('sha256').update(wrongHash).digest('hex');
    await expect(installHotArchive(await writeArchive(directory, 'hash.zip', wrongHash), stateRoot, {
      version: '1.5.40', runtimeKey, protocol: 1, archiveSha256: wrongSha,
    })).rejects.toThrow('文件校验失败');

    await expect(installHotArchive(await writeArchive(directory, 'digest.zip', good.buffer), stateRoot, {
      version: '1.5.40', runtimeKey, protocol: 1, archiveSha256: 'f'.repeat(64),
    })).rejects.toThrow('热更新包校验失败');
    expect(validHotPointer(readHotJsonSync(path.join(stateRoot, 'current.json')))).toBeUndefined();
    expect(existsSync(stateRoot) ? (await fs.readdir(stateRoot)).filter(name => name.startsWith('.staging-')) : [])
      .toEqual([]);
  }));

  it('不覆盖共享状态：安装失败时保持原有 current 指针', () => inWorkspace(async directory => {
    const stateRoot = path.join(directory, 'hot');
    const good = hotArchive('1.5.40');
    await installHotArchive(await writeArchive(directory, 'good.zip', good.buffer), stateRoot, {
      version: '1.5.40', runtimeKey, protocol: 1, archiveSha256: good.sha256,
    });
    const previous = readHotJsonSync(path.join(stateRoot, 'current.json'));
    const missing: Record<string, Buffer | string> = { ...baseFiles('1.5.41') };
    delete missing['service/gateway.py'];
    const bad = hotArchive('1.5.41', { files: missing });
    await expect(installHotArchive(await writeArchive(directory, 'bad.zip', bad.buffer), stateRoot, {
      version: '1.5.41', runtimeKey, protocol: 1, archiveSha256: bad.sha256,
    })).rejects.toThrow('清单无效');
    expect(readHotJsonSync(path.join(stateRoot, 'current.json'))).toEqual(previous);
  }));
});
