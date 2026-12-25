/**
 * 红果桌面：本地服务掉线、重启与播放诊断回归。
 * 参考：electron/supervisor.ts 的启动、退出、请求与诊断边界。
 * 流程：模拟 ChildProcess 和本机 fetch → 注入管道错误、重启、错峰断线及晚到响应 → 核验代际隔离、重试上限和脱敏事件。
 * 运行：node node_modules/vitest/vitest.mjs run electron/supervisor.test.ts；依赖 Node 与 Vitest，不启动真实服务或访问公网。
 */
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
  readonly stdin = Object.assign(new EventEmitter(), { end: vi.fn() });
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
  const socketFailure = () => Object.assign(new TypeError('terminated'), { cause: { code: 'UND_ERR_SOCKET' } });
  const createMedia = { method: 'POST', body: { episode: 6 } };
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
  afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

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

  it('子进程关闭期间各管道的异步 error 不会抛出主进程，迟到的错误也会被消费', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const stop = service.stop();
    const brokenPipe = Object.assign(new Error('fixture pipe error'), { code: 'EPIPE' });
    for (const pipe of [workers[0].stdin, workers[0].stdout, workers[0].stderr]) {
      expect(() => pipe.emit('error', brokenPipe)).not.toThrow();
    }
    workers[0].exit(); await stop;
    expect(() => workers[0].stdin.emit('error', brokenPipe)).not.toThrow();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('ready 之前 stdout 损坏会立即结束启动而非卡到超时', async () => {
    const service = supervisor();
    const pending = service.start().catch((error: Error) => error.message); await turn();
    workers[0].stdout.emit('error', new Error('fixture pipe error'));
    expect(workers[0].stdin.end).toHaveBeenCalledOnce();
    workers[0].exit(1);
    expect(await pending).toContain('内容服务');
    expect(vi.getTimerCount()).toBe(0);
    await service.stop();
  });

  it('媒体请求等待 ready 时服务立即退出，只对新端口发送一次，不请求 0 端口', async () => {
    const service = supervisor();
    const pending = service.request('/media/session', createMedia); await turn();
    workers[0].announce(54001); workers[0].exit(1);
    for (let i = 0; i < 6; i++) await turn();
    expect(fetch).not.toHaveBeenCalled();
    expect(workers).toHaveLength(2);
    workers[1].announce(54002); await pending;
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(new URL(String(vi.mocked(fetch).mock.calls[0][0])).port).toBe('54002');
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('连续两次 ready 后立即退出会有界失败，不会循环启动或请求 0 端口', async () => {
    const service = supervisor();
    const pending = service.request('/media/session', createMedia).catch((error: Error) => error.message); await turn();
    workers[0].announce(54001); workers[0].exit(1);
    for (let i = 0; i < 6; i++) await turn();
    expect(workers).toHaveLength(2);
    workers[1].announce(54002); workers[1].exit(1);
    expect(await pending).toContain('内容服务');
    expect(fetch).not.toHaveBeenCalled();
    expect(workers).toHaveLength(2);
    await service.stop();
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

  it('冷启动等待 ready 时发生重启，只在新实例上发送一次待发的媒体请求', async () => {
    const service = supervisor();
    const pending = service.request('/media/session', createMedia).catch(() => null);
    await turn();
    const restarting = service.restart('system'); await turn();
    workers[0].exit(0); await vi.advanceTimersByTimeAsync(0);
    expect(workers).toHaveLength(2); expect(fetch).not.toHaveBeenCalled();
    workers[1].announce(54002); await restarting;
    await expect(pending).resolves.toEqual({ ok: true });
    expect(fetch).toHaveBeenCalledExactlyOnceWith('http://127.0.0.1:54002/media/session', expect.any(Object));
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('冷启动被重启打断后关闭，不再发送待发请求或创建新实例', async () => {
    const service = supervisor();
    const pending = service.request('/media/session', createMedia).catch(() => null);
    await turn();
    const restarting = service.restart('system').catch(() => null); await turn();
    const stop = service.stop(); workers[0].exit(0);
    await Promise.all([stop, restarting]); await expect(pending).resolves.toBeNull();
    expect(workers).toHaveLength(1); expect(fetch).not.toHaveBeenCalled(); expect(vi.getTimerCount()).toBe(0);
  });

  it('重启超时不会复用失效 ready，旧进程迟到退出后可再次创建媒体任务', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const restarting = service.restart('direct').catch((error: Error) => error.message);
    await vi.advanceTimersByTimeAsync(100);
    expect(await restarting).toContain('阻止重复启动');
    await expect(service.request('/media/session', createMedia)).rejects.toThrow('阻止重复启动');
    expect(workers).toHaveLength(1);
    expect(fetch).not.toHaveBeenCalled();
    workers[0].exit(1);
    const pending = service.request('/media/session', createMedia); await turn();
    expect(workers).toHaveLength(2);
    workers[1].announce(54002); await pending;
    expect(new URL(String(vi.mocked(fetch).mock.calls[0][0])).port).toBe('54002');
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('启动超时且清理也超时，晚退回调会解除失败的清理锁', async () => {
    const service = supervisor();
    const first = service.start().catch((error: Error) => error.message);
    await vi.advanceTimersByTimeAsync(200);
    expect(await first).toContain('启动超时');
    workers[0].exit(1);
    const second = service.start().catch((error: Error) => error.message); await turn();
    expect(workers).toHaveLength(2);
    workers[1].announce(54002); expect(await second).toBeUndefined();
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

  it('本机 socket 报错先于子进程 exit 一轮时，确认旧实例退出后补发一次媒体创建', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    vi.mocked(fetch).mockImplementationOnce(async () => {
      setImmediate(() => workers[0].exit(1));
      throw socketFailure();
    });
    const pending = service.request('/media/session', createMedia).catch(() => null);
    await vi.advanceTimersByTimeAsync(1);
    expect(workers).toHaveLength(2);
    workers[1].announce(54002);
    await expect(pending).resolves.toEqual({ ok: true });
    expect(fetch).toHaveBeenCalledTimes(2);
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('同一实例的并发媒体请求只等待一个短退出窗口，毫秒级迟到的 exit 只触发一次启动', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const count = 12;
    const requests = Array.from({ length: count }, (_, i) => {
      vi.mocked(fetch).mockRejectedValueOnce(socketFailure());
      return service.request('/media/session/' + i).catch(() => null);
    });
    await vi.advanceTimersByTimeAsync(10);
    expect(workers[0].listenerCount('exit')).toBe(2); // 常驻退出处理器 + 共用的一次性监听器
    expect(workers).toHaveLength(1);
    workers[0].exit(1); await vi.advanceTimersByTimeAsync(1);
    expect(workers).toHaveLength(2);
    workers[1].announce(54002);
    expect((await Promise.all(requests)).every(Boolean)).toBe(true);
    expect(fetch).toHaveBeenCalledTimes(count * 2);
    expect(vi.getTimerCount()).toBe(0);
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('相隔 49ms 的断线独立计时：先到的 50ms 到期，后到的仍可收到退出通知', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const failure = socketFailure();
    vi.mocked(fetch).mockRejectedValueOnce(failure).mockRejectedValueOnce(failure);
    let firstSettled = false;
    const first = service.request('/media/session', createMedia).catch(error => { firstSettled = true; return error; });
    await vi.advanceTimersByTimeAsync(49);
    const second = service.request('/media/session', createMedia).catch(() => null);
    await vi.advanceTimersByTimeAsync(0);
    expect(workers[0].listenerCount('exit')).toBe(2); expect(firstSettled).toBe(false);
    await vi.advanceTimersByTimeAsync(2);
    expect(firstSettled).toBe(true); expect(await first).toBe(failure);
    workers[0].exit(1); await vi.advanceTimersByTimeAsync(1);
    expect(workers).toHaveLength(2); workers[1].announce(54002);
    await expect(second).resolves.toEqual({ ok: true });
    expect(fetch).toHaveBeenCalledTimes(3); expect(vi.getTimerCount()).toBe(0);
    expect(workers[0].listenerCount('exit')).toBe(1);
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('本机 socket 错误后 50ms 内没有退出证据时不重启、不重发、不残留监听器', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const failure = socketFailure();
    vi.mocked(fetch).mockRejectedValueOnce(failure);
    const pending = service.request('/media/session', createMedia).catch(error => error);
    await vi.advanceTimersByTimeAsync(50);
    expect(await pending).toBe(failure);
    expect(workers[0].listenerCount('exit')).toBe(1);
    expect(workers).toHaveLength(1);
    expect(fetch).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
    const stop = service.stop(); workers[0].exit(); await stop;
  });

  it('等待退出信号时用户关闭客户端，不重发媒体任务', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const failure = socketFailure();
    vi.mocked(fetch).mockRejectedValueOnce(failure);
    const pending = service.request('/media/session', createMedia).catch(error => error);
    await vi.advanceTimersByTimeAsync(10);
    const stop = service.stop(); workers[0].exit(); await stop;
    expect(await pending).toBe(failure);
    expect(workers).toHaveLength(1);
    expect(fetch).toHaveBeenCalledOnce();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('旧实例退出时，参数异常、超时、取消和非媒体写入均不触发补发', async () => {
    for (const [route, method, failure] of [
      ['/media/session', 'POST', new TypeError('bad request')],
      ['/media/session', 'POST', Object.assign(new TypeError('fetch failed'), { cause: { code: 'ETIMEDOUT' } })],
      ['/media/session', 'POST', new DOMException('cancelled', 'AbortError')],
      ['/media/session/fixture', 'DELETE', socketFailure()],
      ['/account/favorite', 'POST', socketFailure()],
    ] as const) {
      const service = supervisor();
      const ready = service.start(); await turn();
      const worker = workers.at(-1)!; worker.announce(54001); await ready;
      const before = workers.length;
      vi.mocked(fetch).mockClear().mockImplementationOnce(async () => {
        worker.exit(1); throw failure;
      });
      const pending = service.request(route, {method}).catch(error => error);
      await vi.advanceTimersByTimeAsync(50);
      expect(workers).toHaveLength(before);
      expect(await pending).toBe(failure);
      expect(fetch).toHaveBeenCalledOnce();
      await service.stop();
    }
  });

  it('收到响应头后读媒体响应中断，迟到的退出信号确认后只补发一次创建请求', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const response = new Response(null, { status: 200 });
    vi.spyOn(response, 'json').mockImplementationOnce(async () => {
      setTimeout(() => workers[0].exit(1), 10); throw socketFailure();
    });
    vi.mocked(fetch).mockResolvedValueOnce(response);
    const pending = service.request('/media/session', createMedia).catch(() => null);
    await vi.advanceTimersByTimeAsync(11);
    expect(workers).toHaveLength(2);
    workers[1].announce(54002);
    await expect(pending).resolves.toEqual({ ok: true });
    expect(vi.mocked(fetch).mock.calls.map(([target]) => new URL(String(target)).port)).toEqual(['54001', '54002']);
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it.each(['/media/session', '/media/session/old'])('已退出实例的 %s 有效响应晚到，不交付失效会话或打断先启动的新服务', async route => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    let release!: () => void;
    const body = new Promise<void>(resolve => { release = resolve; });
    const old = new Response(null, { status: 200 });
    vi.spyOn(old, 'json').mockImplementationOnce(async () => { await body; return { id:'old', phase:'complete' }; });
    // 心跳仅重读同一个会话，创建操作才允许服务分配新 ID。
    const fresh = { id:route === '/media/session' ? 'fresh' : 'old', phase:'ready' };
    vi.mocked(fetch).mockResolvedValueOnce(old).mockResolvedValueOnce(Response.json(fresh));
    const pending = service.request(route, route === '/media/session' ? createMedia : {});
    await vi.advanceTimersByTimeAsync(0); expect(old.json).toHaveBeenCalledOnce();
    workers[0].exit(1);
    const restarted = service.start(); await turn(); workers[1].announce(54002); await restarted;
    release();
    await expect(pending).resolves.toEqual(fresh);
    expect(vi.mocked(fetch).mock.calls.map(([input]) => new URL(String(input)).port)).toEqual(['54001', '54002']);
    expect(workers).toHaveLength(2); expect(workers[1].stdin.end).not.toHaveBeenCalled();
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('响应体解析期间开始重启，旧实例有效会话不交付并在新实例只补发一次', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    let release!: () => void;
    const body = new Promise<void>(resolve => { release = resolve; });
    const old = new Response(null, { status: 200 });
    vi.spyOn(old, 'json').mockImplementationOnce(async () => { await body; return { id:'old', phase:'complete' }; });
    const fresh = { id:'fresh', phase:'ready' };
    vi.mocked(fetch).mockResolvedValueOnce(old).mockResolvedValueOnce(Response.json(fresh));
    const pending = service.request('/media/session', createMedia);
    await vi.advanceTimersByTimeAsync(0);
    expect(old.json).toHaveBeenCalledOnce();
    const restarting = service.restart('system'); await turn();
    expect(workers).toHaveLength(1); expect(workers[0].stdin.end).toHaveBeenCalledOnce();
    release();
    let settled = false;
    void pending.then(() => { settled = true; }, () => { settled = true; });
    for (let i = 0; i < 4; i++) await turn();
    expect(settled).toBe(false);
    expect(fetch).toHaveBeenCalledOnce();
    workers[0].exit(0);
    for (let i = 0; i < 8; i++) await turn();
    expect(workers).toHaveLength(2);
    workers[1].announce(54002); await restarting;
    await expect(pending).resolves.toEqual(fresh);
    expect(vi.mocked(fetch).mock.calls.map(([target]) => new URL(String(target)).port)).toEqual(['54001', '54002']);
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('响应体解析期间开始关闭，旧服务有效会话不交付且不补发', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    let release!: () => void;
    const body = new Promise<void>(resolve => { release = resolve; });
    const old = new Response(null, { status: 200 });
    vi.spyOn(old, 'json').mockImplementationOnce(async () => { await body; return { id:'old', phase:'ready' }; });
    vi.mocked(fetch).mockResolvedValueOnce(old);
    const pending = service.request('/media/session', createMedia).catch((error: Error) => error);
    await vi.advanceTimersByTimeAsync(0);
    const stop = service.stop();
    release();
    await expect(pending).resolves.toMatchObject({ message: '客户端正在退出' });
    expect(fetch).toHaveBeenCalledOnce();
    expect(workers).toHaveLength(1);
    workers[0].exit(0); await stop;
    expect(fetch).toHaveBeenCalledOnce();
  });

  it('连续两代都在发送有效媒体响应后退出，不交付任一过期响应，也不创建第三代', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    vi.mocked(fetch).mockImplementation(async () => {
      workers.at(-1)!.exit(1);
      return Response.json({ id:'old', phase:'preparing' });
    });
    const pending = service.request('/media/session', createMedia).catch(() => null);
    await vi.advanceTimersByTimeAsync(0);
    expect(workers).toHaveLength(2); workers[1].announce(54002);
    await expect(pending).resolves.toBeNull(); expect(fetch).toHaveBeenCalledTimes(2);
    expect(workers).toHaveLength(2); await service.stop();
  });

  it('旧实例响应虽晚到，HTTP 失败、业务错误、取消、普通写入和释放均不补发', async () => {
    for (const [route, method, status, phase] of [
      ['/media/session','POST',503,'ready'], ['/media/session','POST',200,'error'],
      ['/media/session','POST',200,'cancelled'], ['/account/progress','POST',200,'ready'],
      ['/media/session/old','DELETE',200,'complete'],
    ] as const) {
      const service = supervisor(), ready = service.start(); await turn();
      const worker = workers.at(-1)!; worker.announce(54001); await ready;
      vi.mocked(fetch).mockClear().mockImplementationOnce(async () => {
        worker.exit(1); return Response.json({ id:'old', phase }, { status });
      });
      const pending = service.request(route, {method}).catch(() => null);
      await vi.advanceTimersByTimeAsync(0);
      expect(workers.at(-1)).toBe(worker); expect(fetch).toHaveBeenCalledOnce();
      await expect(pending).resolves.toEqual(status === 200 ? { id:'old', phase } : null);
      await service.stop();
    }
  });

  it('关闭过程收到旧服务成功响应也不交付失效会话，不重启、不补发', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    vi.mocked(fetch).mockImplementationOnce(async () => {
      const stop = service.stop(); workers[0].exit(0); await stop;
      return Response.json({ id:'old', phase:'ready' });
    });
    await expect(service.request('/media/session', createMedia)).rejects.toThrow('正在退出');
    expect(workers).toHaveLength(1); expect(fetch).toHaveBeenCalledOnce();
  });

  it('等待 socket 对应进程退出期间请求本身超时，不补发', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const controller = new AbortController();
    vi.spyOn(AbortSignal, 'timeout').mockReturnValueOnce(controller.signal);
    vi.mocked(fetch).mockRejectedValueOnce(socketFailure());
    const pending = service.request('/media/session', createMedia).catch(() => null);
    await vi.advanceTimersByTimeAsync(10); controller.abort(new DOMException('timeout','TimeoutError'));
    workers[0].exit(1); await vi.advanceTimersByTimeAsync(0);
    expect(workers).toHaveLength(1); expect(fetch).toHaveBeenCalledOnce();
    await expect(pending).resolves.toBeNull(); await service.stop();
  });

  it('旧 socket 晚报错只复用已经就绪的新服务，补发沿用原超时信号', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    let rejectSocket!: (error: Error) => void;
    vi.mocked(fetch).mockImplementationOnce(() => new Promise<Response>((_, reject) => { rejectSocket = reject; }));
    const pending = service.request('/media/session', createMedia);
    await vi.advanceTimersByTimeAsync(0); workers[0].exit(1);
    const restarted = service.start(); await turn(); workers[1].announce(54002); await restarted;
    rejectSocket(socketFailure()); await expect(pending).resolves.toEqual({ ok:true });
    const calls = vi.mocked(fetch).mock.calls;
    expect(calls.map(([target]) => new URL(String(target)).port)).toEqual(['54001', '54002']);
    expect(calls[1][1]?.signal).toBe(calls[0][1]?.signal);
    expect(workers).toHaveLength(2); expect(workers[1].stdin.end).not.toHaveBeenCalled();
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('等待替代服务 ready 过程中原媒体请求超时，新服务保持可用但不接收过期请求', async () => {
    const service = supervisor();
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    const controller = new AbortController();
    vi.spyOn(AbortSignal, 'timeout').mockReturnValueOnce(controller.signal);
    vi.mocked(fetch).mockImplementationOnce(async () => { workers[0].exit(1); throw socketFailure(); });
    const pending = service.request('/media/session', createMedia).catch(error => error);
    await vi.advanceTimersByTimeAsync(0); expect(workers).toHaveLength(2);
    controller.abort(new DOMException('timeout','TimeoutError')); workers[1].announce(54002);
    await expect(pending).resolves.toMatchObject({ name:'TimeoutError' }); expect(fetch).toHaveBeenCalledOnce();
    await expect(service.request('/health')).resolves.toEqual({ ok:true });
    expect(workers).toHaveLength(2); expect(fetch).toHaveBeenCalledTimes(2);
    const stop = service.stop(); workers[1].exit(); await stop;
  });

  it('进程尚在、响应格式错误、HTTP 失败、取消或非媒体写入均不因读 body 失败而重试', async () => {
    for (const [route, method, ok, error, exited] of [
      ['/media/session', 'POST', true, socketFailure(), false],
      ['/media/session', 'POST', true, new SyntaxError('invalid json'), true],
      ['/media/session', 'POST', false, socketFailure(), true],
      ['/media/session', 'POST', true, new DOMException('cancel', 'AbortError'), true],
      ['/media/session/fixture', 'DELETE', true, socketFailure(), true],
      ['/account/favorite', 'POST', true, socketFailure(), true],
    ] as const) {
      const service = supervisor();
      const ready = service.start(); await turn();
      const worker = workers.at(-1)!; worker.announce(54001); await ready;
      const before = workers.length;
      const response = new Response(null, { status: ok ? 200 : 500 });
      vi.spyOn(response, 'json').mockImplementationOnce(async () => {
        if (exited) worker.exit(1); throw error;
      });
      vi.mocked(fetch).mockClear().mockResolvedValueOnce(response);
      const pending = service.request(route, { method }).catch((error: Error) => error.name);
      await vi.advanceTimersByTimeAsync(50);
      expect(workers).toHaveLength(before);
      expect(await pending).toBe('ContentRequestError');
      expect(fetch).toHaveBeenCalledTimes(1);
      const stop = service.stop(); if (!exited) worker.exit(); await stop;
    }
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

  it('服务正常结束不误报故障，因信号退出才记录异常', async () => {
    const diagnostic = vi.fn();
    const service = new Supervisor('service', 'runtime', 'data', { diagnostic });
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    workers[0].diagnostic('service_shutting_down');
    workers[0].diagnostic('signer_exit_code_0');
    workers[0].exit(0);
    expect(diagnostic).not.toHaveBeenCalled();
    const again = service.start(); await turn(); workers[1].announce(54002); await again;
    workers[1].diagnostic('signer_exit_code_0');
    workers[1].exit(0);
    expect(diagnostic).not.toHaveBeenCalled();
    const restarted = service.start(); await turn(); workers[2].announce(54003); await restarted;
    workers[2].signalCode = 'SIGTERM'; workers[2].emit('exit', null, 'SIGTERM');
    expect(diagnostic).toHaveBeenCalledExactlyOnceWith({ stage:'lifecycle', action:'failed', reason:'transport-failed' });
    await service.stop();
  });

  it('播放追踪仅收到受控签名状态与意外服务退出枚举，主动重启和关闭不报故障', async () => {
    const diagnostic = vi.fn();
    const service = new Supervisor('service', 'runtime', 'data', { diagnostic });
    const ready = service.start(); await turn(); workers[0].announce(54001); await ready;
    workers[0].diagnostic('signer_exit_code_70', { detail: 'fixture-private' });
    workers[0].diagnostic('signer_restart_failed_runtime_error');
    workers[0].diagnostic('signer_unavailable');
    workers[0].diagnostic('signer_restarted');
    workers[0].diagnostic('signer_unexpected_1234');
    workers[0].exit(12345);
    const failed = { stage: 'signer', action: 'failed', reason: 'unknown' };
    expect(diagnostic.mock.calls.map(([event]) => event)).toEqual([
      failed, failed, failed, { stage: 'signer', action: 'recovered', reason: 'healthy' },
      { stage: 'lifecycle', action: 'failed', reason: 'transport-failed' },
    ]);
    const restarted = service.start(); await turn(); workers[1].announce(54002); await restarted;
    workers[0].diagnostic('signer_unavailable'); workers[0].emit('exit', 1);
    const restart = service.restart('system'); await turn(); workers[1].exit(0);
    for (let i = 0; i < 8; i++) await turn();
    workers[2].announce(54003); await restart;
    const stop = service.stop(); workers[2].diagnostic('signer_exit_signal_9'); workers[2].exit(0); await stop;
    expect(diagnostic).toHaveBeenCalledTimes(5);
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
