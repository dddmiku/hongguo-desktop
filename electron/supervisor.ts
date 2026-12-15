import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import path from 'node:path';
import fs from 'node:fs/promises';
import { APP_VERSION } from '../shared/meta';
import type {PlaybackTraceInput} from '../shared/playback-diagnostics';
import { isHeicCoverUrl } from '../shared/cover-url';
import type { ProxyMode } from '../shared/contracts';

type SupervisorOptions = { startupTimeoutMs?: number; shutdownTimeoutMs?: number; killTimeoutMs?: number; proxyMode?: ProxyMode; diagnostic?:(event:PlaybackTraceInput)=>unknown };
const MAX_COVER_BYTES = 4 * 1024 * 1024;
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
              this.log(data.event);
            }
          } catch { /* 只解析协议行，不把潜在账号诊断文本存入日志。 */ }
        }
      });
      worker.stderr.on('data', () => this.log('service_diagnostic'));
      worker.on('error', () => fail('无法启动内容服务，运行时文件可能缺失'));
      worker.on('exit', (code) => {
        this.log('service_exit_' + code); clearTimeout(timer);
        if (current()) {
          this.port = 0; this.child = undefined;
          // 只有对应世代的退出能作废 ready，旧回调不能触及新实例。
          if (settled) this.ready = undefined;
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

  private localNetworkFailure(error: unknown): boolean {
    if (!(error instanceof Error)) return false;
    if (error.name === 'TimeoutError' || error.name === 'AbortError' || /timeout/i.test(error.message)) return false;
    const cause = (error as Error & { cause?: { code?: unknown } }).cause;
    const code = typeof cause?.code === 'string' ? cause.code : '';
    if (/timeout/i.test(code)) return false;
    return error.name === 'TypeError'
      || /fetch failed|ECONNREFUSED|ECONNRESET|socket hang up/i.test(error.message)
      || ['ECONNREFUSED', 'ECONNRESET', 'UND_ERR_SOCKET', 'UND_ERR_CLOSED'].includes(code);
  }

  private serviceExitObserved(worker: ChildProcessWithoutNullStreams): boolean {
    return this.draining.has(worker) || this.exited(worker) || this.child !== worker;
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
    if (this.child && this.child !== worker && !this.exited(this.child)) return true;
    try {
      await this.restart(this.proxyMode);
      return !this.stopping;
    } catch {
      return false;
    }
  }

  private async sendRequest<T>(route: string, options: { method?: string; body?: unknown; timeout?: number }, allowExitRecovery: boolean): Promise<T> {
    if (this.restarting) await this.restarting;
    if (this.stopping) throw new Error('客户端正在退出');
    await this.start();
    if (this.stopping) throw new Error('客户端正在退出');
    const worker = this.child;
    const media=route.startsWith('/media/session'),jobGeneration=++this.requestGeneration;
    const episode=typeof options.body==='object'&&options.body!==null?(options.body as {episode?:number}).episode:undefined;
    const record=(event:PlaybackTraceInput)=>{if(media)try{this.diagnostic?.({...event,stage:'transport',jobGeneration,episode});}catch{}};
    record({stage:'transport',action:options.method==='POST'?'create':options.method==='DELETE'?'release':'read'});
    let response:Response;
    try {
      response = await fetch(`http://127.0.0.1:${this.port}${route}`, {
        method: options.method || 'GET', headers: { Authorization: `Bearer ${this.token}`, 'Content-Type': 'application/json' },
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
        signal: AbortSignal.timeout(Math.min(options.timeout || 45000, 180000)),
      });
    } catch (error) {
      record({stage:'transport',action:this.stopping?'cancel':'error',reason:this.stopping?'released':error instanceof Error&&/timeout/i.test(error.message)?'timeout':'network-failed'});
      if (allowExitRecovery && this.exitRecoveryAllowed(route, options) && worker && !this.stopping
          && this.localNetworkFailure(error) && this.serviceExitObserved(worker)
          && await this.recoverExitedService(worker)) {
        return this.sendRequest(route, options, false);
      }
      throw error;
    }
    record({stage:'transport',action:'response',httpStatus:response.status});
    let data:any;
    try{data=await response.json();}catch{record({stage:'transport',action:this.stopping?'cancel':'error',httpStatus:response.status,reason:this.stopping?'released':'transport-failed'});throw new ContentRequestError('媒体服务返回异常，请重试当前集',response.ok?'protocol':'http',response.status,'MEDIA_RESPONSE_INVALID');}
    record({stage:'transport',action:this.stopping?'cancel':!response.ok||data?.phase==='error'?'error':data?.phase==='cancelled'?'cancel':data?.phase==='complete'?'complete':data?.phase==='ready'?'ready':'response',
      httpStatus:response.status,reason:this.stopping?'released':data?.error?.code==='MEDIA_SESSION_EXPIRED'?'session-expired':response.status===404?'resource-not-found':!response.ok?'http-error':data?.phase==='error'?'pipeline-failed':data?.phase==='cancelled'?'cancelled':'none'});
    if (!response.ok) throw new ContentRequestError(data?.error?.message || data?.detail?.message ||
      (typeof data?.detail === 'string' ? data.detail : '请求失败，请重试'),'http',response.status,typeof data?.error?.code==='string'?data.error.code:'MEDIA_HTTP_'+response.status);
    return data as T;
  }

  /** Fetch a pre-validated HEIC cover through the authenticated local converter. */
  async coverImage(source: string): Promise<{ body: Uint8Array; contentType: 'image/jpeg' }> {
    if (!isHeicCoverUrl(source)) throw new Error('封面地址不受支持');
    if (this.restarting) await this.restarting;
    if (this.stopping) throw new Error('客户端正在退出');
    await this.start();
    if (this.stopping) throw new Error('客户端正在退出');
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
    const child = this.child;
    if (child) {
      this.teardown = this.closeChild(child);
      await this.teardown;
    } else if (this.teardown) {
      await this.teardown;
    }
    this.ready = undefined;
  }

  async diagnostics() {
    const file = path.join(this.data, 'diagnostics.jsonl');
    await fs.writeFile(file, this.logLines.join('\n'), 'utf8'); return file;
  }
}
