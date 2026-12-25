import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import fs from 'node:fs/promises';
import path from 'node:path';
import type { Net, Session } from 'electron';
import type { UpdateHot, UpdateInfo, UpdateTask } from '../shared/contracts';
import { HOT_MAX_BYTES, HOT_PROTOCOL, HOT_SHA256_PATTERN, HOT_VERSION_PATTERN, newerVersion } from '../shared/hot';
import { HOT_RUNTIME_KEY } from '../shared/hot-runtime';
import { REPOSITORY } from '../shared/meta';
import { installHotArchive } from './hot-install';

const versionPattern = HOT_VERSION_PATTERN;
const maxInstallerBytes = 300 * 1024 * 1024;
const maxHotBytes = HOT_MAX_BYTES;
const assetRoutes = ['https://v4.gh-proxy.org/', 'https://gh-proxy.org/', ''];
const feedUrl = REPOSITORY + '/releases/latest/download/latest.json';
const trustedFeedOrigins = new Set(['https://github.com', 'https://release-assets.githubusercontent.com']);
const releaseApiUrl = 'https://api.github.com/repos' + new URL(REPOSITORY).pathname + '/releases/latest';
const maxFeedBytes = 64 * 1024;
const maxFeedRedirects = 5;
const minRateLimitMs = 60 * 60_000;
const defaultRateLimitMs = 2 * 60 * 60_000;
const maxRateLimitMs = 24 * 60 * 60_000;
class UntrustedUpdateFeed extends Error {}

export class UpdateRateLimitedError extends Error {
  constructor(public readonly retryAfterMs: number) {
    super('暂时无法读取 GitHub 更新（请求过于频繁，请稍后重试）');
    this.name = 'UpdateRateLimitedError';
  }
}

export interface ReadUpdateOptions {
  allowApiFallback?: boolean;
  etag?: string;
  lastModified?: string;
  cached?: UpdateInfo | null;
}

export interface ReadUpdateResult {
  info: UpdateInfo;
  etag?: string;
  lastModified?: string;
  notModified: boolean;
}

function safeConditionHeader(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 256 || /[\r\n\0]/.test(trimmed)) return undefined;
  return trimmed;
}

function parseRetryAfterMs(headers: Headers, now = Date.now()): number {
  const retryAfter = headers.get('retry-after')?.trim();
  if (retryAfter) {
    if (/^\d+$/.test(retryAfter)) {
      const seconds = Number(retryAfter);
      if (Number.isFinite(seconds) && seconds > 0) {
        return Math.max(minRateLimitMs, Math.min(maxRateLimitMs, seconds * 1000));
      }
    } else {
      const at = Date.parse(retryAfter);
      if (Number.isFinite(at) && at > now) {
        return Math.max(minRateLimitMs, Math.min(maxRateLimitMs, at - now));
      }
    }
  }
  const reset = headers.get('x-ratelimit-reset')?.trim();
  if (reset && /^\d+$/.test(reset)) {
    const at = Number(reset) * 1000;
    if (Number.isFinite(at) && at > now) {
      return Math.max(minRateLimitMs, Math.min(maxRateLimitMs, at - now));
    }
  }
  return defaultRateLimitMs;
}

function isRateLimited(response: Response): boolean {
  if (response.status === 429) return true;
  if (response.status !== 403) return false;
  return response.headers.has('retry-after') || response.headers.get('x-ratelimit-remaining') === '0';
}

function installerUrl(version: string) {
  return REPOSITORY + '/releases/download/v' + version + '/hongguo-' + version + '-setup.exe';
}

function hotUrl(version: string) {
  return REPOSITORY + '/releases/download/v' + version + '/hongguo-hot-' + version + '.zip';
}

function validAsset(info: UpdateInfo) {
  return typeof info?.version === 'string' && versionPattern.test(info.version) &&
    info.url === installerUrl(info.version) && typeof info.sha256 === 'string' && /^[a-f0-9]{64}$/i.test(info.sha256);
}

function validHotShape(value: unknown): value is UpdateHot {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return false;
  const hot = value as Partial<UpdateHot> & Record<string, unknown>;
  return typeof hot.version === 'string' && versionPattern.test(hot.version)
    && hot.url === hotUrl(hot.version)
    && typeof hot.sha256 === 'string' && HOT_SHA256_PATTERN.test(hot.sha256)
    && Number.isSafeInteger(hot.size) && Number(hot.size) > 0 && Number(hot.size) <= maxHotBytes
    && Number.isSafeInteger(hot.protocol) && Number(hot.protocol) > 0;
}

function validHot(hot: unknown, version: string): hot is UpdateHot {
  return validHotShape(hot) && hot.version === version && hot.protocol === HOT_PROTOCOL;
}

/** 校验从磁盘恢复的更新缓存，确保 URL、SHA-256 与热更新元数据完整可信。 */
export function validateCachedUpdateInfo(value: unknown, current: string): UpdateInfo | null {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
  const candidate = value as Partial<UpdateInfo>;
  const base: UpdateInfo = {
    available: false,
    version: typeof candidate.version === 'string' ? candidate.version : '',
    notes: typeof candidate.notes === 'string' ? candidate.notes : '',
    url: typeof candidate.url === 'string' ? candidate.url : '',
    sha256: typeof candidate.sha256 === 'string' ? candidate.sha256.toLowerCase() : '',
  };
  if (!validAsset(base)) return null;
  if (candidate.size !== undefined) {
    if (!Number.isSafeInteger(candidate.size) || candidate.size <= 0 || candidate.size > maxInstallerBytes) return null;
    base.size = candidate.size;
  }
  if (candidate.hot !== undefined) {
    if (!validHot(candidate.hot, base.version)) return null;
    base.hot = { ...candidate.hot, sha256: candidate.hot.sha256.toLowerCase() };
  }
  if (typeof candidate.fullRequired === 'boolean') base.fullRequired = candidate.fullRequired;
  if (typeof candidate.fullReason === 'string' && candidate.fullReason.length <= 300) base.fullReason = candidate.fullReason;
  return { ...base, available: newerVersion(base.version, current) };
}

function parseUpdatePlatform(info: UpdateInfo, platform: Record<string, unknown> | undefined): UpdateInfo {
  if (!platform || typeof platform !== 'object' || Array.isArray(platform)) return info;
  const result: UpdateInfo = { ...info };
  if (platform.size !== undefined) {
    if (!Number.isSafeInteger(platform.size) || Number(platform.size) <= 0 || Number(platform.size) > maxInstallerBytes) {
      throw new UntrustedUpdateFeed('Invalid update feed');
    }
    result.size = Number(platform.size);
  }
  if (platform.runtimeKey === undefined && platform.hot === undefined) return result;
  if (typeof platform.runtimeKey !== 'string' || !HOT_SHA256_PATTERN.test(platform.runtimeKey)) {
    throw new UntrustedUpdateFeed('Invalid update feed');
  }
  const runtimeMatches = platform.runtimeKey.toLowerCase() === HOT_RUNTIME_KEY;
  if (platform.hot !== undefined) {
    if (!platform.hot || typeof platform.hot !== 'object' || Array.isArray(platform.hot)) {
      throw new UntrustedUpdateFeed('Invalid update feed');
    }
    const protocol = (platform.hot as Record<string, unknown>).protocol;
    if (!Number.isSafeInteger(protocol) || Number(protocol) <= 0) throw new UntrustedUpdateFeed('Invalid update feed');
    if (Number(protocol) !== HOT_PROTOCOL) {
      result.fullRequired = true;
      result.fullReason = runtimeMatches
        ? '本次更新包含启动组件变化，必须下载完整安装包进行更新。'
        : '本次更新包含运行组件变化，必须下载完整安装包进行更新。';
      return result;
    }
  }
  if (platform.hot === undefined) {
    result.fullRequired = true;
    result.fullReason = runtimeMatches
      ? '本次更新暂未提供热更新包，必须下载完整安装包进行更新。'
      : '本次更新包含运行组件变化，必须下载完整安装包进行更新。';
    return result;
  }
  if (!validHotShape(platform.hot)) throw new UntrustedUpdateFeed('Invalid update feed');
  const hot = platform.hot;
  if (!runtimeMatches) {
    result.fullRequired = true;
    result.fullReason = '本次更新包含运行组件变化，必须下载完整安装包进行更新。';
    return result;
  }
  if (hot.version !== info.version) throw new UntrustedUpdateFeed('Invalid update feed');
  result.hot = { ...hot, sha256: hot.sha256.toLowerCase() };
  return result;
}

/** Chromium honors the desktop network configuration. Its fetch URL is not reliable,
 * so small official manifests use observed, synchronously validated redirect hops. */
export function createUpdateFetch(
  network: Pick<Net, 'request' | 'fetch'>,
  options: { session?: Session } = {},
): typeof fetch {
  return (input, init) => {
    const source = input instanceof Request ? input.url : String(input);
    if (source !== feedUrl && source !== releaseApiUrl) {
      const canonical = assetRoutes.map(prefix => prefix && source.startsWith(prefix) ? source.slice(prefix.length) : source)
        .find(value => value.startsWith(REPOSITORY + '/releases/download/v'));
      const version = canonical?.slice((REPOSITORY + '/releases/download/v').length).split('/')[0];
      if (!canonical || !version || !versionPattern.test(version)
          || (canonical !== installerUrl(version) && canonical !== hotUrl(version))) {
        return Promise.reject(new UntrustedUpdateFeed('无效更新下载地址'));
      }
      return network.fetch(input instanceof URL ? input.href : input, { ...init, credentials: 'omit' });
    }
    const signal = init?.signal ?? (input instanceof Request ? AbortSignal.any([input.signal, AbortSignal.timeout(15000)]) : AbortSignal.timeout(15000));
    if (signal?.aborted) return Promise.reject(new DOMException('更新请求已取消', 'AbortError'));
    return new Promise<Response>((resolve, reject) => {
      let request: ReturnType<Net['request']> | undefined;
      let current = new URL(source), redirects = 0, settled = false;
      const trusted = (url: URL) => !url.username && !url.password &&
        (trustedFeedOrigins.has(url.origin) || source === releaseApiUrl && url.origin === 'https://api.github.com');
      const fail = (error: Error = new Error('更新请求暂时无法完成')) => {
        if (settled) return;
        settled = true; signal?.removeEventListener('abort', abort);
        try { request?.abort(); } catch {}
        reject(error);
      };
      const abort = () => fail(new DOMException('更新请求已取消', 'AbortError'));
      try {
        const requestHeaders: Record<string, string> = {
          'User-Agent': 'hongguo-desktop-updater',
          Accept: 'application/vnd.github+json',
        };
        if (init?.headers) {
          const incoming = new Headers(init.headers);
          const ifNoneMatch = safeConditionHeader(incoming.get('if-none-match'));
          const ifModifiedSince = safeConditionHeader(incoming.get('if-modified-since'));
          if (ifNoneMatch) requestHeaders['If-None-Match'] = ifNoneMatch;
          if (ifModifiedSince) requestHeaders['If-Modified-Since'] = ifModifiedSince;
        }
        request = network.request({ url: source, method: 'GET', redirect: 'manual',
          credentials: 'omit', useSessionCookies: false, bypassCustomProtocolHandlers: true,
          headers: requestHeaders, ...(options.session ? { session: options.session } : {}) });
        request.on('error', () => fail());
        // ClientRequest is a writable: GET finish/close may precede the response.
        // Completion belongs to IncomingMessage.end, not request.close.
        request.on('abort', () => fail());
        request.on('redirect', (_status, method, location) => {
          if (settled) return;
          try {
            const next = new URL(location, current);
            if (method !== 'GET' || ++redirects > maxFeedRedirects || !trusted(next)) {
              fail(new UntrustedUpdateFeed('更新来源不可信')); return;
            }
            current = next; request!.followRedirect();
          } catch { fail(new UntrustedUpdateFeed('更新来源不可信')); }
        });
        request.on('response', response => {
          if (settled) return;
          const declared = Number(response.headers['content-length']);
          if (declared > maxFeedBytes) { fail(new Error('更新清单大小异常')); return; }
          const chunks: Buffer[] = []; let bytes = 0;
          response.on('aborted', () => fail());
          response.on('error', () => fail());
          EventEmitter.prototype.on.call(response, 'close', () => { if (!settled) fail(); });
          // Install end before data: subscribing to data can start native streaming.
          response.on('end', () => {
            if (settled) return;
            try {
              const headers = new Headers();
              for (const [key, values] of Object.entries(response.headers)) {
                for (const value of Array.isArray(values) ? values : [values]) headers.append(key, value);
              }
              const body = [204, 205, 304].includes(response.statusCode) ? null : new Uint8Array(Buffer.concat(chunks));
              const result = new Response(body, { status: response.statusCode, statusText: response.statusMessage, headers });
              Object.defineProperties(result, { url: { value: current.href }, redirected: { value: redirects > 0 } });
              settled = true; signal?.removeEventListener('abort', abort); resolve(result);
            } catch { fail(); }
          });
          response.on('data', chunk => {
            if (settled) return;
            bytes += chunk.length;
            if (bytes > maxFeedBytes) { fail(new Error('更新清单大小异常')); return; }
            chunks.push(chunk);
          });
        });
        signal?.addEventListener('abort', abort, { once: true });
        if (signal?.aborted) { abort(); return; }
        request.end();
      } catch { fail(); }
    });
  };
}

export async function readUpdateInfoWithMeta(
  current: string,
  request: typeof fetch = fetch,
  options: ReadUpdateOptions = {},
): Promise<ReadUpdateResult> {
  const allowApiFallback = options.allowApiFallback ?? true;
  const cached = options.cached ? validateCachedUpdateInfo(options.cached, current) : null;
  const conditionHeaders: Record<string, string> = {};
  if (cached) {
    const etag = safeConditionHeader(options.etag);
    const lastModified = safeConditionHeader(options.lastModified);
    if (etag) conditionHeaders['If-None-Match'] = etag;
    if (lastModified) conditionHeaders['If-Modified-Since'] = lastModified;
  }
  try {
    // A download mirror must never decide the expected hash of an executable it serves.
    const init: RequestInit = Object.keys(conditionHeaders).length
      ? { signal: AbortSignal.timeout(15000), headers: conditionHeaders }
      : { signal: AbortSignal.timeout(15000) };
    const response = await request(feedUrl, init);
    if (!trustedFeedOrigins.has(new URL(response.url).origin)) {
      await response.body?.cancel();
      throw new UntrustedUpdateFeed('Invalid update feed origin');
    }
    if (response.status === 304 && cached) {
      await response.body?.cancel();
      return {
        info: cached,
        etag: safeConditionHeader(response.headers.get('etag')) ?? safeConditionHeader(options.etag),
        lastModified: safeConditionHeader(response.headers.get('last-modified')) ?? safeConditionHeader(options.lastModified),
        notModified: true,
      };
    }
    if (isRateLimited(response)) {
      await response.body?.cancel();
      throw new UpdateRateLimitedError(parseRetryAfterMs(response.headers));
    }
    if (!response.ok) { await response.body?.cancel(); throw new Error('Official update feed unavailable'); }
    const feed = await response.json();
    const platform = feed.platforms?.['windows-x86_64'];
    const info: UpdateInfo = {
      available: false,
      version: platform?.version ?? feed.version,
      notes: typeof feed.notes === 'string' ? feed.notes : '',
      url: platform?.url ?? '',
      sha256: platform?.sha256 ?? feed.sha256 ?? '',
    };
    if (!validAsset(info)) throw new UntrustedUpdateFeed('Invalid update feed');
    const parsed = parseUpdatePlatform(info, platform);
    return {
      info: { ...parsed, available: newerVersion(parsed.version, current), sha256: parsed.sha256.toLowerCase() },
      etag: safeConditionHeader(response.headers.get('etag')),
      lastModified: safeConditionHeader(response.headers.get('last-modified')),
      notModified: false,
    };
  } catch (error) {
    if (error instanceof UpdateRateLimitedError) throw error;
    // Invalid origins/hashes fail closed. Only official availability failures may
    // use GitHub API metadata; a mirror never supplies the executable digest.
    if (allowApiFallback && !(error instanceof UntrustedUpdateFeed)) {
      let rateLimited: UpdateRateLimitedError | null = null;
      try {
        const response = await request(releaseApiUrl, { signal: AbortSignal.timeout(10000) });
        if (new URL(response.url).origin === 'https://api.github.com' && isRateLimited(response)) {
          await response.body?.cancel();
          rateLimited = new UpdateRateLimitedError(parseRetryAfterMs(response.headers));
          throw rateLimited;
        }
        if (!response.ok || new URL(response.url).origin !== 'https://api.github.com') {
          await response.body?.cancel(); throw new Error('Official release metadata unavailable');
        }
        const release = await response.json();
        const version = typeof release.tag_name === 'string' && release.tag_name.startsWith('v') ? release.tag_name.slice(1) : '';
        if (!versionPattern.test(version) || release.draft !== false || release.prerelease !== false || !Array.isArray(release.assets)) {
          throw new Error('Invalid official release');
        }
        const matches = release.assets.filter((asset: { name?: unknown } | null) => asset?.name === 'hongguo-' + version + '-setup.exe');
        const asset = matches[0];
        if (matches.length !== 1 || asset.state !== 'uploaded' || !Number.isSafeInteger(asset.size) || asset.size <= 0 || asset.size > maxInstallerBytes ||
            typeof asset.digest !== 'string' || !/^sha256:[a-f0-9]{64}$/i.test(asset.digest)) throw new Error('Invalid official asset');
        const info: UpdateInfo = { available: false, version, notes: typeof release.body === 'string' ? release.body : '',
          url: asset.browser_download_url, sha256: asset.digest.slice(7).toLowerCase() };
        if (!validAsset(info)) throw new Error('Invalid official asset');
        return { info: { ...info, available: newerVersion(info.version, current) }, notModified: false };
      } catch {}
      if (rateLimited) throw rateLimited;
    }
    throw new Error('暂时无法读取 GitHub 更新，请稍后重试');
  }
}

export async function readUpdateInfo(
  current: string,
  request: typeof fetch = fetch,
  options: ReadUpdateOptions = {},
): Promise<UpdateInfo> {
  return (await readUpdateInfoWithMeta(current, request, options)).info;
}

/**
 * 主线路检测失败时改用备用线路再试一次（命中限流时不重试）。
 * 主线路先只读静态 feed，避免备用线路与主线路重复走 API 回退；API 回退留给最后一次尝试。
 */
export async function readUpdateInfoWithFallback(
  current: string,
  primary: typeof fetch,
  fallback: typeof fetch | null,
  options: ReadUpdateOptions = {},
): Promise<ReadUpdateResult> {
  if (!fallback) return readUpdateInfoWithMeta(current, primary, options);
  try {
    return await readUpdateInfoWithMeta(current, primary, { ...options, allowApiFallback: false });
  } catch (error) {
    if (error instanceof UpdateRateLimitedError) throw error;
    return readUpdateInfoWithMeta(current, fallback, options);
  }
}

export interface UpdateInstallerOptions {
  hotRoot?: string;
  confirmRestart?: (version: string) => Promise<void>;
}

export class UpdateInstaller {
  private downloading = false;
  private hotRoot: string;
  private confirmRestart: (version: string) => Promise<void>;

  constructor(
    private directory: string,
    private currentVersion: string,
    private report: (task: UpdateTask) => void,
    private confirmInstall: (file: string) => Promise<void>,
    private request: typeof fetch = fetch,
    options: UpdateInstallerOptions = {},
  ) {
    this.hotRoot = options.hotRoot ?? path.join(path.dirname(directory), 'hot');
    this.confirmRestart = options.confirmRestart ?? (async () => {});
  }

  isDownloading(): boolean {
    return this.downloading;
  }

  async download(info: UpdateInfo) {
    if (this.downloading) throw new Error('正在下载，请稍候');
    if (!validAsset(info)) throw new Error('更新信息不完整，请重新检查更新');
    const hotRequested = info.hot !== undefined;
    if (hotRequested && !validHot(info.hot, info.version)) throw new Error('更新信息不完整，请重新检查更新');
    this.downloading = true;
    const tag = hotRequested ? { hot: true } : {};
    try {
      const latest = await readUpdateInfo(this.currentVersion, this.request);
      if (!latest.available || latest.version !== info.version || latest.url !== info.url
          || latest.sha256 !== info.sha256.toLowerCase()) {
        throw new Error('更新版本已变化，请重新检查更新');
      }
      if (info.hot) {
        const hot = info.hot;
        if (!latest.hot || latest.hot.version !== hot.version || latest.hot.url !== hot.url
            || latest.hot.sha256 !== hot.sha256.toLowerCase() || latest.hot.size !== hot.size
            || latest.hot.protocol !== hot.protocol) {
          throw new Error('更新版本已变化，请重新检查更新');
        }
        await this.downloadHot(hot);
        this.report({ phase: 'done', downloaded: 1, total: 1, hot: true });
        await this.confirmRestart(latest.version);
        return;
      }

      const dest = path.join(this.directory, 'hongguo-update.exe');
      const part = dest + '.part';
      try { await fs.mkdir(this.directory, { recursive: true }); }
      catch { throw new Error('无法写入更新目录，请检查磁盘空间后重试'); }
      let success = false;
      try {
        for (const prefix of assetRoutes) {
          try {
            await this.downloadAsset(prefix + latest.url, latest.sha256, part);
            await fs.rename(part, dest);
            success = true;
            break;
          } catch {
            await fs.rm(part, { force: true });
          }
        }
      } finally {
        await fs.rm(part, { force: true }).catch(() => {});
      }
      if (!success) throw new Error('下载失败，请稍后重试');
      this.report({ phase: 'done', downloaded: 1, total: 1 });
      await this.confirmInstall(dest);
    } catch (error) {
      this.report({
        phase: 'error', downloaded: 0, total: 0,
        error: error instanceof Error ? error.message : hotRequested ? '热更新失败，请稍后重试' : '更新失败，请稍后重试',
        ...tag,
      });
      throw error;
    } finally {
      this.downloading = false;
    }
  }

  private async downloadHot(hot: UpdateHot) {
    const expected = hot.size;
    try { await fs.mkdir(this.directory, { recursive: true }); }
    catch { throw new Error('无法写入更新目录，请检查磁盘空间后重试'); }
    const dest = path.join(this.directory, 'hongguo-hot-' + hot.version + '.zip');
    const part = dest + '.part';
    let success = false;
    try {
      for (const prefix of assetRoutes) {
        try {
          await this.downloadAsset(prefix + hot.url, hot.sha256.toLowerCase(), part, true, expected);
          await fs.rename(part, dest);
          success = true;
          break;
        } catch {
          await fs.rm(part, { force: true });
        }
      }
    } finally {
      await fs.rm(part, { force: true }).catch(() => {});
    }
    if (!success) throw new Error('热更新包下载失败，请稍后重试');
    try {
      await installHotArchive(dest, this.hotRoot, {
        version: hot.version,
        runtimeKey: HOT_RUNTIME_KEY,
        protocol: hot.protocol,
        archiveSha256: hot.sha256.toLowerCase(),
      });
    } finally {
      await fs.rm(dest, { force: true }).catch(() => {});
    }
  }

  private async downloadAsset(url: string, digest: string, part: string, hot = false, expectedSize = 0) {
    const label = hot ? '热更新包' : '安装包';
    const maxBytes = hot ? maxHotBytes : maxInstallerBytes;
    const response = await this.request(url, { signal: AbortSignal.timeout(240000) });
    const declared = Number(response.headers.get('content-length'));
    const total = hot ? expectedSize : Number.isFinite(declared) && declared > 0 ? declared : 0;
    if (!response.ok || !response.body || declared > maxBytes) {
      await response.body?.cancel();
      throw new Error(label + '暂时无法下载');
    }
    let downloaded = 0;
    const hash = createHash('sha256');
    const file = await fs.open(part, 'w').catch(async error => {
      await response.body?.cancel().catch(() => {});
      throw error;
    });
    try {
      for await (const chunk of response.body) {
        downloaded += chunk.length;
        if (downloaded > maxBytes) throw new Error(label + '大小异常');
        await file.writeFile(chunk);
        hash.update(chunk);
        this.report({ phase: 'downloading', downloaded, total, ...(hot ? { hot: true } : {}) });
      }
    } finally {
      await file.close();
    }
    if (hash.digest('hex') !== digest || (total && downloaded !== total)
        || (hot && downloaded !== expectedSize)) throw new Error(label + '校验失败');
  }
}
