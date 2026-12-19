import { inflateRawSync } from 'node:zlib';
import { HOT_MAX_UNPACKED_BYTES, safeHotRelativePath } from '../shared/hot';

const EOCD_SIGNATURE = 0x06054b50;
const CENTRAL_SIGNATURE = 0x02014b50;
const LOCAL_SIGNATURE = 0x04034b50;
const MAX_ENTRIES = 5000;
const MAX_ENTRY_BYTES = 128 * 1024 * 1024;

export interface ZipEntry {
  name: string;
  method: 0 | 8;
  flags: number;
  crc32: number;
  compressedSize: number;
  uncompressedSize: number;
  localHeaderOffset: number;
}

const crcTable = new Uint32Array(256);
for (let index = 0; index < 256; index++) {
  let value = index;
  for (let bit = 0; bit < 8; bit++) value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
  crcTable[index] = value >>> 0;
}

export function crc32(data: Uint8Array) {
  let value = 0xffffffff;
  for (let index = 0; index < data.length; index++) value = crcTable[(value ^ data[index]) & 0xff] ^ (value >>> 8);
  return (value ^ 0xffffffff) >>> 0;
}

function decodeUtf8(bytes: Buffer) {
  try {
    return new TextDecoder('utf-8', { fatal: true }).decode(bytes);
  } catch {
    throw new Error('热更新包文件名编码无效');
  }
}

/** Parses the central directory with strict bounds and rejects ZIP64/multi-disk archives. */
export function readZipEntries(data: Buffer, maxUnpackedBytes = HOT_MAX_UNPACKED_BYTES): ZipEntry[] {
  if (!Buffer.isBuffer(data) || data.length < 22) throw new Error('热更新包格式无效');
  let eocd = -1;
  const earliest = Math.max(0, data.length - 22 - 0xffff);
  for (let offset = data.length - 22; offset >= earliest; offset--) {
    if (data.readUInt32LE(offset) === EOCD_SIGNATURE && offset + 22 + data.readUInt16LE(offset + 20) === data.length) {
      eocd = offset;
      break;
    }
  }
  if (eocd < 0) throw new Error('热更新包缺少目录信息');
  const disk = data.readUInt16LE(eocd + 4), centralDisk = data.readUInt16LE(eocd + 6);
  const diskEntries = data.readUInt16LE(eocd + 8), totalEntries = data.readUInt16LE(eocd + 10);
  const centralSize = data.readUInt32LE(eocd + 12), centralOffset = data.readUInt32LE(eocd + 16);
  if (disk !== 0 || centralDisk !== 0 || diskEntries !== totalEntries) throw new Error('不支持分卷热更新包');
  if (diskEntries === 0xffff || centralSize === 0xffffffff || centralOffset === 0xffffffff) throw new Error('不支持 ZIP64 热更新包');
  if (!totalEntries || totalEntries > MAX_ENTRIES) throw new Error('热更新包文件数量异常');
  if (centralOffset + centralSize !== eocd) throw new Error('热更新包目录结构异常');

  const entries: ZipEntry[] = [];
  const names = new Set<string>();
  let cursor = centralOffset, totalUnpacked = 0;
  for (let index = 0; index < totalEntries; index++) {
    if (cursor + 46 > eocd || data.readUInt32LE(cursor) !== CENTRAL_SIGNATURE) throw new Error('热更新包目录损坏');
    const flags = data.readUInt16LE(cursor + 8), method = data.readUInt16LE(cursor + 10);
    const entryCrc = data.readUInt32LE(cursor + 16), compressedSize = data.readUInt32LE(cursor + 20);
    const uncompressedSize = data.readUInt32LE(cursor + 24), nameLength = data.readUInt16LE(cursor + 28);
    const extraLength = data.readUInt16LE(cursor + 30), commentLength = data.readUInt16LE(cursor + 32);
    const startDisk = data.readUInt16LE(cursor + 34), localHeaderOffset = data.readUInt32LE(cursor + 42);
    const next = cursor + 46 + nameLength + extraLength + commentLength;
    if (next > eocd || startDisk !== 0) throw new Error('热更新包目录损坏');
    if (flags & 0x1 || flags & 0x40) throw new Error('不支持加密热更新包');
    if (method !== 0 && method !== 8) throw new Error('热更新包使用了不支持的压缩方式');
    if (compressedSize === 0xffffffff || uncompressedSize === 0xffffffff || localHeaderOffset === 0xffffffff) {
      throw new Error('不支持 ZIP64 热更新包');
    }
    const name = decodeUtf8(data.subarray(cursor + 46, cursor + 46 + nameLength));
    if (!safeHotRelativePath(name)) throw new Error('热更新包包含不安全路径');
    const folded = name.toLowerCase();
    if (names.has(folded)) throw new Error('热更新包包含重复文件');
    names.add(folded);
    if (uncompressedSize > MAX_ENTRY_BYTES || totalUnpacked + uncompressedSize > maxUnpackedBytes) {
      throw new Error('热更新包解压大小异常');
    }
    totalUnpacked += uncompressedSize;
    if (localHeaderOffset + 30 > centralOffset || compressedSize > centralOffset - localHeaderOffset) {
      throw new Error('热更新包目录损坏');
    }
    entries.push({ name, method, flags, crc32: entryCrc, compressedSize, uncompressedSize, localHeaderOffset });
    cursor = next;
  }
  if (cursor !== eocd) throw new Error('热更新包目录结构异常');
  return entries;
}

export function readZipEntry(data: Buffer, entry: ZipEntry, maxOutputBytes = MAX_ENTRY_BYTES): Buffer {
  const offset = entry.localHeaderOffset;
  if (offset + 30 > data.length || data.readUInt32LE(offset) !== LOCAL_SIGNATURE) throw new Error('热更新包本地文件头损坏');
  const flags = data.readUInt16LE(offset + 6), method = data.readUInt16LE(offset + 8);
  if (flags & 0x1 || flags & 0x40) throw new Error('不支持加密热更新包');
  if (method !== entry.method) throw new Error('热更新包压缩信息不一致');
  const nameLength = data.readUInt16LE(offset + 26), extraLength = data.readUInt16LE(offset + 28);
  const start = offset + 30 + nameLength + extraLength;
  const end = start + entry.compressedSize;
  if (start > data.length || end > data.length) throw new Error('热更新包内容不完整');
  if (decodeUtf8(data.subarray(offset + 30, offset + 30 + nameLength)) !== entry.name) throw new Error('热更新包文件名不一致');
  const compressed = data.subarray(start, end);
  let output: Buffer;
  if (entry.method === 0) {
    if (entry.compressedSize !== entry.uncompressedSize) throw new Error('热更新包条目大小不一致');
    output = Buffer.from(compressed);
  } else {
    try {
      output = inflateRawSync(compressed, {
        maxOutputLength: Math.min(maxOutputBytes, Math.max(1, entry.uncompressedSize)),
      });
    } catch {
      throw new Error('热更新包条目解压失败');
    }
  }
  if (output.length !== entry.uncompressedSize || output.length > maxOutputBytes) throw new Error('热更新包条目大小不一致');
  if (crc32(output) !== entry.crc32) throw new Error('热更新包条目校验失败');
  return output;
}
