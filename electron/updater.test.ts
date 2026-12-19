import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { existsSync } from 'node:fs';
import fs from 'node:fs/promises';
import path from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import type { Net } from 'electron';
import { createUpdateFetch, readUpdateInfo, UpdateInstaller } from './updater';
import { REPOSITORY } from '../shared/meta';
import { HOT_PROTOCOL } from '../shared/hot';
import { HOT_RUNTIME_KEY } from '../shared/hot-runtime';
import { makeZip } from './test-zip';

const version = '2.0.0';
const url = REPOSITORY + '/releases/download/v' + version + '/hongguo-' + version + '-setup.exe';
const feedUrl = REPOSITORY + '/releases/latest/download/latest.json';
const apiUrl = 'https://api.github.com/repos' + new URL(REPOSITORY).pathname + '/releases/latest';
const installer = Buffer.from('fixture installer body');
const sha256 = createHash('sha256').update(installer).digest('hex');
const info = { version, url, sha256, available: true, notes: '新版本' };
const hotUrl = REPOSITORY + '/releases/download/v' + version + '/hongguo-hot-' + version + '.zip';

function hotFixture() {
  const files = {
    'out/main.cjs': 'console.log("hot main")',
    'out/preload.cjs': 'preload',
    'dist/index.html': '<div id="root"></div>',
    'service/gateway.py': 'print("gateway")',
    'assets/icon.png': Buffer.from('icon'),
  };
  const manifest = {
    schema: 1, protocol: HOT_PROTOCOL, version, runtimeKey: HOT_RUNTIME_KEY,
    files: Object.fromEntries(Object.entries(files)
      .map(([name, value]) => [name, createHash('sha256').update(value).digest('hex')])),
  };
  const body = makeZip({ 'manifest.json': JSON.stringify(manifest), ...files });
  return { body, sha256: createHash('sha256').update(body).digest('hex') };
}

function hotFeed(hot = hotFixture(), overrides: { runtimeKey?: string; protocol?: number; url?: string; size?: number } = {}) {
  const response = Response.json({
    notes: info.notes,
    platforms: { 'windows-x86_64': {
      ...info, size: installer.length, runtimeKey: overrides.runtimeKey ?? HOT_RUNTIME_KEY,
      hot: {
        protocol: overrides.protocol ?? HOT_PROTOCOL, version, url: overrides.url ?? hotUrl,
        sha256: hot.sha256, size: overrides.size ?? hot.body.length,
      },
    } },
  });
  Object.defineProperty(response, 'url', { value: 'https://release-assets.githubusercontent.com/feed' });
  return response;
}

function feed(origin = 'https://release-assets.githubusercontent.com/feed') {
  const response = Response.json({ notes: info.notes, platforms: { 'windows-x86_64': info } });
  Object.defineProperty(response, 'url', { value: origin });
  return response;
}

class NativeRequest extends EventEmitter {
  aborted = false;
  followed = 0;
  constructor(private run: (request: NativeRequest) => void) { super(); }
  abort() { this.aborted = true; this.emit('close'); }
  followRedirect() { this.followed++; }
  end() { this.run(this); return this; }
}
class NativeResponse extends EventEmitter {
  statusMessage = 'OK';
  constructor(public statusCode = 200, public headers: Record<string, string[]> = {}) { super(); }
}
function nativeNetwork(run: (request: NativeRequest, options: Parameters<Net['request']>[0]) => void) {
  const requests: NativeRequest[] = [];
  const request = vi.fn<Net['request']>(options => {
    const value = new NativeRequest(current => run(current, options)); requests.push(value);
    return value as unknown as ReturnType<Net['request']>;
  });
  const fetch = vi.fn<Net['fetch']>(async () => { throw new Error('unexpected raw download'); });
  return { network: { request, fetch }, requests };
}
function finishNative(request: NativeRequest, value: unknown, status = 200, headers: Record<string, string[]> = {}) {
  const response = new NativeResponse(status, headers);
  request.emit('response', response);
  response.emit('data', Buffer.from(JSON.stringify(value)));
  response.emit('end');
  request.emit('close');
}
function apiRelease() {
  return { tag_name: 'v' + version, draft: false, prerelease: false, body: info.notes,
    assets: [{ name: 'hongguo-' + version + '-setup.exe', state: 'uploaded', size: installer.length,
      digest: 'sha256:' + sha256, browser_download_url: url }] };
}

async function inWorkspace(run: (directory: string) => Promise<void>) {
  const root = path.resolve('_work');
  await fs.mkdir(root, { recursive: true });
  const directory = await fs.mkdtemp(path.join(root, 'updater-test-'));
  try { await run(directory); }
  finally { await fs.rm(directory, { recursive: true, force: true }); }
}

describe('Windows app updates', () => {
  it('reads the current Windows package from the repository feed', async () => {
    const request = vi.fn(async () => feed());
    expect(await readUpdateInfo('1.4.8', request)).toEqual(info);
    expect(request).toHaveBeenCalledExactlyOnceWith(feedUrl, { signal: expect.any(AbortSignal) });
    expect(await readUpdateInfo(version, request)).toEqual({ ...info, available: false });
  });

  it('rejects mirror-origin manifests and cancels their response before trusting an executable hash', async () => {
    const response = feed('https://gh-proxy.org/feed');
    const cancel = vi.spyOn(response.body!, 'cancel');
    await expect(readUpdateInfo('1.4.8', vi.fn(async () => response))).rejects.toThrow('暂时无法读取 GitHub 更新');
    expect(cancel).toHaveBeenCalledOnce();
  });

  it('rejects host lookalikes, insecure feed origins and invalid installer destinations', async () => {
    for (const target of ['https://github.com.example.test/feed', 'http://github.com/feed']) {
      const response = feed(target);
      await expect(readUpdateInfo('1.4.8', vi.fn(async () => response))).rejects.toThrow('暂时无法读取 GitHub 更新');
    }
    const response = Response.json({ platforms: { 'windows-x86_64': { ...info, url: 'https://example.test/setup.exe' } } });
    Object.defineProperty(response, 'url', { value: feedUrl });
    await expect(readUpdateInfo('1.4.8', vi.fn(async () => response))).rejects.toThrow('暂时无法读取 GitHub 更新');
  });

  it('keeps malformed or unavailable official responses as explicit retryable update errors', async () => {
    for (const response of [new Response(null, { status: 403 }), Response.json(null), Response.json({ version: '2.0.0', sha256: 'invalid' })]) {
      Object.defineProperty(response, 'url', { value: feedUrl });
      await expect(readUpdateInfo('1.4.8', vi.fn(async () => response))).rejects.toThrow('暂时无法读取 GitHub 更新');
    }
  });

  it('holds the download lock while checking and awaiting the install decision', () => inWorkspace(async directory => {
    const request = vi.fn<typeof fetch>();
    request.mockResolvedValueOnce(feed()).mockResolvedValueOnce(new Response(installer, { headers: { 'content-length': String(installer.length) } }));
    let finish!: () => void;
    const confirm = vi.fn(() => new Promise<void>(resolve => { finish = resolve; }));
    const update = new UpdateInstaller(directory, '1.4.8', vi.fn(), confirm, request);
    const download = update.download(info);
    await expect(update.download(info)).rejects.toThrow('正在下载');
    await vi.waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
    await expect(update.download(info)).rejects.toThrow('正在下载');
    finish();
    await download;
    expect(await fs.readFile(path.join(directory, 'hongguo-update.exe'))).toEqual(installer);
    expect(existsSync(path.join(directory, 'hongguo-update.exe.part'))).toBe(false);
    expect(request).toHaveBeenCalledTimes(2);
  }));

  it('can retry after the update directory could not be created', () => inWorkspace(async directory => {
    const target = path.join(directory, 'updates');
    const moved = path.join(directory, 'old-file');
    await fs.writeFile(target, 'occupied');
    const request = vi.fn<typeof fetch>();
    request.mockResolvedValueOnce(feed()).mockResolvedValueOnce(feed()).mockResolvedValueOnce(new Response(installer));
    const confirm = vi.fn(async () => {});
    const update = new UpdateInstaller(target, '1.4.8', vi.fn(), confirm, request);
    await expect(update.download(info)).rejects.toThrow('无法写入更新目录');
    await fs.rename(target, moved);
    await update.download(info);
    expect(confirm).toHaveBeenCalledTimes(1);
    expect(await fs.readFile(path.join(target, 'hongguo-update.exe'))).toEqual(installer);
  }));

  it('uses the next route after a mirror fails and writes the complete stream', () => inWorkspace(async directory => {
    const response = new Response(new ReadableStream({ start(controller) {
      controller.enqueue(installer.subarray(0, 7));
      controller.enqueue(installer.subarray(7));
      controller.close();
    } }));
    const request = vi.fn<typeof fetch>();
    request.mockResolvedValueOnce(feed()).mockResolvedValueOnce(new Response(null, { status: 503 })).mockResolvedValueOnce(response);
    const confirm = vi.fn(async () => {});
    const report = vi.fn();
    await new UpdateInstaller(directory, '1.4.8', report, confirm, request).download(info);
    expect(request).toHaveBeenCalledTimes(3);
    expect(report).toHaveBeenCalledWith({ phase: 'downloading', downloaded: 7, total: 0 });
    expect(report).toHaveBeenCalledWith({ phase: 'downloading', downloaded: installer.length, total: 0 });
    expect(await fs.readFile(path.join(directory, 'hongguo-update.exe'))).toEqual(installer);
    expect(confirm).toHaveBeenCalledTimes(1);
  }));
});

describe('Chromium update network boundary', () => {
  it('reads the official feed through observed redirects without relying on Chromium Response.url', async () => {
    const native = nativeNetwork(request => {
      request.emit('redirect', 302, 'GET', REPOSITORY + '/releases/download/v' + version + '/latest.json', {});
      request.emit('redirect', 302, 'GET', 'https://release-assets.githubusercontent.com/feed', {});
      finishNative(request, { notes: info.notes, platforms: { 'windows-x86_64': info } });
    });
    expect(await readUpdateInfo('1.4.8', createUpdateFetch(native.network))).toEqual(info);
    expect(native.requests[0].followed).toBe(2);
    expect(native.network.request).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({
      url: feedUrl, method: 'GET', redirect: 'manual', credentials: 'omit', useSessionCookies: false,
      bypassCustomProtocolHandlers: true,
    }));
    expect(native.network.fetch).not.toHaveBeenCalled();
  });

  it('rejects unsafe redirect origins before following them and never trusts a mirror digest', async () => {
    for (const target of ['https://gh-proxy.org/feed', 'https://github.com.example.test/feed',
      'http://github.com/feed', 'https://not-allowed@github.com/feed', 'https://github.com:4444/feed']) {
      const native = nativeNetwork(request => request.emit('redirect', 302, 'GET', target, {}));
      await expect(readUpdateInfo('1.4.8', createUpdateFetch(native.network))).rejects.toThrow('暂时无法读取 GitHub 更新');
      expect(native.requests[0].followed).toBe(0);
      expect(native.requests[0].aborted).toBe(true);
      expect(native.network.request).toHaveBeenCalledOnce();
      expect(native.network.fetch).not.toHaveBeenCalled();
    }
  });

  it('limits observed official redirects and shares the original cancellation signal', async () => {
    const excessive = nativeNetwork(request => {
      for (let n = 0; n < 6; n++) request.emit('redirect', 302, 'GET', REPOSITORY + '/step-' + n, {});
    });
    await expect(createUpdateFetch(excessive.network)(feedUrl)).rejects.toThrow('来源不可信');
    expect(excessive.requests[0].followed).toBe(5);
    expect(excessive.requests[0].aborted).toBe(true);
    const pending = nativeNetwork(() => {});
    const controller = new AbortController();
    const result = createUpdateFetch(pending.network)(feedUrl, { signal: controller.signal });
    controller.abort();
    await expect(result).rejects.toMatchObject({ name: 'AbortError' });
    expect(pending.requests[0].aborted).toBe(true);
    expect(() => pending.requests[0].emit('error', new Error('late network detail'))).not.toThrow();
    const preAborted = nativeNetwork(() => {});
    await expect(createUpdateFetch(preAborted.network)(feedUrl, { signal: controller.signal })).rejects.toMatchObject({ name: 'AbortError' });
    expect(preAborted.network.request).not.toHaveBeenCalled();
  });

  it('caps declared and streamed official JSON bodies without allocating installer-sized buffers', async () => {
    const declared = nativeNetwork(request => finishNative(request, {}, 200, { 'content-length': ['65537'] }));
    await expect(createUpdateFetch(declared.network)(feedUrl)).rejects.toThrow('大小异常');
    expect(declared.requests[0].aborted).toBe(true);
    const streamed = nativeNetwork(request => {
      const response = new NativeResponse(); request.emit('response', response);
      response.emit('data', Buffer.alloc(65537)); response.emit('end');
    });
    await expect(createUpdateFetch(streamed.network)(feedUrl)).rejects.toThrow('大小异常');
    expect(streamed.requests[0].aborted).toBe(true);
  });

  it('waits for the response body end even if the native request closes first', async () => {
    const native = nativeNetwork(request => {
      const response = new NativeResponse(); request.emit('response', response);
      response.emit('data', Buffer.from(JSON.stringify({ platforms: { 'windows-x86_64': info } })));
      request.emit('close');
      queueMicrotask(() => response.emit('end'));
    });
    expect(await readUpdateInfo('1.4.8', createUpdateFetch(native.network))).toEqual({ ...info, notes: '' });
    expect(native.requests[0].aborted).toBe(false);
    const incomplete = nativeNetwork(request => request.emit('close'));
    const controller = new AbortController();
    const pending = createUpdateFetch(incomplete.network)(feedUrl, { signal: controller.signal });
    controller.abort();
    await expect(pending).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('does not treat a GET writable close before response as a failed network operation', async () => {
    const native = nativeNetwork(request => {
      request.emit('close');
      queueMicrotask(() => finishNative(request, { platforms: { 'windows-x86_64': info } }));
    });
    expect(await readUpdateInfo('1.4.8', createUpdateFetch(native.network))).toEqual({ ...info, notes: '' });
    expect(native.requests[0].aborted).toBe(false);
  });

  it('passes raw mirror bytes to Chromium fetch with credentials omitted, not to the trusted JSON path', async () => {
    const native = nativeNetwork(() => { throw new Error('unexpected JSON request'); });
    const response = new Response(installer);
    native.network.fetch.mockResolvedValueOnce(response);
    const signal = new AbortController().signal;
    expect(await createUpdateFetch(native.network)('https://v4.gh-proxy.org/' + url, { signal })).toBe(response);
    expect(native.network.fetch).toHaveBeenCalledExactlyOnceWith('https://v4.gh-proxy.org/' + url, { signal, credentials: 'omit' });
    expect(native.network.request).not.toHaveBeenCalled();
    await expect(createUpdateFetch(native.network)('https://example.test/setup.exe')).rejects.toThrow('无效更新');
  });

  it('uses only uploaded canonical installer metadata from the official API after feed unavailability', async () => {
    const native = nativeNetwork((request, options) => {
      const target = typeof options === 'string' ? options : options.url;
      finishNative(request, target === feedUrl ? {} : apiRelease(), target === feedUrl ? 503 : 200);
    });
    expect(await readUpdateInfo('1.4.8', createUpdateFetch(native.network))).toEqual(info);
    expect(native.network.request.mock.calls.map(([options]) => typeof options === 'string' ? options : options.url)).toEqual([feedUrl, apiUrl]);
    expect(native.network.fetch).not.toHaveBeenCalled();
  });

  it('keeps rate-limited and malicious official API metadata as explicit update errors', async () => {
    const candidates = [
      { ...apiRelease(), draft: true },
      { ...apiRelease(), prerelease: true },
      { ...apiRelease(), tag_name: 'invalid-version' },
      { ...apiRelease(), assets: [{ ...apiRelease().assets[0], state: 'pending' }] },
      { ...apiRelease(), assets: [{ ...apiRelease().assets[0], digest: undefined }] },
      { ...apiRelease(), assets: [{ ...apiRelease().assets[0], browser_download_url: 'https://example.test/setup.exe' }] },
      { ...apiRelease(), assets: [...apiRelease().assets, ...apiRelease().assets] },
      { ...apiRelease(), assets: [{ ...apiRelease().assets[0], size: 301 * 1024 * 1024 }] },
    ];
    for (const candidate of candidates) {
      const native = nativeNetwork((request, options) => {
        const target = typeof options === 'string' ? options : options.url;
        finishNative(request, target === feedUrl ? {} : candidate, target === feedUrl ? 503 : 200);
      });
      await expect(readUpdateInfo('1.4.8', createUpdateFetch(native.network))).rejects.toThrow('暂时无法读取 GitHub 更新');
      expect(native.network.fetch).not.toHaveBeenCalled();
    }
    const limited = nativeNetwork(request => finishNative(request, {}, 403));
    await expect(readUpdateInfo('1.4.8', createUpdateFetch(limited.network))).rejects.toThrow('暂时无法读取 GitHub 更新');
  });

  it('rejects a non-official API redirect rather than accepting its release fields', async () => {
    const native = nativeNetwork((request, options) => {
      const target = typeof options === 'string' ? options : options.url;
      if (target === feedUrl) finishNative(request, {}, 503);
      else request.emit('redirect', 302, 'GET', 'https://example.test/release', {});
    });
    await expect(readUpdateInfo('1.4.8', createUpdateFetch(native.network))).rejects.toThrow('暂时无法读取 GitHub 更新');
    expect(native.requests[1].followed).toBe(0);
    expect(native.requests[1].aborted).toBe(true);
  });
});

describe('热更新投递', () => {
  it('运行组件与启动协议匹配时提供小体积热更新包', async () => {
    const hot = hotFixture();
    const request = vi.fn(async () => hotFeed(hot));
    const result = await readUpdateInfo('1.4.8', request);
    expect(result).toEqual({
      ...info, available: true, size: installer.length,
      hot: { protocol: HOT_PROTOCOL, version, url: hotUrl, sha256: hot.sha256, size: hot.body.length },
    });
    expect(request).toHaveBeenCalledOnce();
  });

  it('运行组件变化时标记必须下载完整安装包', async () => {
    const hot = hotFixture();
    const result = await readUpdateInfo('1.4.8', vi.fn(async () => hotFeed(hot, { runtimeKey: 'b'.repeat(64) })));
    expect(result.available).toBe(true);
    expect(result.hot).toBeUndefined();
    expect(result.fullRequired).toBe(true);
    expect(result.fullReason).toContain('运行组件变化');
    expect(result.size).toBe(installer.length);
  });

  it('启动加载协议变化时同样要求完整安装', async () => {
    const hot = hotFixture();
    const result = await readUpdateInfo('1.4.8', vi.fn(async () => hotFeed(hot, { protocol: HOT_PROTOCOL + 1 })));
    expect(result.hot).toBeUndefined();
    expect(result.fullRequired).toBe(true);
    expect(result.fullReason).toContain('启动组件变化');
  });

  it('拒绝地址、摘要或大小异常的热更新包且不回退到 API 元数据', async () => {
    const hot = hotFixture();
    for (const response of [
      hotFeed(hot, { url: 'https://example.test/hot.zip' }),
      hotFeed(hot, { size: 65 * 1024 * 1024 }),
    ]) {
      const request = vi.fn(async () => response);
      await expect(readUpdateInfo('1.4.8', request)).rejects.toThrow('暂时无法读取 GitHub 更新');
      expect(request).toHaveBeenCalledOnce();
    }
  });

  it('只允许官方热更新 URL 及其固定镜像前缀', async () => {
    const native = nativeNetwork(() => { throw new Error('unexpected JSON request'); });
    const response = new Response(Buffer.from('hot archive'));
    native.network.fetch.mockResolvedValueOnce(response);
    expect(await createUpdateFetch(native.network)('https://gh-proxy.org/' + hotUrl)).toBe(response);
    expect(native.network.fetch).toHaveBeenCalledExactlyOnceWith('https://gh-proxy.org/' + hotUrl,
      { credentials: 'omit' });
    await expect(createUpdateFetch(native.network)('https://gh-proxy.org/' + REPOSITORY + '/releases/download/v2.0.0/latest.json'))
      .rejects.toThrow('无效更新');
  });

  it('下载并校验热包、切换启动指针，同时保持下载锁直到重启确认完成', () => inWorkspace(async directory => {
    const hot = hotFixture(), updates = path.join(directory, 'updates'), hotRoot = path.join(directory, 'hot');
    const request = vi.fn<typeof fetch>();
    request.mockResolvedValueOnce(hotFeed(hot))
      .mockResolvedValueOnce(new Response(hot.body, { headers: { 'content-length': String(hot.body.length) } }));
    const confirmInstall = vi.fn(async () => {});
    let release!: () => void;
    const confirmRestart = vi.fn(() => new Promise<void>(resolve => { release = resolve; }));
    const report = vi.fn();
    const update = new UpdateInstaller(updates, '1.4.8', report, confirmInstall, request, { hotRoot, confirmRestart });
    const payload = { ...info, size: installer.length,
      hot: { protocol: HOT_PROTOCOL, version, url: hotUrl, sha256: hot.sha256, size: hot.body.length } };
    const task = update.download(payload);
    await vi.waitFor(() => expect(confirmRestart).toHaveBeenCalledWith(version));
    await expect(update.download(payload)).rejects.toThrow('正在下载');
    release();
    await task;
    expect(confirmInstall).not.toHaveBeenCalled();
    expect(report).toHaveBeenCalledWith({ phase: 'downloading', downloaded: hot.body.length, total: hot.body.length, hot: true });
    expect(report).toHaveBeenCalledWith({ phase: 'done', downloaded: 1, total: 1, hot: true });
    expect(existsSync(path.join(updates, 'hongguo-hot-' + version + '.zip'))).toBe(false);
    const pointer = JSON.parse(await fs.readFile(path.join(hotRoot, 'current.json'), 'utf8'));
    expect(pointer.version).toBe(version);
    expect(await fs.readFile(path.join(hotRoot, 'versions', pointer.directory, 'out', 'main.cjs'), 'utf8'))
      .toContain('hot main');
  }));

  it('热更新下载镜像失败后自动尝试下一个允许路由', () => inWorkspace(async directory => {
    const hot = hotFixture(), updates = path.join(directory, 'updates'), hotRoot = path.join(directory, 'hot');
    const request = vi.fn<typeof fetch>();
    request.mockResolvedValueOnce(hotFeed(hot))
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(new Response(hot.body, { headers: { 'content-length': String(hot.body.length) } }));
    const payload = { ...info, size: installer.length,
      hot: { protocol: HOT_PROTOCOL, version, url: hotUrl, sha256: hot.sha256, size: hot.body.length } };
    await new UpdateInstaller(updates, '1.4.8', vi.fn(), vi.fn(async () => {}), request, { hotRoot }).download(payload);
    expect(request.mock.calls.map(([url]) => url)).toEqual([
      feedUrl, 'https://v4.gh-proxy.org/' + hotUrl, 'https://gh-proxy.org/' + hotUrl,
    ]);
    expect(existsSync(path.join(hotRoot, 'current.json'))).toBe(true);
  }));

  it('选择完整安装包时即使官方提供热更新也走原安装流程', () => inWorkspace(async directory => {
    const hot = hotFixture();
    const request = vi.fn<typeof fetch>();
    request.mockResolvedValueOnce(hotFeed(hot))
      .mockResolvedValueOnce(new Response(installer, { headers: { 'content-length': String(installer.length) } }));
    const confirmInstall = vi.fn(async () => {});
    await new UpdateInstaller(directory, '1.4.8', vi.fn(), confirmInstall, request,
      { hotRoot: path.join(directory, 'hot'), confirmRestart: vi.fn(async () => {}) }).download(info);
    expect(confirmInstall).toHaveBeenCalledWith(path.join(directory, 'hongguo-update.exe'));
    expect(existsSync(path.join(directory, 'hot', 'current.json'))).toBe(false);
  }));

  it('检查更新后热包摘要变化会拒绝继续安装', () => inWorkspace(async directory => {
    const first = hotFixture(), second = hotFixture();
    const files = { 'out/main.cjs': 'console.log("changed")', 'out/preload.cjs': 'preload',
      'dist/index.html': '<div id="root"></div>', 'service/gateway.py': 'print("gateway")' };
    const changedManifest = {
      schema: 1, protocol: HOT_PROTOCOL, version, runtimeKey: HOT_RUNTIME_KEY,
      files: Object.fromEntries(Object.entries(files)
        .map(([name, value]) => [name, createHash('sha256').update(value).digest('hex')])),
    };
    second.body = makeZip({ 'manifest.json': JSON.stringify(changedManifest), ...files });
    second.sha256 = createHash('sha256').update(second.body).digest('hex');
    const request = vi.fn<typeof fetch>().mockResolvedValueOnce(hotFeed(second));
    const payload = { ...info, size: installer.length,
      hot: { protocol: HOT_PROTOCOL, version, url: hotUrl, sha256: first.sha256, size: first.body.length } };
    await expect(new UpdateInstaller(path.join(directory, 'updates'), '1.4.8', vi.fn(), vi.fn(async () => {}),
      request, { hotRoot: path.join(directory, 'hot') }).download(payload)).rejects.toThrow('更新版本已变化');
    expect(request).toHaveBeenCalledTimes(1);
  }));

  it('拒绝被篡改或不受支持的热更新信息且不访问网络', async () => {
    const request = vi.fn<typeof fetch>();
    for (const hot of [
      { protocol: HOT_PROTOCOL, version, url: 'https://example.test/hot.zip', sha256: 'a'.repeat(64), size: 100 },
      { protocol: HOT_PROTOCOL, version, url: hotUrl, sha256: 'not-a-digest', size: 100 },
      { protocol: HOT_PROTOCOL + 1, version, url: hotUrl, sha256: 'a'.repeat(64), size: 100 },
    ]) {
      await expect(new UpdateInstaller('_work/unused', '1.4.8', vi.fn(), vi.fn(async () => {}), request)
        .download({ ...info, hot })).rejects.toThrow('更新信息不完整');
    }
    expect(request).not.toHaveBeenCalled();
  });
});
