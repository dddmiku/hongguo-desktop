/**
 * 桌面端自动检测与定时更新调度器单元测试
 * 参考：electron/update-scheduler.ts、electron/updater.test.ts。
 * 流程：
 * 1) 使用假时钟、可控随机源与临时目录验证启动延迟、15m/1h 定时周期与重启冷却；
 * 2) 验证 429/403 限流硬退避（含重启保持与手动拦截）、普通失败指数退避、离线恢复与下载静默；
 * 3) 验证单飞合并、手动短冷却、每版本只通知一次、开关启停与损坏/未来时间戳防御。
 * 参数与依赖：Vitest 假定时器与节点临时目录，零公网访问。
 */
import fs from 'node:fs/promises';
import path from 'node:path';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { REPOSITORY } from '../shared/meta';
import type { UpdateCheckSnapshot, UpdateInfo } from '../shared/contracts';
import { UpdateRateLimitedError, type ReadUpdateResult } from './updater';
import {
  DEFAULT_AVAILABLE_INTERVAL_MS,
  DEFAULT_CHECK_INTERVAL_MS,
  DEFAULT_FAILURE_BACKOFF_BASE_MS,
  DEFAULT_MANUAL_COOLDOWN_MS,
  UpdateCheckScheduler,
  type UpdateFetcher,
} from './update-scheduler';

const nextVersion = '2.0.0';
const nextInfo: UpdateInfo = {
  available: true,
  version: nextVersion,
  notes: '新版本说明',
  url: `${REPOSITORY}/releases/download/v${nextVersion}/hongguo-${nextVersion}-setup.exe`,
  sha256: 'a'.repeat(64),
  size: 100 * 1024 * 1024,
};
const currentInfo: UpdateInfo = {
  available: false,
  version: '1.5.44',
  notes: '',
  url: `${REPOSITORY}/releases/download/v1.5.44/hongguo-1.5.44-setup.exe`,
  sha256: 'b'.repeat(64),
  size: 100 * 1024 * 1024,
};

async function inTempDir(run: (dir: string) => Promise<void>) {
  const root = path.resolve('_work');
  await fs.mkdir(root, { recursive: true });
  const dir = await fs.mkdtemp(path.join(root, 'update-scheduler-'));
  try {
    await run(dir);
  } finally {
    await fs.rm(dir, { recursive: true, force: true });
  }
}

afterEach(() => {
  vi.useRealTimers();
});

describe('UpdateCheckScheduler 自动检测与防拉黑策略', () => {
  it('启动后延迟首次检查，后台仅查静态 feed（不回退 API），之后每 15 分钟定时检测', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    const fetcher = vi.fn<UpdateFetcher>(async () => ({
      info: currentInfo,
      etag: '"etag-1"',
      lastModified: 'Fri, 25 Dec 2026 00:00:00 GMT',
      notModified: false,
    }));
    const snapshots: UpdateCheckSnapshot[] = [];
    const scheduler = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher,
      random: () => 0.5, // 启动延迟 40s，周期抖动系数 1.0
      onChange: s => snapshots.push(s),
    });

    await scheduler.start();
    expect(fetcher).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(39_999);
    expect(fetcher).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(1);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[0][1]).toMatchObject({ allowApiFallback: false });

    // 15 分钟内不重复发请求
    await vi.advanceTimersByTimeAsync(DEFAULT_CHECK_INTERVAL_MS - 1000);
    expect(fetcher).toHaveBeenCalledTimes(1);

    // 满 15 分钟自动复查，且携带上次 ETag 与 Last-Modified
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(fetcher.mock.calls[1][1]).toMatchObject({
      allowApiFallback: false,
      etag: '"etag-1"',
      lastModified: 'Fri, 25 Dec 2026 00:00:00 GMT',
      cached: currentInfo,
    });
    expect(snapshots.at(-1)?.checkedAt).toBeGreaterThan(0);
    await scheduler.dispose();
  }));

  it('发现新版本后只通知一次，并将定时复查间隔放宽到 1 小时', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    const fetcher = vi.fn<UpdateFetcher>(async () => ({
      info: nextInfo,
      etag: '"etag-v2"',
      notModified: false,
    }));
    const announcements: UpdateInfo[] = [];
    const scheduler = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher,
      random: () => 0.5,
      onAnnouncement: info => announcements.push(info),
    });

    await scheduler.start();
    await vi.advanceTimersByTimeAsync(40_000);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(scheduler.snapshot().info).toEqual(nextInfo);
    expect(announcements).toEqual([nextInfo]);

    await vi.advanceTimersByTimeAsync(DEFAULT_CHECK_INTERVAL_MS);
    expect(fetcher).toHaveBeenCalledTimes(1);

    await vi.advanceTimersByTimeAsync(DEFAULT_AVAILABLE_INTERVAL_MS - DEFAULT_CHECK_INTERVAL_MS);
    expect(fetcher).toHaveBeenCalledTimes(2);
    expect(announcements).toEqual([nextInfo]);
    await scheduler.dispose();
  }));

  it('同一版本跨重启不重复通知，发现更高版本时再次通知', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    const firstAnnouncements: UpdateInfo[] = [];
    const first = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher: vi.fn<UpdateFetcher>(async () => ({ info: nextInfo, notModified: false })),
      random: () => 0.5,
      onAnnouncement: info => firstAnnouncements.push(info),
    });
    await first.start();
    await vi.advanceTimersByTimeAsync(40_000);
    expect(firstAnnouncements.map(info => info.version)).toEqual([nextVersion]);
    await first.dispose();

    const secondAnnouncements: UpdateInfo[] = [];
    const second = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher: vi.fn<UpdateFetcher>(async () => ({ info: nextInfo, notModified: false })),
      random: () => 0.5,
      onAnnouncement: info => secondAnnouncements.push(info),
    });
    await second.start();
    expect(secondAnnouncements).toEqual([]);
    await vi.advanceTimersByTimeAsync(40_000);
    expect(secondAnnouncements).toEqual([]);
    await second.dispose();

    const newer: UpdateInfo = { ...nextInfo, version: '2.0.1',
      url: `${REPOSITORY}/releases/download/v2.0.1/hongguo-2.0.1-setup.exe` };
    const thirdAnnouncements: UpdateInfo[] = [];
    const third = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher: vi.fn<UpdateFetcher>(async () => ({ info: newer, notModified: false })),
      random: () => 0.5,
      onAnnouncement: info => thirdAnnouncements.push(info),
    });
    await third.start();
    expect(thirdAnnouncements).toEqual([]);
    await vi.advanceTimersByTimeAsync(DEFAULT_AVAILABLE_INTERVAL_MS);
    expect(thirdAnnouncements).toEqual([newer]);
    await third.dispose();
  }));

  it('启动时补发尚未持久化确认的缓存新版，确认后不再重复', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    await fs.writeFile(stateFile, JSON.stringify({
      schema: 1,
      lastCheckedAt: Date.now() - 60_000,
      lastAttemptAt: Date.now() - 60_000,
      nextCheckAt: Date.now() + 60 * 60_000,
      blockedUntil: 0,
      consecutiveFailures: 0,
      cachedInfo: nextInfo,
    }), 'utf8');
    const announcements: UpdateInfo[] = [];
    const scheduler = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher: vi.fn<UpdateFetcher>(async () => ({ info: nextInfo, notModified: true })),
      random: () => 0.5,
      onAnnouncement: info => announcements.push(info),
    });
    await scheduler.start();
    expect(announcements).toEqual([nextInfo]);
    await scheduler.dispose();

    const again: UpdateInfo[] = [];
    const restarted = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher: vi.fn<UpdateFetcher>(async () => ({ info: nextInfo, notModified: true })),
      random: () => 0.5,
      onAnnouncement: info => again.push(info),
    });
    await restarted.start();
    expect(again).toEqual([]);
    await restarted.dispose();
  }));

  it('跨重启保留上次检查冷却时间，频繁重启不重复请求；升级后自动清除过时更新提示', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    const firstFetcher = vi.fn<UpdateFetcher>(async () => ({
      info: nextInfo,
      etag: '"etag-v2"',
      notModified: false,
    }));
    const first = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher: firstFetcher,
      random: () => 0.5,
    });
    await first.start();
    await vi.advanceTimersByTimeAsync(40_000);
    expect(firstFetcher).toHaveBeenCalledTimes(1);
    await first.dispose();

    // 5 分钟后重启，未到下次检查点，不发任何网络请求，但立即恢复已发现的新版本快照
    await vi.advanceTimersByTimeAsync(5 * 60_000);
    const secondFetcher = vi.fn<UpdateFetcher>(async () => ({ info: nextInfo, notModified: false }));
    const second = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher: secondFetcher,
      random: () => 0.5,
    });
    await second.start();
    expect(second.snapshot().info?.available).toBe(true);
    expect(second.snapshot().info?.version).toBe(nextVersion);
    await vi.advanceTimersByTimeAsync(2 * 60_000);
    expect(secondFetcher).not.toHaveBeenCalled();
    await second.dispose();

    // 升级到 2.0.0 后重启，缓存中 2.0.0 自动重算为 available=false
    const upgraded = new UpdateCheckScheduler({
      stateFile,
      currentVersion: nextVersion,
      enabled: true,
      fetcher: secondFetcher,
      random: () => 0.5,
    });
    await upgraded.start();
    expect(upgraded.snapshot().info?.available).toBe(false);
    await upgraded.dispose();
  }));

  it('遇到 429/403 限流按服务端退避时间落盘冷却，冷却期内自动与手动均不发请求且跨重启生效', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    const retryMs = 3 * 60 * 60_000;
    const fetcher = vi.fn<UpdateFetcher>(async () => {
      throw new UpdateRateLimitedError(retryMs);
    });
    const scheduler = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher,
      random: () => 0.5,
    });

    await scheduler.start();
    await vi.advanceTimersByTimeAsync(40_000);
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(scheduler.snapshot().blockedUntil).toBeGreaterThan(Date.now());

    // 冷却期内手动点检查更新也不撞服务器
    await expect(scheduler.checkManual()).rejects.toBeInstanceOf(UpdateRateLimitedError);
    expect(fetcher).toHaveBeenCalledTimes(1);
    await scheduler.dispose();

    // 1 小时后重启，仍在 3 小时冷却期内，同样不发请求
    await vi.advanceTimersByTimeAsync(60 * 60_000);
    const afterRestartFetcher = vi.fn<UpdateFetcher>(async () => ({ info: currentInfo, notModified: false }));
    const restarted = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher: afterRestartFetcher,
      random: () => 0.5,
    });
    await restarted.start();
    await vi.advanceTimersByTimeAsync(60 * 60_000);
    expect(afterRestartFetcher).not.toHaveBeenCalled();

    // 满 3 小时后恢复正常检查
    await vi.advanceTimersByTimeAsync(60 * 60_000 + 1000);
    expect(afterRestartFetcher).toHaveBeenCalledTimes(1);
    expect(restarted.snapshot().blockedUntil).toBe(0);
    await restarted.dispose();
  }));

  it('普通网络失败按 15m→30m→1h→2h→4h→6h 指数退避，成功后重置', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    let failCount = 3;
    const fetcher = vi.fn<UpdateFetcher>(async () => {
      if (failCount-- > 0) throw new Error('network timeout');
      return { info: currentInfo, notModified: false };
    });
    const scheduler = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher,
      random: () => 0.5,
    });

    await scheduler.start();
    await vi.advanceTimersByTimeAsync(40_000);
    expect(fetcher).toHaveBeenCalledTimes(1); // 第1次失败 -> 退避 15m

    await vi.advanceTimersByTimeAsync(DEFAULT_FAILURE_BACKOFF_BASE_MS - 1000);
    expect(fetcher).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetcher).toHaveBeenCalledTimes(2); // 第2次失败 -> 退避 30m

    await vi.advanceTimersByTimeAsync(DEFAULT_FAILURE_BACKOFF_BASE_MS * 2 - 1000);
    expect(fetcher).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetcher).toHaveBeenCalledTimes(3); // 第3次失败 -> 退避 60m

    await vi.advanceTimersByTimeAsync(DEFAULT_FAILURE_BACKOFF_BASE_MS * 4);
    expect(fetcher).toHaveBeenCalledTimes(4); // 成功 -> 重置回 15m

    await vi.advanceTimersByTimeAsync(DEFAULT_CHECK_INTERVAL_MS - 1000);
    expect(fetcher).toHaveBeenCalledTimes(4);
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetcher).toHaveBeenCalledTimes(5);
    await scheduler.dispose();
  }));

  it('手动检查失败同样计入退避并重新排程，不会让自动检测断档', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    const fetcher = vi.fn<UpdateFetcher>(async () => { throw new Error('network timeout'); });
    const scheduler = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher,
      random: () => 0.5,
    });

    await scheduler.start();
    await vi.advanceTimersByTimeAsync(40_000);
    expect(fetcher).toHaveBeenCalledTimes(1); // 后台第 1 次失败 → 15m

    await expect(scheduler.checkManual()).rejects.toThrow('network timeout');
    expect(fetcher).toHaveBeenCalledTimes(2); // 手动第 2 次失败 → 30m，且重新排程

    await vi.advanceTimersByTimeAsync(DEFAULT_FAILURE_BACKOFF_BASE_MS * 2 - 1000);
    expect(fetcher).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1000);
    expect(fetcher).toHaveBeenCalledTimes(3);
    await scheduler.dispose();
  }));

  it('离线暂停、恢复在线后延迟复查，下载期间推迟检查，关闭开关立即停止', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    let downloading = true;
    const fetcher = vi.fn<UpdateFetcher>(async () => ({ info: currentInfo, notModified: false }));
    const scheduler = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher,
      isDownloading: () => downloading,
      random: () => 0.5,
    });

    await scheduler.start();
    await vi.advanceTimersByTimeAsync(40_000);
    expect(fetcher).not.toHaveBeenCalled(); // 下载中被推迟 10 分钟

    downloading = false;
    scheduler.setOnline(false);
    await vi.advanceTimersByTimeAsync(15 * 60_000);
    expect(fetcher).not.toHaveBeenCalled(); // 离线期间零请求

    scheduler.setOnline(true);
    await vi.advanceTimersByTimeAsync(22_500); // 15-30s 中值
    expect(fetcher).toHaveBeenCalledTimes(1);

    scheduler.setEnabled(false);
    expect(scheduler.snapshot().nextCheckAt).toBe(0);
    await vi.advanceTimersByTimeAsync(24 * 60 * 60_000);
    expect(fetcher).toHaveBeenCalledTimes(1); // 关闭后不再触发
    await scheduler.dispose();
  }));

  it('手动检查支持单飞合并与短冷却，防连点刷接口', () => inTempDir(async dir => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-25T00:00:00.000Z'));
    const stateFile = path.join(dir, 'update-check-state.json');
    let resolveFetch!: (value: ReadUpdateResult) => void;
    const fetcher = vi.fn<UpdateFetcher>(() => new Promise(resolve => { resolveFetch = resolve; }));
    const scheduler = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: false,
      fetcher,
      random: () => 0.5,
    });
    await scheduler.start();

    const p1 = scheduler.checkManual();
    const p2 = scheduler.checkManual();
    expect(fetcher).toHaveBeenCalledTimes(1);
    expect(fetcher.mock.calls[0][1]).toMatchObject({ allowApiFallback: true });
    resolveFetch({ info: currentInfo, etag: '"e1"', notModified: false });
    const [r1, r2] = await Promise.all([p1, p2]);
    expect(r1).toEqual(currentInfo);
    expect(r2).toEqual(currentInfo);

    // 15 秒内再次手点，直接命中刚查到的结果
    await vi.advanceTimersByTimeAsync(DEFAULT_MANUAL_COOLDOWN_MS - 1000);
    expect(await scheduler.checkManual()).toEqual(currentInfo);
    expect(fetcher).toHaveBeenCalledTimes(1);

    // 超过 15 秒后允许重新发请求
    await vi.advanceTimersByTimeAsync(1000);
    const p3 = scheduler.checkManual();
    expect(fetcher).toHaveBeenCalledTimes(2);
    resolveFetch({ info: currentInfo, etag: '"e1"', notModified: true });
    await p3;
    await scheduler.dispose();
  }));

  it('磁盘状态损坏或含异常超远时间戳时安全回落与裁剪', () => inTempDir(async dir => {
    vi.useFakeTimers();
    const base = new Date('2026-12-25T00:00:00.000Z').getTime();
    vi.setSystemTime(base);
    const stateFile = path.join(dir, 'update-check-state.json');
    await fs.writeFile(stateFile, JSON.stringify({
      schema: 1,
      lastCheckedAt: base + 999999999,
      lastAttemptAt: base + 999999999,
      nextCheckAt: base + 365 * 24 * 60 * 60_000,
      blockedUntil: base + 365 * 24 * 60 * 60_000,
      consecutiveFailures: 99,
      cachedInfo: { version: '2.0.0', url: 'https://evil.example/a.exe', sha256: 'bad' },
    }), 'utf8');
    const scheduler = new UpdateCheckScheduler({
      stateFile,
      currentVersion: '1.5.44',
      enabled: true,
      fetcher: vi.fn<UpdateFetcher>(async () => ({ info: currentInfo, notModified: false })),
      random: () => 0.5,
    });
    await scheduler.start();
    const snap = scheduler.snapshot();
    expect(snap.info).toBeNull();
    expect(snap.checkedAt).toBeLessThanOrEqual(base);
    expect(snap.blockedUntil).toBeLessThanOrEqual(base + 24 * 60 * 60_000);
    expect(snap.nextCheckAt).toBeLessThanOrEqual(base + 24 * 60 * 60_000);
    await scheduler.dispose();
  }));
});
