import { randomBytes } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import {
  HOT_PROTOCOL,
  HOT_REQUIRED_FILES,
  HOT_SCHEMA,
  HOT_SHA256_PATTERN,
  HOT_VERSION_PATTERN,
  newerVersion,
  safeHotRelativePath,
} from '../shared/hot';

export interface HotManifest {
  schema: 1;
  protocol: number;
  version: string;
  runtimeKey: string;
  files: Record<string, string>;
}

export interface HotPointer {
  schema: 1;
  protocol: number;
  runtimeKey: string;
  version: string;
  directory: string;
  sha256: string;
  installedAt: string;
}

export interface HotAttempt {
  schema: 1;
  token: string;
  version: string;
  directory: string;
  at: string;
}

export interface HotBootOptions {
  baseVersion: string;
  runtimeKey: string;
  protocol: number;
  now?: () => string;
  token?: () => string;
}

export interface HotBootPlan {
  stateRoot: string;
  activeRoot?: string;
  pointer?: HotPointer;
}

const directoryPattern = /^[A-Za-z0-9][A-Za-z0-9._-]{0,95}$/;
const tokenPattern = /^[a-f0-9]{16,64}$/;

export function hotPaths(stateRoot: string) {
  return {
    stateRoot,
    versions: path.join(stateRoot, 'versions'),
    current: path.join(stateRoot, 'current.json'),
    previous: path.join(stateRoot, 'previous.json'),
    attempt: path.join(stateRoot, 'attempt.json'),
    ok: path.join(stateRoot, 'ok.json'),
    lastRollback: path.join(stateRoot, 'last-rollback.json'),
  };
}

export function readHotJsonSync(file: string, maxBytes = 64 * 1024): unknown {
  try {
    const stat = fs.statSync(file);
    if (!stat.isFile() || stat.size <= 0 || stat.size > maxBytes) return undefined;
    return JSON.parse(fs.readFileSync(file, 'utf8'));
  } catch {
    return undefined;
  }
}

export function writeHotJsonSync(file: string, value: unknown, durable = false) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const temp = `${file}.tmp-${process.pid}-${randomBytes(6).toString('hex')}`;
  const raw = JSON.stringify(value);
  let handle: number | undefined;
  try {
    if (durable) {
      handle = fs.openSync(temp, 'w', 0o600);
      fs.writeFileSync(handle, raw, 'utf8');
      fs.fsyncSync(handle);
      fs.closeSync(handle);
      handle = undefined;
    } else {
      fs.writeFileSync(temp, raw, { encoding: 'utf8', mode: 0o600 });
    }
    fs.renameSync(temp, file);
  } catch (error) {
    if (handle !== undefined) {
      try { fs.closeSync(handle); } catch {}
    }
    try { fs.rmSync(temp, { force: true }); } catch {}
    throw error;
  }
}

export function validHotPointer(value: unknown): HotPointer | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const item = value as Record<string, unknown>;
  if (item.schema !== HOT_SCHEMA || !Number.isSafeInteger(item.protocol) || Number(item.protocol) <= 0
      || typeof item.runtimeKey !== 'string' || !HOT_SHA256_PATTERN.test(item.runtimeKey)
      || typeof item.version !== 'string' || !HOT_VERSION_PATTERN.test(item.version)
      || typeof item.directory !== 'string' || !directoryPattern.test(item.directory)
      || typeof item.sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(item.sha256)
      || typeof item.installedAt !== 'string' || item.installedAt.length > 64) return undefined;
  return {
    schema: 1,
    protocol: Number(item.protocol),
    runtimeKey: item.runtimeKey.toLowerCase(),
    version: item.version,
    directory: item.directory,
    sha256: item.sha256,
    installedAt: item.installedAt,
  };
}

export function parseHotManifest(value: unknown): HotManifest | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const item = value as Record<string, unknown>;
  if (item.schema !== HOT_SCHEMA || !Number.isSafeInteger(item.protocol) || Number(item.protocol) <= 0
      || typeof item.version !== 'string' || !HOT_VERSION_PATTERN.test(item.version)
      || typeof item.runtimeKey !== 'string' || !HOT_SHA256_PATTERN.test(item.runtimeKey)
      || !item.files || typeof item.files !== 'object' || Array.isArray(item.files)) return undefined;
  const source = item.files as Record<string, unknown>;
  const keys = Object.keys(source);
  if (keys.length < HOT_REQUIRED_FILES.length || keys.length > 5000) return undefined;
  const files: Record<string, string> = Object.create(null);
  const seen = new Set<string>();
  for (const key of keys) {
    const digest = source[key];
    const folded = key.toLowerCase();
    const parts = folded.split('/');
    if (!safeHotRelativePath(key) || seen.has(folded) || folded === 'manifest.json' || folded === 'out/loader.cjs'
        || !['assets', 'dist', 'out', 'service'].includes(parts[0])
        || folded.endsWith('.map')
        || parts[0] === 'service' && (parts.includes('__pycache__') || parts[1] === 'tests' || folded.endsWith('.pyc'))
        || typeof digest !== 'string' || !/^[a-f0-9]{64}$/.test(digest)) return undefined;
    seen.add(folded);
    files[key] = digest;
  }
  for (const required of HOT_REQUIRED_FILES) if (!files[required]) return undefined;
  return {
    schema: 1,
    protocol: Number(item.protocol),
    version: item.version,
    runtimeKey: item.runtimeKey.toLowerCase(),
    files,
  };
}

function validAttempt(value: unknown): HotAttempt | undefined {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined;
  const item = value as Record<string, unknown>;
  if (item.schema !== HOT_SCHEMA || typeof item.token !== 'string' || !tokenPattern.test(item.token)
      || typeof item.version !== 'string' || !HOT_VERSION_PATTERN.test(item.version)
      || typeof item.directory !== 'string' || !directoryPattern.test(item.directory)
      || typeof item.at !== 'string' || item.at.length > 64) return undefined;
  return { schema: 1, token: item.token, version: item.version, directory: item.directory, at: item.at };
}

function sameTarget(pointer: HotPointer, attempt: HotAttempt) {
  return pointer.version === attempt.version && pointer.directory === attempt.directory;
}

function sameAttempt(left: HotAttempt, right: HotAttempt) {
  return left.token === right.token && left.version === right.version && left.directory === right.directory;
}

export function resolveHotDirectory(stateRoot: string, pointer: HotPointer) {
  const versions = path.resolve(stateRoot, 'versions');
  const resolved = path.resolve(versions, pointer.directory);
  if (path.dirname(resolved) !== versions) throw new Error('热更新目录无效');
  return resolved;
}

function pointerUsable(stateRoot: string, pointer: HotPointer, options: HotBootOptions) {
  if (pointer.protocol !== options.protocol || pointer.runtimeKey !== options.runtimeKey) return false;
  if (!newerVersion(pointer.version, options.baseVersion)) return false;
  const root = resolveHotDirectory(stateRoot, pointer);
  const manifest = parseHotManifest(readHotJsonSync(path.join(root, 'manifest.json'), 2 * 1024 * 1024));
  if (!manifest || manifest.protocol !== options.protocol || manifest.runtimeKey !== options.runtimeKey
      || manifest.version !== pointer.version) return false;
  for (const relative of HOT_REQUIRED_FILES) {
    try {
      const stat = fs.statSync(path.join(root, relative));
      if (!stat.isFile() || stat.size <= 0) return false;
    } catch {
      return false;
    }
  }
  return true;
}

function removeFile(file: string) {
  try { fs.rmSync(file, { force: true }); } catch {}
}

function clearTransient(paths: ReturnType<typeof hotPaths>) {
  removeFile(paths.attempt);
  removeFile(paths.ok);
}

function clearPointers(paths: ReturnType<typeof hotPaths>) {
  removeFile(paths.current);
  removeFile(paths.previous);
  clearTransient(paths);
}

function recordRollback(paths: ReturnType<typeof hotPaths>, from: HotPointer, to: HotPointer | undefined,
  reason: string, now: () => string) {
  try {
    writeHotJsonSync(paths.lastRollback, {
      schema: HOT_SCHEMA,
      at: now(),
      reason,
      from: { version: from.version, directory: from.directory },
      to: to ? { version: to.version, directory: to.directory } : null,
    });
  } catch {}
}

function rollbackToPrevious(paths: ReturnType<typeof hotPaths>, failed: HotPointer,
  reason: string, now: () => string) {
  const previous = validHotPointer(readHotJsonSync(paths.previous));
  const target = previous && previous.directory !== failed.directory ? previous : undefined;
  recordRollback(paths, failed, target, reason, now);
  if (target) {
    try { writeHotJsonSync(paths.current, target, true); }
    catch { removeFile(paths.current); }
  } else {
    removeFile(paths.current);
  }
  removeFile(paths.previous);
  clearTransient(paths);
  return target;
}

/** Selects a compatible hot release, rolling back a version whose previous launch never confirmed boot. */
export function prepareHotBoot(stateRoot: string, options: HotBootOptions): HotBootPlan {
  const paths = hotPaths(stateRoot);
  fs.mkdirSync(paths.versions, { recursive: true });
  const now = options.now ?? (() => new Date().toISOString());
  let current = validHotPointer(readHotJsonSync(paths.current));
  if (!current) {
    clearPointers(paths);
    return { stateRoot };
  }
  const attempt = validAttempt(readHotJsonSync(paths.attempt));
  const ok = validAttempt(readHotJsonSync(paths.ok));
  if (attempt && sameTarget(current, attempt)) {
    if (!ok || !sameAttempt(ok, attempt)) {
      current = rollbackToPrevious(paths, current, 'boot-not-confirmed', now);
      if (!current) return { stateRoot };
    }
  } else if (attempt || ok) {
    clearTransient(paths);
  }
  if (!pointerUsable(stateRoot, current, options)) {
    recordRollback(paths, current, undefined, 'incompatible', now);
    const previous = validHotPointer(readHotJsonSync(paths.previous));
    if (previous && previous.directory !== current.directory && pointerUsable(stateRoot, previous, options)) {
      try { writeHotJsonSync(paths.current, previous, true); }
      catch { clearPointers(paths); return { stateRoot }; }
      removeFile(paths.previous);
      clearTransient(paths);
      current = previous;
    } else {
      clearPointers(paths);
      return { stateRoot };
    }
  }
  const nextAttempt: HotAttempt = {
    schema: 1,
    token: (options.token ?? (() => randomBytes(16).toString('hex')))(),
    version: current.version,
    directory: current.directory,
    at: now(),
  };
  try {
    removeFile(paths.ok);
    writeHotJsonSync(paths.attempt, nextAttempt, true);
  } catch {
    return { stateRoot };
  }
  return { stateRoot, activeRoot: resolveHotDirectory(stateRoot, current), pointer: current };
}

/** Called by a hot-loaded main process after its window has finished booting. */
export function markHotBootOk(stateRoot: string) {
  const paths = hotPaths(stateRoot);
  const current = validHotPointer(readHotJsonSync(paths.current));
  const attempt = validAttempt(readHotJsonSync(paths.attempt));
  if (!current || !attempt || !sameTarget(current, attempt)) return false;
  try {
    writeHotJsonSync(paths.ok, attempt, true);
    return true;
  } catch {
    return false;
  }
}

export function markHotBootOkFromEnv() {
  const stateRoot = process.env.HG_HOT_STATE_DIR;
  if (!stateRoot) return false;
  try { return markHotBootOk(stateRoot); } catch { return false; }
}

export function rollbackHotBoot(stateRoot: string, failed: HotPointer, reason: string, now = () => new Date().toISOString()) {
  return rollbackToPrevious(hotPaths(stateRoot), failed, reason, now);
}

export const HOT_STATE_PROTOCOL = HOT_PROTOCOL;
