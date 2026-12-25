/**
 * 桌面端自动检测与定时更新调度器
 * 参考：electron/updater.ts（1.5.39–1.5.44 更新校验与热更新协议）与 TV 端启动检查节流策略。
 * 流程：
 * 1) 读取并校验本地 update-check-state.json（含 ETag、上次检查时间、下次调度、限流冷却与已通知版本）；
 * 2) 启动后延迟 20–60 秒随机抖动，若已到调度点则仅向静态 latest.json 发起带 If-None-Match 的条件检查（不打 api.github.com）；
 * 3) 运行期间按 15 分钟周期（发现新版本后放宽至 1 小时）叠加随机抖动定时复查；
 * 4) 收到 429/403 限流按 Retry-After / X-RateLimit-Reset 退避 1–24 小时并落盘；普通网络失败按 15m→6h 指数退避；
 * 5) 单飞合并并发检查，下载期间暂停后台检查；每个新版本仅发出一次持久化通知事件，不静默安装。
 * 参数与依赖：依赖 electron/updater.ts、Node fs/promises；全部时钟与随机源可注入用于离线单元测试。
 */
import fs from 'node:fs/promises';
import path from 'node:path';
import type { UpdateCheckSnapshot, UpdateInfo } from '../shared/contracts';
import {
  readUpdateInfoWithMeta,
  UpdateRateLimitedError,
  validateCachedUpdateInfo,
  type ReadUpdateOptions,
  type ReadUpdateResult,
} from './updater';

export const DEFAULT_STARTUP_DELAY_MIN_MS = 20_000;
export const DEFAULT_STARTUP_DELAY_MAX_MS = 60_000;
export const DEFAULT_CHECK_INTERVAL_MS = 15 * 60_000;
export const DEFAULT_AVAILABLE_INTERVAL_MS = 60 * 60_000;
export const DEFAULT_FAILURE_BACKOFF_BASE_MS = 15 * 60_000;
export const DEFAULT_FAILURE_BACKOFF_MAX_MS = 6 * 60 * 60_000;
export const DEFAULT_MIN_ATTEMPT_GAP_MS = 60_000;
export const DEFAULT_MANUAL_COOLDOWN_MS = 15_000;
export const DEFAULT_ONLINE_DELAY_MIN_MS = 15_000;
export const DEFAULT_ONLINE_DELAY_MAX_MS = 30_000;
export const DEFAULT_DOWNLOAD_DEFER_MS = 10 * 60_000;
const MAX_STATE_BYTES = 32 * 1024;
const MAX_HORIZON_MS = 24 * 60 * 60_000;
const JITTER_RATIO = 0.15;

interface PersistedUpdateState {
  schema: 1;
  lastCheckedAt: number;
  lastAttemptAt: number;
  nextCheckAt: number;
  blockedUntil: number;
  consecutiveFailures: number;
  etag?: string;
  lastModified?: string;
  cachedInfo?: UpdateInfo | null;
  announcedVersion?: string;
}

export type UpdateFetcher = (
  current: string,
  options?: ReadUpdateOptions,
) => Promise<ReadUpdateResult>;

export interface UpdateSchedulerOptions {
  stateFile: string;
  currentVersion: string;
  enabled: boolean;
  fetcher?: UpdateFetcher;
  request?: typeof fetch;
  isDownloading?: () => boolean;
  onChange?: (snapshot: UpdateCheckSnapshot) => void;
  onAnnouncement?: (info: UpdateInfo) => void;
  now?: () => number;
  random?: () => number;
  startupDelayMinMs?: number;
  startupDelayMaxMs?: number;
  checkIntervalMs?: number;
  availableIntervalMs?: number;
  failureBackoffBaseMs?: number;
  failureBackoffMaxMs?: number;
  minAttemptGapMs?: number;
  manualCooldownMs?: number;
  onlineDelayMinMs?: number;
  onlineDelayMaxMs?: number;
  downloadDeferMs?: number;
}

function safeTimestamp(value: unknown, max: number): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return 0;
  return Math.min(Math.floor(value), max);
}

function safeHeader(value: unknown): string | undefined {
  if (typeof value !== 'string') return undefined;
  const trimmed = value.trim();
  if (!trimmed || trimmed.length > 256 || /[\r\n\0]/.test(trimmed)) return undefined;
  return trimmed;
}

export class UpdateCheckScheduler {
  private readonly stateFile: string;
  private readonly currentVersion: string;
  private readonly fetcher: UpdateFetcher;
  private readonly isDownloading: () => boolean;
  private readonly onChange?: (snapshot: UpdateCheckSnapshot) => void;
  private readonly onAnnouncement?: (info: UpdateInfo) => void;
  private readonly now: () => number;
  private readonly random: () => number;
  private readonly startupDelayMinMs: number;
  private readonly startupDelayMaxMs: number;
  private readonly checkIntervalMs: number;
  private readonly availableIntervalMs: number;
  private readonly failureBackoffBaseMs: number;
  private readonly failureBackoffMaxMs: number;
  private readonly minAttemptGapMs: number;
  private readonly manualCooldownMs: number;
  private readonly onlineDelayMinMs: number;
  private readonly onlineDelayMaxMs: number;
  private readonly downloadDeferMs: number;

  private enabled: boolean;
  private online = true;
  private started = false;
  private disposed = false;
  private checking = false;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private backgroundInflight: Promise<void> | null = null;
  private manualInflight: Promise<UpdateInfo> | null = null;
  private persistQueue: Promise<void> = Promise.resolve();

  private state: PersistedUpdateState = {
    schema: 1,
    lastCheckedAt: 0,
    lastAttemptAt: 0,
    nextCheckAt: 0,
    blockedUntil: 0,
    consecutiveFailures: 0,
    cachedInfo: null,
  };

  constructor(options: UpdateSchedulerOptions) {
    this.stateFile = options.stateFile;
    this.currentVersion = options.currentVersion;
    this.enabled = options.enabled;
    const request = options.request ?? fetch;
    this.fetcher = options.fetcher ?? ((current, readOptions) => readUpdateInfoWithMeta(current, request, readOptions));
    this.isDownloading = options.isDownloading ?? (() => false);
    this.onChange = options.onChange;
    this.onAnnouncement = options.onAnnouncement;
    this.now = options.now ?? (() => Date.now());
    this.random = options.random ?? (() => Math.random());
    this.startupDelayMinMs = options.startupDelayMinMs ?? DEFAULT_STARTUP_DELAY_MIN_MS;
    this.startupDelayMaxMs = options.startupDelayMaxMs ?? DEFAULT_STARTUP_DELAY_MAX_MS;
    this.checkIntervalMs = options.checkIntervalMs ?? DEFAULT_CHECK_INTERVAL_MS;
    this.availableIntervalMs = options.availableIntervalMs ?? DEFAULT_AVAILABLE_INTERVAL_MS;
    this.failureBackoffBaseMs = options.failureBackoffBaseMs ?? DEFAULT_FAILURE_BACKOFF_BASE_MS;
    this.failureBackoffMaxMs = options.failureBackoffMaxMs ?? DEFAULT_FAILURE_BACKOFF_MAX_MS;
    this.minAttemptGapMs = options.minAttemptGapMs ?? DEFAULT_MIN_ATTEMPT_GAP_MS;
    this.manualCooldownMs = options.manualCooldownMs ?? DEFAULT_MANUAL_COOLDOWN_MS;
    this.onlineDelayMinMs = options.onlineDelayMinMs ?? DEFAULT_ONLINE_DELAY_MIN_MS;
    this.onlineDelayMaxMs = options.onlineDelayMaxMs ?? DEFAULT_ONLINE_DELAY_MAX_MS;
    this.downloadDeferMs = options.downloadDeferMs ?? DEFAULT_DOWNLOAD_DEFER_MS;
  }

  snapshot(): UpdateCheckSnapshot {
    const now = this.now();
    return {
      info: this.state.cachedInfo ? structuredClone(this.state.cachedInfo) : null,
      checkedAt: this.state.lastCheckedAt,
      nextCheckAt: this.enabled ? this.state.nextCheckAt : 0,
      blockedUntil: this.state.blockedUntil > now ? this.state.blockedUntil : 0,
      checking: this.checking,
    };
  }

  async start(): Promise<void> {
    if (this.disposed || this.started) return;
    this.started = true;
    await this.loadState();
    this.emit();
    if (this.enabled && this.state.cachedInfo?.available
        && this.state.cachedInfo.version !== this.state.announcedVersion) {
      const pending = this.claimAnnouncement(this.state.cachedInfo);
      if (pending) {
        const persistence = this.persistState();
        this.emitAnnouncement(pending);
        await persistence;
      }
    }
    if (this.enabled) {
      const startupDelay = this.randomBetween(this.startupDelayMinMs, this.startupDelayMaxMs);
      this.schedule(startupDelay);
    }
  }

  setEnabled(enabled: boolean): void {
    if (this.disposed || this.enabled === enabled) return;
    this.enabled = enabled;
    if (!enabled) {
      this.clearTimer();
      this.emit();
      return;
    }
    if (this.started) {
      const resumeDelay = this.randomBetween(this.startupDelayMinMs, this.startupDelayMaxMs);
      this.schedule(resumeDelay);
    }
    this.emit();
  }

  setOnline(online: boolean): void {
    if (this.disposed) return;
    const recovered = !this.online && online;
    this.online = online;
    if (!online) {
      this.clearTimer();
      return;
    }
    if (recovered && this.started && this.enabled) {
      const delay = this.randomBetween(this.onlineDelayMinMs, this.onlineDelayMaxMs);
      this.schedule(delay);
    }
  }

  async checkManual(): Promise<UpdateInfo> {
    if (this.disposed) throw new Error('客户端正在退出');
    if (this.manualInflight) return this.manualInflight;
    const task = this.runManualCheck();
    this.manualInflight = task;
    try {
      return await task;
    } finally {
      if (this.manualInflight === task) this.manualInflight = null;
    }
  }

  async dispose(): Promise<void> {
    this.disposed = true;
    this.clearTimer();
    await this.persistQueue.catch(() => {});
  }

  private async runManualCheck(): Promise<UpdateInfo> {
    if (this.backgroundInflight) {
      await this.backgroundInflight.catch(() => {});
    }
    const now = this.now();
    if (this.state.blockedUntil > now) {
      throw new UpdateRateLimitedError(this.state.blockedUntil - now);
    }
    if (this.state.cachedInfo && this.state.lastCheckedAt > 0
        && now - this.state.lastCheckedAt < this.manualCooldownMs) {
      this.emit();
      return structuredClone(this.state.cachedInfo);
    }
    this.checking = true;
    this.state.lastAttemptAt = now;
    this.emit();
    try {
      const result = await this.fetcher(this.currentVersion, {
        allowApiFallback: true,
        etag: this.state.etag,
        lastModified: this.state.lastModified,
        cached: this.state.cachedInfo,
      });
      const announcement = this.applySuccess(result);
      if (this.enabled && this.online) this.schedule(0);
      const persistence = this.persistState();
      if (announcement) this.emitAnnouncement(announcement);
      await persistence;
      return structuredClone(result.info);
    } catch (error) {
      if (error instanceof UpdateRateLimitedError) {
        this.applyRateLimit(error.retryAfterMs);
      } else {
        this.applyFailure();
      }
      if (this.enabled && this.online) this.schedule(0);
      await this.persistState();
      throw error;
    } finally {
      this.checking = false;
      this.emit();
    }
  }

  private runBackgroundCheck(): void {
    if (this.disposed || !this.enabled || !this.online) return;
    if (this.backgroundInflight || this.manualInflight) return;
    if (this.isDownloading()) {
      this.schedule(this.downloadDeferMs);
      return;
    }
    const now = this.now();
    const earliest = Math.max(
      this.state.nextCheckAt,
      this.state.blockedUntil,
      this.state.lastAttemptAt > 0 ? this.state.lastAttemptAt + this.minAttemptGapMs : 0,
    );
    if (now < earliest) {
      this.schedule(earliest - now);
      return;
    }

    const task = (async () => {
      this.checking = true;
      this.state.lastAttemptAt = this.now();
      this.emit();
      try {
        // 后台自动检测绝不回退到 api.github.com，避免触碰匿名 REST API 60次/小时 IP 限额。
        const result = await this.fetcher(this.currentVersion, {
          allowApiFallback: false,
          etag: this.state.etag,
          lastModified: this.state.lastModified,
          cached: this.state.cachedInfo,
        });
        const announcement = this.applySuccess(result);
        void this.persistState();
        this.emit();
        if (announcement) this.emitAnnouncement(announcement);
      } catch (error) {
        if (error instanceof UpdateRateLimitedError) {
          this.applyRateLimit(error.retryAfterMs);
        } else {
          this.applyFailure();
        }
      } finally {
        this.checking = false;
        this.emit();
        // 先排下一次定时器再异步落盘：磁盘 IO 慢时不能拖住下一次自动检测。
        if (!this.disposed && this.enabled && this.online) {
          this.schedule(0);
        }
        void this.persistState();
      }
    })();

    this.backgroundInflight = task;
    void task.finally(() => {
      if (this.backgroundInflight === task) this.backgroundInflight = null;
    });
  }

  private applySuccess(result: ReadUpdateResult): UpdateInfo | null {
    const now = this.now();
    this.state.lastCheckedAt = now;
    this.state.consecutiveFailures = 0;
    this.state.blockedUntil = 0;
    this.state.cachedInfo = result.info;
    this.state.etag = result.etag;
    this.state.lastModified = result.lastModified;
    const baseInterval = result.info.available ? this.availableIntervalMs : this.checkIntervalMs;
    this.state.nextCheckAt = now + this.jitter(baseInterval);
    return result.info.available ? this.claimAnnouncement(result.info) : null;
  }

  private claimAnnouncement(info: UpdateInfo): UpdateInfo | null {
    if (!this.onAnnouncement || !info.available || info.version === this.state.announcedVersion) return null;
    this.state.announcedVersion = info.version;
    return structuredClone(info);
  }

  private emitAnnouncement(info: UpdateInfo): void {
    try {
      this.onAnnouncement?.(info);
    } catch {
      // Notification failure must never stop future update scheduling.
    }
  }

  private applyRateLimit(retryAfterMs: number): void {
    const now = this.now();
    this.state.consecutiveFailures = Math.min(this.state.consecutiveFailures + 1, 20);
    const bounded = Math.max(60 * 60_000, Math.min(MAX_HORIZON_MS, retryAfterMs));
    this.state.blockedUntil = now + bounded;
    this.state.nextCheckAt = Math.max(this.state.nextCheckAt, this.state.blockedUntil);
  }

  private applyFailure(): void {
    const now = this.now();
    this.state.consecutiveFailures = Math.min(this.state.consecutiveFailures + 1, 20);
    const exp = Math.min(this.state.consecutiveFailures - 1, 5);
    const baseBackoff = Math.min(this.failureBackoffMaxMs, this.failureBackoffBaseMs * (2 ** exp));
    this.state.nextCheckAt = now + this.jitter(baseBackoff);
  }

  private schedule(minDelayMs: number): void {
    this.clearTimer();
    if (this.disposed || !this.enabled || !this.online) return;
    const now = this.now();
    const earliest = Math.max(
      now + Math.max(0, minDelayMs),
      this.state.nextCheckAt,
      this.state.blockedUntil,
      this.state.lastAttemptAt > 0 ? this.state.lastAttemptAt + this.minAttemptGapMs : 0,
    );
    const delay = Math.min(MAX_HORIZON_MS, Math.max(0, earliest - now));
    this.timer = setTimeout(() => {
      this.timer = null;
      this.runBackgroundCheck();
    }, delay);
    if (typeof this.timer === 'object' && this.timer && 'unref' in this.timer) {
      this.timer.unref();
    }
  }

  private clearTimer(): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
  }

  private jitter(baseMs: number): number {
    const ratio = (1 - JITTER_RATIO) + this.clampRandom() * (JITTER_RATIO * 2);
    return Math.max(this.minAttemptGapMs, Math.round(baseMs * ratio));
  }

  private randomBetween(minMs: number, maxMs: number): number {
    const low = Math.max(0, minMs);
    const high = Math.max(low, maxMs);
    return Math.round(low + this.clampRandom() * (high - low));
  }

  private clampRandom(): number {
    const value = this.random();
    if (!Number.isFinite(value)) return 0.5;
    return Math.max(0, Math.min(1, value));
  }

  private emit(): void {
    if (this.disposed || !this.onChange) return;
    try {
      this.onChange(this.snapshot());
    } catch {}
  }

  private async loadState(): Promise<void> {
    try {
      const stat = await fs.stat(this.stateFile);
      if (!stat.isFile() || stat.size <= 0 || stat.size > MAX_STATE_BYTES) return;
      const parsed = JSON.parse(await fs.readFile(this.stateFile, 'utf8')) as Partial<PersistedUpdateState> | null;
      if (!parsed || typeof parsed !== 'object' || parsed.schema !== 1) return;
      const now = this.now();
      const maxFuture = now + MAX_HORIZON_MS;
      this.state = {
        schema: 1,
        lastCheckedAt: safeTimestamp(parsed.lastCheckedAt, now),
        lastAttemptAt: safeTimestamp(parsed.lastAttemptAt, now),
        nextCheckAt: safeTimestamp(parsed.nextCheckAt, maxFuture),
        blockedUntil: safeTimestamp(parsed.blockedUntil, maxFuture),
        consecutiveFailures: typeof parsed.consecutiveFailures === 'number' && Number.isInteger(parsed.consecutiveFailures)
          ? Math.max(0, Math.min(20, parsed.consecutiveFailures)) : 0,
        etag: safeHeader(parsed.etag),
        lastModified: safeHeader(parsed.lastModified),
        cachedInfo: validateCachedUpdateInfo(parsed.cachedInfo, this.currentVersion),
        announcedVersion: typeof parsed.announcedVersion === 'string'
          && /^\d+(?:\.\d+){1,3}$/.test(parsed.announcedVersion) ? parsed.announcedVersion : undefined,
      };
    } catch {
      // 状态文件缺失或损坏时回落默认状态，不影响启动。
    }
  }

  private persistState(): Promise<void> {
    const payload = JSON.stringify(this.state);
    this.persistQueue = this.persistQueue.catch(() => {}).then(async () => {
      try {
        await fs.mkdir(path.dirname(this.stateFile), { recursive: true });
        const part = this.stateFile + '.part';
        await fs.writeFile(part, payload, 'utf8');
        await fs.rename(part, this.stateFile);
      } catch {}
    });
    return this.persistQueue;
  }
}
