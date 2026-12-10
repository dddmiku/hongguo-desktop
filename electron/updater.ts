import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import fs from 'node:fs/promises';
import path from 'node:path';
import type { Net } from 'electron';
import type { UpdateInfo, UpdateTask } from '../shared/contracts';
import { REPOSITORY } from '../shared/meta';

const versionPattern = /^\d+(?:\.\d+){1,3}$/;
const maxInstallerBytes = 300 * 1024 * 1024;
const assetRoutes = ['https://v4.gh-proxy.org/', 'https://gh-proxy.org/', ''];
const feedUrl = REPOSITORY + '/releases/latest/download/latest.json';
const trustedFeedOrigins = new Set(['https://github.com', 'https://release-assets.githubusercontent.com']);
const releaseApiUrl = 'https://api.github.com/repos' + new URL(REPOSITORY).pathname + '/releases/latest';
const maxFeedBytes = 64 * 1024;
const maxFeedRedirects = 5;
class UntrustedUpdateFeed extends Error {}

function installerUrl(version: string) {
  return REPOSITORY + '/releases/download/v' + version + '/hongguo-' + version + '-setup.exe';
}

function validAsset(info: UpdateInfo) {
  return typeof info?.version === 'string' && versionPattern.test(info.version) &&
    info.url === installerUrl(info.version) && typeof info.sha256 === 'string' && /^[a-f0-9]{64}$/i.test(info.sha256);
}

function newerVersion(version: string, current: string) {
  const next = version.split('.').map(Number), previous = current.split('.').map(Number);
  for (let i = 0; i < Math.max(next.length, previous.length); i++) {
    const difference = (next[i] ?? 0) - (previous[i] ?? 0);
    if (difference) return difference > 0;
  }
  return false;
}

/** Chromium honors the desktop network configuration. Its fetch URL is not reliable,
 * so small official manifests use observed, synchronously validated redirect hops. */
export function createUpdateFetch(network: Pick<Net, 'request' | 'fetch'>): typeof fetch {
  return (input, init) => {
    const source = input instanceof Request ? input.url : String(input);
    if (source !== feedUrl && source !== releaseApiUrl) {
      const canonical = assetRoutes.map(prefix => prefix && source.startsWith(prefix) ? source.slice(prefix.length) : source)
        .find(value => value.startsWith(REPOSITORY + '/releases/download/v'));
      const version = canonical?.slice((REPOSITORY + '/releases/download/v').length).split('/')[0];
      if (!canonical || !version || !versionPattern.test(version) || canonical !== installerUrl(version)) {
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
        request = network.request({ url: source, method: 'GET', redirect: 'manual',
          credentials: 'omit', useSessionCookies: false, bypassCustomProtocolHandlers: true,
          headers: { 'User-Agent': 'hongguo-desktop-updater', Accept: 'application/vnd.github+json' } });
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

export async function readUpdateInfo(current: string, request: typeof fetch = fetch): Promise<UpdateInfo> {
  try {
    // A download mirror must never decide the expected hash of an executable it serves.
    const response = await request(feedUrl, { signal: AbortSignal.timeout(15000) });
    if (!trustedFeedOrigins.has(new URL(response.url).origin)) {
      await response.body?.cancel();
      throw new UntrustedUpdateFeed('Invalid update feed origin');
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
    return { ...info, available: newerVersion(info.version, current), sha256: info.sha256.toLowerCase() };
  } catch (error) {
    // Invalid origins/hashes fail closed. Only official availability failures may
    // use GitHub API metadata; a mirror never supplies the executable digest.
    if (!(error instanceof UntrustedUpdateFeed)) {
      try {
        const response = await request(releaseApiUrl, { signal: AbortSignal.timeout(10000) });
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
        return { ...info, available: newerVersion(info.version, current) };
      } catch {}
    }
    throw new Error('暂时无法读取 GitHub 更新，请稍后重试');
  }
}

export class UpdateInstaller {
  private downloading = false;

  constructor(
    private directory: string,
    private currentVersion: string,
    private report: (task: UpdateTask) => void,
    private confirmInstall: (file: string) => Promise<void>,
    private request: typeof fetch = fetch,
  ) {}

  async download(info: UpdateInfo) {
    if (this.downloading) throw new Error('正在下载，请稍候');
    if (!validAsset(info)) throw new Error('更新信息不完整，请重新检查更新');
    this.downloading = true;
    const dest = path.join(this.directory, 'hongguo-update.exe');
    const part = dest + '.part';
    let needsCleanup = false;
    try {
      const latest = await readUpdateInfo(this.currentVersion, this.request);
      if (!latest.available || latest.url !== info.url || latest.sha256 !== info.sha256.toLowerCase()) {
        throw new Error('更新版本已变化，请重新检查更新');
      }
      try { await fs.mkdir(this.directory, { recursive: true }); }
      catch { throw new Error('无法写入更新目录，请检查磁盘空间后重试'); }
      needsCleanup = true;
      let success = false;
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
      if (!success) throw new Error('下载失败，请稍后重试');
      this.report({ phase: 'done', downloaded: 1, total: 1 });
      await this.confirmInstall(dest);
    } catch (error) {
      this.report({ phase: 'error', downloaded: 0, total: 0, error: error instanceof Error ? error.message : '更新失败，请稍后重试' });
      throw error;
    } finally {
      if (needsCleanup) await fs.rm(part, { force: true }).catch(() => {});
      this.downloading = false;
    }
  }

  private async downloadAsset(url: string, digest: string, part: string) {
    const response = await this.request(url, { signal: AbortSignal.timeout(240000) });
    const total = Number(response.headers.get('content-length')) || 0;
    if (!response.ok || !response.body || total > maxInstallerBytes) {
      await response.body?.cancel();
      throw new Error('安装包暂时无法下载');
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
        if (downloaded > maxInstallerBytes) throw new Error('安装包大小异常');
        await file.writeFile(chunk);
        hash.update(chunk);
        this.report({ phase: 'downloading', downloaded, total });
      }
    } finally {
      await file.close();
    }
    if (hash.digest('hex') !== digest || (total && downloaded !== total)) throw new Error('安装包校验失败');
  }
}
