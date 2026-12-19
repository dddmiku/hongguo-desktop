import { describe, expect, it } from 'vitest';
import { makeZip } from './test-zip';
import { crc32, readZipEntries, readZipEntry } from './zip';

const centralOffset = (data: Buffer) => data.indexOf(Buffer.from([0x50, 0x4b, 0x01, 0x02]));

describe('热更新 ZIP 解析', () => {
  it('读取存储与 deflate 条目并校验 CRC', () => {
    expect(crc32(Buffer.from('123456789'))).toBe(0xcbf43926);
    for (const method of [0, 8] as const) {
      const data = makeZip({ 'out/main.cjs': 'console.log("main")', 'dist/a.txt': '你好' }, { method });
      const entries = readZipEntries(data);
      expect(entries.map(entry => entry.name)).toEqual(['out/main.cjs', 'dist/a.txt']);
      expect(readZipEntry(data, entries[0]).toString('utf8')).toBe('console.log("main")');
      expect(readZipEntry(data, entries[1]).toString('utf8')).toBe('你好');
    }
  });

  it('拒绝路径穿越、绝对路径、保留名与大小写重复条目', () => {
    for (const name of ['../evil.txt', 'out/../../evil.txt', '/root.txt', 'C:/Windows/evil.txt',
      'out\\evil.txt', 'out/a:b.txt', 'out/CON.txt', 'out/trailing. ']) {
      const data = makeZip({ [name]: 'x' });
      expect(() => readZipEntries(data), name).toThrow('不安全路径');
    }
    const duplicate = makeZip({ 'out/Name.txt': 'a', 'OUT/name.txt': 'b' });
    expect(() => readZipEntries(duplicate)).toThrow('重复文件');
  });

  it('拒绝加密、未知压缩算法与损坏条目', () => {
    expect(() => readZipEntries(makeZip({ 'out/a': 'x' }, { flags: 1 }))).toThrow('加密');
    const stored = makeZip({ 'out/a': 'hello world!' }, { method: 0 });
    const entries = readZipEntries(stored);
    const broken = Buffer.from(stored);
    const nameLength = broken.readUInt16LE(26), extraLength = broken.readUInt16LE(28);
    broken[30 + nameLength + extraLength] ^= 0xff;
    expect(() => readZipEntry(broken, entries[0])).toThrow('校验失败');

    const unsupported = Buffer.from(makeZip({ 'out/a': 'x' }));
    const central = centralOffset(unsupported);
    unsupported.writeUInt16LE(99, central + 10);
    expect(() => readZipEntries(unsupported)).toThrow('压缩方式');
  });

  it('拒绝声明大小欺骗、截断包与缺失目录', () => {
    const data = makeZip({ 'out/a': 'x'.repeat(500) });
    const central = centralOffset(data);
    const tampered = Buffer.from(data);
    tampered.writeUInt32LE(1, central + 24);
    expect(() => readZipEntry(tampered, readZipEntries(tampered)[0])).toThrow('解压失败');
    const huge = Buffer.from(data);
    huge.writeUInt32LE(129 * 1024 * 1024, central + 24);
    expect(() => readZipEntries(huge)).toThrow('解压大小异常');
    expect(() => readZipEntries(data.subarray(0, data.length - 5))).toThrow('目录信息');
    expect(() => readZipEntries(Buffer.from('not a zip'))).toThrow('格式无效');
  });
});
