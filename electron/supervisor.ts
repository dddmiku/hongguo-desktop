/**
 * 红果桌面：监督本地内容服务，隔离进程故障与播放请求。
 * 参考：electron/main.ts 调用约定、shared/playback-diagnostics.ts 事件白名单。
 * 流程：等待 ready → 核对进程与端口 → 发送本机请求 → 确认媒体响应仍属于有效进程，必要时只恢复一次；只上报固定诊断枚举。
 * 依赖：Electron 主进程中的 Node、随包 Python；构造参数指定服务、运行时、数据目录和可选超时、代理与诊断回调。
 */
import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import path from 'node:path';
import fs from 'node:fs/promises';
import { APP_VERSION } from '../shared/meta';
import type {PlaybackTraceInput} from '../shared/playback-diagnostics';
import { isCoverUrl } from '../shared/cover-url';
import type { ProxyMode } from '../shared/contracts';

type SupervisorOptions = { startupTimeoutMs?: number; shutdownTimeoutMs?: number; killTimeoutMs?: number; proxyMode?: ProxyMode; diagnostic?:(event:PlaybackTraceInput)=>unknown };
const MAX_COVER_BYTES = 4 * 1024 * 1024;
const SOCKET_EXIT_GRACE_MS = 50;
class ContentRequestError extends Error {
  constructor(message:string,readonly kind:'http'|'protocol',readonly status:number,readonly code:string){super(message);this.name='ContentRequestError';}
}

export class Supervisor {
  private child?: ChildProcessWithoutNullStreams;
  private port = 0;
  private token = randomBytes(32).toString('hex');
  private ready?: Promise<void>;
  private teardown?: Promise<void>;
  private stopTask?: Promise<void>;
  private closing = new WeakMap<ChildProcessWithoutNullStreams, Promise<void>>();
  private exitChecks = new WeakMap<ChildProcessWithoutNullStreams, Promise<void>>();
  private draining = new WeakSet<ChildProcessWithoutNullStreams>();
  private generation = 0;
  private stopping = false;
  private restarting?: Promise<void>;
  private logLines: string[] = [];
  private startupTimeoutMs: number;
  private shutdownTimeoutMs: number;
  private killTimeoutMs: number;
  private proxyMode: ProxyMode;
  private diagnostic:SupervisorOptions['diagnostic'];
  private requestGeneration=0;

  constructor(private root: string, private runtime: string, private data: string, options: SupervisorOptions = {}) {
    this.startupTimeoutMs = options.startupTimeoutMs ?? 65000;
    this.shutdownTimeoutMs = options.shutdownTimeoutMs ?? 5000;
    this.killTimeoutMs = options.killTimeoutMs ?? 5000;
    this.proxyMode = options.proxyMode === 'system' ? 'system' : 'direct';
    this.diagnostic=options.diagnostic;
  }

  private log(event: string) {
    this.logLines.push(JSON.stringify({ at: new Date().toISOString(), event }));
    this.logLines = this.logLines.slice(-300);
  }

  private trace(event: PlaybackTraceInput) {
    try { this.diagnostic?.(event); } catch { /* 诊断观察者不能阻断服务清理或请求。 */ }
  }

  private exited(child: ChildProcessWithoutNullStreams) {
    return child.exitCode !== null || child.signalCode !== null;
  }

  async start(): Promise<void> {
    if (this.restarting) await this.restarting;
    return this.startUnlocked();
  }

  private async startUnlocked(): Promise<void> {
    if (this.stopping) throw new Error('客户端正在退出');
    if (this.ready) return this.ready;
    const generation = ++this.generation;
    const attempt = this.launch(generation, this.proxyMode);
    this.ready = attempt;
    try { await attempt; }
    catch (error) { if (this.ready === attempt) this.ready = undefined; throw error; }
  }

  private async launch(generation: number, proxyMode: ProxyMode): Promise<void> {
    // 失败的 ready 可以重试，但旧进程的退出必须先得到确认。
    if (this.child && this.exited(this.child)) { this.child = undefined; this.teardown = undefined; }
    await this.teardown;
    if (this.stopping) throw new Error('客户端正在退出');
    if (this.generation !== generation) throw new Error('内容服务配置已变更');
    if (this.child) await this.closeChild(this.child);
    if (this.generation !== generation) throw new Error('内容服务配置已变更');
    return new Promise<void>((resolve, reject) => {
      const worker = spawn(path.join(this.runtime, 'python', 'python.exe'), ['-I', '-B', path.join(this.root, 'gateway.py')], {
        windowsHide: true,
        env: { ...process.env, HG_API_TOKEN: this.token, HG_DATA_DIR: this.data,
          HG_RUNTIME_DIR: this.runtime, HG_APP_VERSION: APP_VERSION, HG_VERSION: APP_VERSION,
          HG_PROXY_MODE: proxyMode, PYTHONUNBUFFERED: '1' },
        stdio: ['pipe', 'pipe', 'pipe'],
      });
      this.child = worker;
      let buffer = '', settled = false;
      const current = () => this.child === worker && this.generation === generation;
      const fail = (message: string) => {
        if (settled) return;
        settled = true; clearTimeout(timer);
        if (current()) this.port = 0;
        this.teardown = this.closeChild(worker);
        void this.teardown.catch(() => this.log('service_cleanup_failed'));
        reject(new Error(message));
      };
      const timer = setTimeout(() => fail('内容服务启动超时，请在设置里导出诊断后重试'), this.startupTimeoutMs);
      // 管道各自异步发出 error，不能仅依赖 child.on('error') 或 stdin.end() 外的 try/catch。
      worker.stdin.on('error', () => this.log('service_stdin_error'));
      worker.stderr.on('error', () => this.log('service_stderr_error'));
      worker.stdout.on('error', () => {
        this.log('service_stdout_error');
        fail(this.stopping ? '客户端正在退出' : '内容服务启动时输出中断，请重试');
      });
      worker.stdout.on('data', (chunk: Buffer) => {
        if (!current()) return;
        buffer += chunk.toString();
        if (buffer.length > 65536) buffer = buffer.slice(-8192);
        let end: number;
        while ((end = buffer.indexOf('\n')) >= 0) {
          const line = buffer.slice(0, end); buffer = buffer.slice(end + 1);
          try {
            const data = JSON.parse(line);
            if (!settled && data.type === 'ready' && Number.isInteger(data.port) && data.port > 0 && data.port < 65536) {
              this.port = data.port; clearTimeout(timer); settled = true;
              this.log('service_ready'); resolve(); continue;
            }
            if (data.type === 'diagnostic' && typeof data.event === 'string'
                && /^(?:service_shutting_down|signer_(?:exit_(?:code_[0-9]{1,10}|signal_[0-9]{1,3}|unknown)|restart_failed_[a-z_]{1,32}|restarted|unavailable))$/.test(data.event)) {
              if (data.event === 'service_shutting_down') this.draining.add(worker);
              else if (data.event !== 'signer_exit_code_0' && !this.stopping
                  && !this.closing.has(worker) && !this.draining.has(worker)) {
                this.trace(data.event === 'signer_restarted'
                  ? { stage: 'signer', action: 'recovered', reason: 'healthy' }
                  : { stage: 'signer', action: 'failed', reason: 'unknown' });
              }
              this.log(data.event);
            }
          } catch { /* 只解析协议行，不把潜在账号诊断文本存入日志。 */ }
        }
      });
      worker.stderr.on('data', () => this.log('service_diagnostic'));
      worker.on('error', () => fail('无法启动内容服务，运行时文件可能缺失'));
      worker.on('exit', (code) => {
        this.log('service_exit_' + code); clearTimeout(timer);
        if (this.child === worker) {
          const sameGeneration = this.generation === generation;
          // 清理超时后仍以实际退出为准，释放旧清理锁，但不能清掉等待这次退出的新启动任务。
          this.port = 0; this.child = undefined; this.teardown = undefined;
          if (sameGeneration && settled) this.ready = undefined;
          if (code !== 0 && sameGeneration && !this.stopping && !this.closing.has(worker)) {
            this.trace({ stage: 'lifecycle', action: 'failed', reason: 'transport-failed' });
          }
        }
        if (!settled) {
          settled = true;
          reject(new Error(this.stopping ? '客户端正在退出' : '内容服务启动失败，请查看诊断'));
        }
      });
    });
  }

  private closeChild(child: ChildProcessWithoutNullStreams): Promise<void> {
    const previous = this.closing.get(child);
    if (previous) return previous;
    if (this.exited(child) || !child.pid) return Promise.resolve();
    const task = new Promise<void>((resolve, reject) => {
      let done = false;
      let hardTimer: ReturnType<typeof setTimeout> | undefined;
      const finish = (error?: Error) => {
        if (done) return;
        done = true; clearTimeout(graceTimer); clearTimeout(hardTimer);
        child.removeListener('exit', onExit); child.removeListener('close', onExit);
        if (!error && this.child === child) this.child = undefined;
        error ? reject(error) : resolve();
      };
      const onExit = () => finish();
      child.once('exit', onExit); child.once('close', onExit);
      const graceTimer = setTimeout(() => {
        if (this.exited(child)) { finish(); return; }
        this.log('service_force_stop');
        // 仅终止我们创建且尚未退出的 PID 树，不按进程名处理其它实例。
        try {
          const killer = spawn('taskkill', ['/PID', String(child.pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
          killer.once('error', () => this.log('service_force_stop_failed'));
        } catch { this.log('service_force_stop_failed'); }
        hardTimer = setTimeout(() => {
          if (this.exited(child)) finish();
          else finish(new Error('旧内容服务尚未退出，已阻止重复启动，请退出客户端后重试'));
        }, this.killTimeoutMs);
      }, this.shutdownTimeoutMs);
      try { child.stdin.end(); } catch { this.log('service_stdin_close_failed'); }
      if (this.exited(child)) finish();
    });
    this.closing.set(child, task);
    return task;
  }

  async request<T>(route: string, options: { method?: string; body?: unknown; timeout?: number } = {}): Promise<T> {
    return this.sendRequest(route, options, true);
  }

  private localNetworkFailure(error: unknown, requireSocketCode = false): boolean {
    if (!(error instanceof Error)) return false;
    if (error.name === 'TimeoutError' || error.name === 'AbortError' || /timeout/i.test(error.message)) return false;
    const cause = (error as Error & { cause?: { code?: unknown } }).cause;
    const code = typeof cause?.code === 'string' ? cause.code : '';
    if (/timeout/i.test(code)) return false;
    return ['ECONNREFUSED', 'ECONNRESET', 'UND_ERR_SOCKET', 'UND_ERR_CLOSED'].includes(code)
      || (!requireSocketCode && (error.name === 'TypeError'
        || /fetch failed|ECONNREFUSED|ECONNRESET|socket hang up/i.test(error.message)));
  }

  private serviceExitObserved(worker: ChildProcessWithoutNullStreams): boolean {
    return this.draining.has(worker) || this.exited(worker) || this.child !== worker;
  }

  /** Windows 可能先报 ECONNRESET，几毫秒后才发 exit。并发请求共享一次监听，不轮询或主动终止服务。 */
  private async waitForSocketExit(worker: ChildProcessWithoutNullStreams): Promise<void> {
    // 共用最早到期的监听；其到期后，晚到请求只等待各自剩余的时间。
    const deadline = performance.now() + SOCKET_EXIT_GRACE_MS;
    let remaining = SOCKET_EXIT_GRACE_MS;
    let pending: Promise<void> | undefined;
    while ((pending = this.exitChecks.get(worker))) {
      await pending;
      remaining = deadline - performance.now();
      if (remaining <= 0 || this.stopping || this.exited(worker)) return;
    }
    const task = new Promise<void>(resolve => {
      const finish = () => {
        clearTimeout(timer);
        worker.removeListener('exit', finish);
        this.exitChecks.delete(worker);
        resolve();
      };
      const timer = setTimeout(finish, Math.ceil(remaining));
      worker.once('exit', finish);
    });
    this.exitChecks.set(worker, task);
    return task;
  }

  private exitRecoveryAllowed(route: string, options: { method?: string }): boolean {
    const method = String(options.method || 'GET').toUpperCase();
    return method === 'GET' || (method === 'POST' && route === '/media/session');
  }

  private async recoverExitedService(worker: ChildProcessWithoutNullStreams): Promise<boolean> {
    if (this.stopping) return false;
    if (this.restarting) {
      try { await this.restarting; } catch { return false; }
      return !this.stopping;
    }
    // 旧实例已被移除：由下一次 sendRequest 共用 start()，不打断其它请求刚发起的启动。
    if (this.child !== worker) return true;
    try {
      await this.restart(this.proxyMode);
      return !this.stopping;
    } catch {
      return false;
    }
  }

  private async sendRequest<T>(route: string, options: { method?: string; body?: unknown; timeout?: number }, allowExitRecovery: boolean, retrySignal?: AbortSignal): Promise<T> {
    if (this.restarting) await this.restarting;
    if (this.stopping) throw new Error('客户端正在退出');
    retrySignal?.throwIfAborted();
    const media = route === '/media/session' || route.startsWith('/media/session/');
    const recoverMedia = media && this.exitRecoveryAllowed(route, options);
    try { await this.start(); }
    catch (error) {
      // 旧实例尚未 ready 就被重启取代。尚未发出请求，只等已经在进行的那次重启。
      if (allowExitRecovery && recoverMedia && this.restarting && !this.stopping) {
        return this.sendRequest(route, options, false);
      }
      throw error;
    }
    if (this.stopping) throw new Error('客户端正在退出');
    retrySignal?.throwIfAborted();
    const worker = this.child;
    if (!worker || !this.port || this.exited(worker) || this.restarting) {
      // ready 与退出可能发生在同一轮；此时还未实际发送请求，至多重新等一次有效实例。
      if (allowExitRecovery) return this.sendRequest(route, options, false);
      throw new Error('内容服务已退出，请重试');
    }
    const jobGeneration=++this.requestGeneration;
    const signal = retrySignal ?? AbortSignal.timeout(Math.min(options.timeout || 45000, 180000));
    const episode=typeof options.body==='object'&&options.body!==null?(options.body as {episode?:number}).episode:undefined;
    const record=(event:PlaybackTraceInput)=>{if(media)this.trace({...event,stage:'transport',jobGeneration,episode});};
    const canRetry = async (error: unknown, readingBody = false) => {
      if (!allowExitRecovery || this.stopping || !this.exitRecoveryAllowed(route, options) || (media && signal.aborted)) return false;
      // 媒体创建不能把参数错误或通用 TypeError 误判成可重发的本机断线。
      if (!this.localNetworkFailure(error, media)) return false;
      if (!readingBody && this.serviceExitObserved(worker)) {
        return this.recoverExitedService(worker);
      }
      // 本机 socket 断开可能早于 exit，也可能在读取响应体时发生。只在旧实例确已退出、
      // 旧媒体任务已随之失效时补查或重新创建；不重试解析错误、HTTP 错误、超时及普通写操作。
      if (!media) return false;
      if (!this.exited(worker)) await this.waitForSocketExit(worker);
      return !this.stopping && !signal.aborted && this.exited(worker);
    };
    record({stage:'transport',action:options.method==='POST'?'create':options.method==='DELETE'?'release':'read'});
    let response:Response;
    try {
      response = await fetch(`http://127.0.0.1:${this.port}${route}`, {
        method: options.method || 'GET', headers: { Authorization: `Bearer ${this.token}`, 'Content-Type': 'application/json' },
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
        signal,
      });
    } catch (error) {
      record({stage:'transport',action:this.stopping?'cancel':'error',reason:this.stopping?'released':error instanceof Error&&/timeout/i.test(error.message)?'timeout':'network-failed'});
      if (await canRetry(error)) return this.sendRequest(route, options, false, media ? signal : undefined);
      throw error;
    }
    record({stage:'transport',action:'response',httpStatus:response.status});
    let data:any;
    try { data = await response.json(); }
    catch (error) {
      record({stage:'transport',action:this.stopping?'cancel':'error',httpStatus:response.status,reason:this.stopping?'released':'transport-failed'});
      if (response.ok && await canRetry(error, true)) return this.sendRequest(route, options, false, signal);
      throw new ContentRequestError('媒体服务返回异常，请重试当前集',response.ok?'protocol':'http',response.status,'MEDIA_RESPONSE_INVALID');
    }
    // JSON 可能已在旧 socket 缓冲区中，而提供该会话的进程在解析完成前已退出。
    // 仅重取本地有效会话，不重放 HTTP/业务错误、取消、释放或其它写入。
    const staleInstance = this.stopping || !!this.restarting || this.exited(worker) || this.child !== worker;
    if (response.ok && recoverMedia && staleInstance) {
      const validSession = data?.phase === 'preparing' || data?.phase === 'ready' || data?.phase === 'complete';
      if (this.stopping) {
        record({stage:'transport',action:'cancel',httpStatus:response.status,reason:'released'});
        throw new Error('客户端正在退出');
      }
      if (validSession) {
        record({stage:'transport',action:'error',httpStatus:response.status,reason:'session-expired'});
        if (allowExitRecovery) return this.sendRequest(route, options, false, signal);
        throw new Error('内容服务已退出，请重试');
      }
    }
    record({stage:'transport',action:this.stopping?'cancel':!response.ok||data?.phase==='error'?'error':data?.phase==='cancelled'?'cancel':data?.phase==='complete'?'complete':data?.phase==='ready'?'ready':'response',
      httpStatus:response.status,reason:this.stopping?'released':data?.error?.code==='MEDIA_SESSION_EXPIRED'?'session-expired':response.status===404?'resource-not-found':!response.ok?'http-error':data?.phase==='error'?'pipeline-failed':data?.phase==='cancelled'?'cancelled':'none'});
    if (!response.ok) throw new ContentRequestError(data?.error?.message || data?.detail?.message ||
      (typeof data?.detail === 'string' ? data.detail : '请求失败，请重试'),'http',response.status,typeof data?.error?.code==='string'?data.error.code:'MEDIA_HTTP_'+response.status);
    return data as T;
  }

  /** Fetch a pre-validated cover through the authenticated local converter/cache. */
  async coverImage(source: string): Promise<{ body: Uint8Array; contentType: 'image/jpeg' }> {
    if (!isCoverUrl(source)) throw new Error('封面地址不受支持');
    if (this.restarting) await this.restarting;
    if (this.stopping) throw new Error('客户端正在退出');
    await this.start();
    if (this.stopping) throw new Error('客户端正在退出');
    if (!this.child || !this.port || this.exited(this.child) || this.restarting) throw new Error('封面加载失败，请稍后重试');
    let response: Response;
    try {
      response = await fetch(`http://127.0.0.1:${this.port}/catalog/cover?url=${encodeURIComponent(source)}`, {
        headers: { Authorization: `Bearer ${this.token}` },
        signal: AbortSignal.timeout(40000),
      });
    } catch {
      throw new Error('封面加载失败，请稍后重试');
    }
    const contentType = response.headers.get('content-type')?.split(';', 1)[0].trim().toLowerCase();
    const declared = Number(response.headers.get('content-length'));
    if (!response.ok || contentType !== 'image/jpeg'
        || (Number.isFinite(declared) && declared > MAX_COVER_BYTES)) {
      void response.body?.cancel().catch(() => {});
      throw new Error('封面加载失败，请稍后重试');
    }
    let bytes: Uint8Array;
    try {
      bytes = new Uint8Array(await response.arrayBuffer());
    } catch {
      throw new Error('封面加载失败，请稍后重试');
    }
    if (!bytes.length || bytes.length > MAX_COVER_BYTES) throw new Error('封面加载失败，请稍后重试');
    return { body: bytes, contentType: 'image/jpeg' };
  }

  stop(): Promise<void> {
    if (this.stopTask) return this.stopTask;
    this.stopping = true; this.port = 0;
    this.stopTask = (async () => {
      if (this.child) { this.teardown = this.closeChild(this.child); await this.teardown; }
      else if (this.teardown) await this.teardown;
    })();
    return this.stopTask;
  }

  /**
   * Replace the Python child with one launched under a new proxy policy.
   * In-flight loopback requests wait for the new generation rather than
   * observing a stale port or a half-configured process.
   */
  restart(mode: ProxyMode): Promise<void> {
    if (this.stopping) return Promise.reject(new Error('客户端正在退出'));
    const next = mode === 'system' ? 'system' : 'direct';
    const run = async () => {
      const pending = this.ready;
      // Invalidate a launch that has not spawned yet; stop any live child so
      // its pending start settles before the replacement is launched.
      this.generation++;
      if (this.child) await this.stopCurrentChild();
      else if (this.teardown) await this.teardown;
      if (pending) await pending.catch(() => {});
      if (this.child) await this.stopCurrentChild();
      this.ready = undefined;
      this.proxyMode = next;
      await this.startUnlocked();
    };
    const task = (this.restarting ?? Promise.resolve()).catch(() => {}).then(run);
    const settled = task.finally(() => { if (this.restarting === settled) this.restarting = undefined; });
    this.restarting = settled;
    return settled;
  }

  private async stopCurrentChild(): Promise<void> {
    this.port = 0;
    this.ready = undefined;
    const child = this.child;
    if (child) {
      this.teardown = this.closeChild(child);
      await this.teardown;
    } else if (this.teardown) {
      await this.teardown;
    }
  }

  async diagnostics() {
    const file = path.join(this.data, 'diagnostics.jsonl');
    await fs.writeFile(file, this.logLines.join('\n'), 'utf8'); return file;
  }
}
