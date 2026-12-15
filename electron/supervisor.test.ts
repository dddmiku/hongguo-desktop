import { EventEmitter } from 'node:events';
import fs from 'node:fs/promises';
import path from 'node:path';
import { beforeEach, afterEach, describe, expect, it, vi } from 'vitest';
import { Supervisor } from './supervisor';

const mocks = vi.hoisted(() => ({ spawn: vi.fn() }));
vi.mock('node:child_process', () => ({ spawn: mocks.spawn }));

class Child extends EventEmitter {
  readonly stdout = new EventEmitter();
  readonly stderr = new EventEmitter();
  readonly stdin = { end: vi.fn() };
  exitCode: number | null = null;
  signalCode: string | null = null;
  constructor(readonly pid: number | undefined) { super(); }
  announce(port: number) { this.stdout.emit('data', Buffer.from(JSON.stringify({ type: 'ready', port }) + '\n')); }
  diagnostic(event: string, extra: Record<string, unknown> = {}) {
    this.stdout.emit('data', Buffer.from(JSON.stringify({ type: 'diagnostic', event, ...extra }) + '\n'));
  }
  exit(code = 0) { this.exitCode = code; this.emit('exit', code); this.emit('close', code); }
}

describe('内容服务进程监督', () => {
  const workers: Child[] = [], killers: Child[] = [];
  const supervisor = () => new Supervisor('service', 'runtime', 'data', {
    startupTimeoutMs: 100, shutdownTimeoutMs: 50, killTimeoutMs: 50,
  });
  const turn = async () => { await Promise.resolve(); await Promise.resolve(); await Promise.resolve(); };
  beforeEach(() => {
    vi.useFakeTimers(); workers.length = 0; killers.length = 0;
    mocks.spawn.mockReset();
    mocks.spawn.mockImplementation((command: string) => {
      const child = new Child(1000 + workers.length + killers.length);
      (command === 'taskkill' ? killers : workers).push(child);
      return child;
    });
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ ok: true }) })));
  });
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

  it('启动超时先关旧stdin，旧进程退出前不会重复启动', async () => {
    const service = supervisor();
    const first = service.start().catch(error => error.message);
    await turn(); await vi.advanceTimersByTimeAsync(100);
    expect(await first).toContain('启动超时');
    expect(workers[0].stdin.end).toHaveBeenCalledTimes(1);
    const second = service.start(); await turn();
    expect(workers).toHaveLength(1);
    workers[0].exit(); await turn();
    expect(workers).toHaveLength(2);
    workers[1].announce(54002); await second;
    await service.request('/health');
    expect(fetch).toHaveBeenCalledWith('http://127.0.0.1:54002/health', expect.any(Object));
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('旧进程迟到的ready和exit不会污染新端口或ready', async () => {
    const service = supervisor();
    const first = service.start().catch(() => {}); await turn();
    await vi.advanceTimersByTimeAsync(100); await first;
    const second = service.start(); workers[0].exit(); await turn();
    workers[1].announce(54002); await second;
    workers[0].announce(54001); workers[0].emit('exit', 1);
    await service.request('/health');
    expect(workers).toHaveLength(2);
    expect(fetch).toHaveBeenLastCalledWith('http://127.0.0.1:54002/health', expect.any(Object));
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('启动错误消费失败promise，旧child退出后可重试', async () => {
    const service = supervisor();
    const first = service.start().catch(error => error.message); await turn();
    workers[0].emit('error', new Error('fixture spawn error')); workers[0].exit(-2);
    expect(await first).toContain('无法启动');
    const second = service.start(); await turn(); workers[1].announce(55002); await second;
    expect(workers).toHaveLength(2);
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('到期只终止自有PID树，收到旧child退出才启动新实例', async () => {
    const service = supervisor();
    const first = service.start().catch(() => {}); await turn();
    await vi.advanceTimersByTimeAsync(100); await first;
    const second = service.start(); await turn(); await vi.advanceTimersByTimeAsync(50);
    expect(killers).toHaveLength(1);
    expect(mocks.spawn).toHaveBeenCalledWith('taskkill', ['/PID', '1000', '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
    killers[0].exit(); await turn(); expect(workers).toHaveLength(1);
    workers[0].exit(); await turn(); workers[1].announce(54002); await second;
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('强制终止也未确认退出时阻止并发新服务', async () => {
    const service = supervisor();
    const first = service.start().catch(() => {}); await turn();
    await vi.advanceTimersByTimeAsync(100); await first;
    const retry = service.start().catch(error => error.message); await turn();
    await vi.advanceTimersByTimeAsync(100);
    expect(await retry).toContain('阻止重复启动'); expect(workers).toHaveLength(1);
    workers[0].exit();
    const recovered = service.start(); await turn(); workers[1].announce(54002); await recovered;
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('stop幂等并等待清理，停止后不再启动', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const first = service.stop(), second = service.stop();
    expect(first).toBe(second); expect(workers[0].stdin.end).toHaveBeenCalledTimes(1);
    workers[0].exit(); await first;
    await expect(service.request('/health')).rejects.toThrow('正在退出'); expect(workers).toHaveLength(1);
  });

  it('spawn在分配PID前失败也能恢复，不发送taskkill', async () => {
    const failed = new Child(undefined);
    mocks.spawn.mockImplementationOnce(() => { workers.push(failed); return failed; });
    const service = supervisor();
    const first = service.start().catch(error => error.message); await turn();
    failed.emit('error', new Error('fixture missing runtime'));
    expect(await first).toContain('无法启动');
    const retry = service.start(); await turn(); workers[1].announce(55002); await retry;
    expect(killers).toHaveLength(0);
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('ready之前退出也清理pending启动，不等待65秒定时器', async () => {
    const service = supervisor();
    const ready = service.start().catch(error => error.message); await turn();
    const stop = service.stop(); workers[0].exit(); await stop;
    expect(await ready).toContain('正在退出');
    expect(vi.getTimerCount()).toBe(0);
  });

  it('并发请求只启动一个服务', async () => {
    const service = supervisor();
    const reads = Promise.all([service.request('/health'), service.request('/account/session')]);
    await turn(); expect(workers).toHaveLength(1);
    workers[0].announce(55001); await reads;
    expect(fetch).toHaveBeenCalledTimes(2);
    const stop = service.stop(); workers[0].exit(); await stop;
  });

  it('重启服务时先等待旧进程退出，再以新代理模式启动并继续请求', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const firstSpawn = mocks.spawn.mock.calls[0][2].env.HG_PROXY_MODE;
    expect(firstSpawn).toBe('direct');
    const restart = service.restart('system'); await turn();
    expect(workers[0].stdin.end).toHaveBeenCalledTimes(1);
    const pending = service.request('/health');
    workers[0].exit();
    for (let i = 0; i < 8; i++) await turn();
    expect(workers).toHaveLength(2);
    expect(mocks.spawn.mock.calls[1][2].env.HG_PROXY_MODE).toBe('system');
    workers[1].announce(54002); await restart; await pending;
    expect(fetch).toHaveBeenLastCalledWith('http://127.0.0.1:54002/health', expect.any(Object));
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('服务退出窗口内的本地网络失败只自动恢复并重试一次', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const fetchMock = vi.fn()
      .mockRejectedValueOnce(Object.assign(new TypeError('fetch failed'), { cause: { code: 'ECONNREFUSED' } }))
      .mockResolvedValueOnce({ ok: true, json: async () => ({ id: 'replacement', phase: 'preparing' }) });
    vi.stubGlobal('fetch', fetchMock);
    workers[0].diagnostic('service_shutting_down');
    const pending = service.request('/media/session', { method: 'POST', body: { episode: 6 } });
    for (let i = 0; i < 6; i++) await turn();
    expect(workers[0].stdin.end).toHaveBeenCalledTimes(1);
    workers[0].exit();
    for (let i = 0; i < 10; i++) await turn();
    expect(workers).toHaveLength(2);
    workers[1].announce(54002);
    await expect(pending).resolves.toEqual({ id: 'replacement', phase: 'preparing' });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenLastCalledWith('http://127.0.0.1:54002/media/session', expect.any(Object));
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('service_exit_0 后的本地网络失败会重启并重试媒体请求', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    let rejectFetch!: (error: unknown) => void;
    const fetchMock = vi.fn()
      .mockImplementationOnce(() => new Promise((_, reject) => { rejectFetch = reject; }))
      .mockResolvedValueOnce({ ok: true, json: async () => ({ id: 'untitled-6', phase: 'preparing' }) });
    vi.stubGlobal('fetch', fetchMock);
    const pending = service.request('/media/session', { method: 'POST', body: { episode: 6 } });
    for (let i = 0; i < 5; i++) await turn();
    expect(fetchMock).toHaveBeenCalledTimes(1);
    workers[0].exit(0);
    rejectFetch(Object.assign(new TypeError('fetch failed'), { cause: { code: 'ECONNREFUSED' } }));
    for (let i = 0; i < 10; i++) await turn();
    expect(workers).toHaveLength(2);
    workers[1].announce(54002);
    await expect(pending).resolves.toEqual({ id: 'untitled-6', phase: 'preparing' });
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenLastCalledWith('http://127.0.0.1:54002/media/session', expect.any(Object));
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('退出窗口恢复后的再次失败不会形成重试风暴', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const failure = Object.assign(new TypeError('fetch failed'), { cause: { code: 'ECONNREFUSED' } });
    const fetchMock = vi.fn().mockRejectedValue(failure);
    vi.stubGlobal('fetch', fetchMock);
    workers[0].diagnostic('service_shutting_down');
    const pending = service.request('/catalog/home').catch(error => error);
    for (let i = 0; i < 6; i++) await turn();
    workers[0].exit();
    for (let i = 0; i < 10; i++) await turn();
    expect(workers).toHaveLength(2);
    workers[1].announce(54002);
    expect(await pending).toBe(failure);
    await turn();
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(workers).toHaveLength(2);
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('健康服务网络失败和媒体任务错误不触发自动重启', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const fetchMock = vi.fn().mockRejectedValueOnce(new TypeError('fetch failed'));
    vi.stubGlobal('fetch', fetchMock);
    await expect(service.request('/catalog/home')).rejects.toThrow('fetch failed');
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(workers).toHaveLength(1);
    workers[0].diagnostic('service_shutting_down');
    fetchMock.mockResolvedValueOnce({
      ok: false, status: 429,
      json: async () => ({ error: { code: 'MEDIA_BUSY', message: '媒体队列已满，请稍后重试' } }),
    });
    await expect(service.request('/media/session', { method: 'POST', body: { episode: 1 } }))
      .rejects.toThrow('媒体队列已满');
    expect(fetchMock).toHaveBeenCalledTimes(2);
    expect(workers[0].stdin.end).not.toHaveBeenCalled();
    fetchMock.mockRejectedValueOnce(new TypeError('fetch failed'));
    await expect(service.request('/media/session/release', { method: 'DELETE' })).rejects.toThrow('fetch failed');
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(workers).toHaveLength(1);
    expect(workers[0].stdin.end).not.toHaveBeenCalled();
    fetchMock.mockRejectedValueOnce(new TypeError('fetch failed'));
    await expect(service.request('/account/login', { method: 'POST', body: { mobile: 'fixture', code: '000000' } }))
      .rejects.toThrow('fetch failed');
    expect(fetchMock).toHaveBeenCalledTimes(4);
    expect(workers).toHaveLength(1);
    expect(workers[0].stdin.end).not.toHaveBeenCalled();
    const stop = service.stop(); workers[0].exit(); await stop;
  });

  it('ready之后仍只记录固定白名单诊断事件', async () => {
    const root = path.join(process.cwd(), '_work');
    await fs.mkdir(root, { recursive: true });
    const directory = await fs.mkdtemp(path.join(root, 'supervisor-'));
    const service = new Supervisor('service', 'runtime', directory, {
      startupTimeoutMs: 100, shutdownTimeoutMs: 50, killTimeoutMs: 50,
    });
    try {
      const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
      workers[0].diagnostic('signer_exit_code_70', { detail: 'must-not-leak' });
      workers[0].diagnostic('user_token_secret');
      workers[0].diagnostic('signer_restarted');
      const file = await service.diagnostics();
      const text = await fs.readFile(file, 'utf8');
      expect(text).toContain('"event":"signer_exit_code_70"');
      expect(text).toContain('"event":"signer_restarted"');
      expect(text).not.toContain('must-not-leak');
      expect(text).not.toContain('user_token_secret');
      const stop = service.stop(); workers[0].exit(); await stop;
    } finally {
      await fs.rm(directory, { recursive: true, force: true });
    }
  });

  it('only fetches converter images for allowlisted HEIC covers with bounded JPEG bytes', async () => {
    const jpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xd9]);
    const fetchMock = vi.fn(async () => new Response(jpeg, { headers: { 'Content-Type': 'image/jpeg; charset=binary' } }));
    vi.stubGlobal('fetch', fetchMock);
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54002); await ready;
    const source = 'https://p3-reading-sign.fqnovelpic.com/asset~tplv:400:0.heic?x-expires=1&x-signature=a%2Bb';
    const image = await service.coverImage(source);
    expect([...image.body]).toEqual([...jpeg]);
    expect(image.contentType).toBe('image/jpeg');
    expect(fetchMock).toHaveBeenLastCalledWith(
      'http://127.0.0.1:54002/catalog/cover?url=' + encodeURIComponent(source),
      expect.objectContaining({
        headers: { Authorization: expect.stringMatching(/^Bearer [a-f0-9]{64}$/) },
        signal: expect.any(AbortSignal),
      }),
    );
    await expect(service.coverImage('https://example.com/a.heic')).rejects.toThrow('封面地址不受支持');
    const stop = service.stop(); workers[0].exit(); await stop;
  });

  it('rejects failed, non-JPEG, declared-oversize and actual-oversize cover responses', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54002); await ready;
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    const source = 'https://p3-reading-sign.fqnovelpic.com/a.heic';
    for (const response of [
      new Response(null, { status: 502 }),
      new Response('{"error":"x"}', { status: 200, headers: { 'Content-Type': 'application/json' } }),
      new Response(new Uint8Array([1]), { headers: { 'Content-Type': 'image/jpeg', 'Content-Length': String(4 * 1024 * 1024 + 1) } }),
    ]) {
      fetchMock.mockResolvedValueOnce(response);
      await expect(service.coverImage(source)).rejects.toThrow('封面加载失败');
    }
    fetchMock.mockResolvedValueOnce(new Response(new Uint8Array(4 * 1024 * 1024 + 1), {
      headers: { 'Content-Type': 'image/jpeg' },
    }));
    await expect(service.coverImage(source)).rejects.toThrow('封面加载失败');
    fetchMock.mockRejectedValueOnce(new Error('network detail should not escape'));
    await expect(service.coverImage(source)).rejects.toThrow('封面加载失败，请稍后重试');
    const stop = service.stop(); workers[0].exit(); await stop;
  });
});
