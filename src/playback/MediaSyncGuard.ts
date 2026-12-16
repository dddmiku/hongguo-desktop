export type MediaSyncAction = 'soft-seek' | 'reload';

export interface MediaSyncSample {
  now: number;
  currentTime: number;
  enabled: boolean;
  paused: boolean;
  ended: boolean;
  seeking: boolean;
  readyState: number;
  bufferedAhead: number;
  rate: number;
}

export interface MediaSyncFrame extends MediaSyncSample {
  mediaTime: number;
}

export const MEDIA_SYNC_SKEW_SECONDS = 0.55;
const RELEASE_SKEW_SECONDS = 0.35;
const HEALTHY_SKEW_SECONDS = 0.22;
const SUSTAIN_MS = 1400;
const FRAME_STALE_MS = 1800;
const RESUME_SETTLE_MS = 500;
const SOFT_SETTLE_MS = 1400;
const RELOAD_SETTLE_MS = 3000;
const ESCALATION_WINDOW_MS = 30000;
const RELOAD_GAP_MS = 12000;
const HEALTHY_RESET_MS = 12000;

/**
 * Detect decoded-frame drift against the media clock without treating normal
 * seeks, pauses, rate changes or buffering as sync failures. Soft correction
 * nudges the media element once; persistent drift reloads the current source.
 */
export class MediaSyncGuard {
  private active = false;
  private lastRate = 1;
  private lastFrameAt: number | null = null;
  private lastClockAt = 0;
  private lastClockTime = 0;
  private skewSince: number | null = null;
  private skewed = false;
  private settleUntil = 0;
  private healthySince: number | null = null;
  private lastSoftAt: number | null = null;
  private lastReloadAt: number | null = null;

  reset() {
    this.active = false;
    this.lastRate = 1;
    this.lastFrameAt = null;
    this.lastClockAt = 0;
    this.lastClockTime = 0;
    this.skewSince = null;
    this.skewed = false;
    this.settleUntil = 0;
    this.healthySince = null;
    this.lastSoftAt = null;
    this.lastReloadAt = null;
  }

  private clearWindow() {
    this.lastFrameAt = null;
    this.lastClockAt = 0;
    this.lastClockTime = 0;
    this.skewSince = null;
    this.skewed = false;
    this.healthySince = null;
  }

  private usable(sample: MediaSyncSample) {
    const active = !!sample.enabled && !sample.paused && !sample.ended && !sample.seeking
      && sample.readyState >= 2 && Number.isFinite(sample.currentTime) && sample.currentTime >= 0
      && Number.isFinite(sample.bufferedAhead) && sample.bufferedAhead > 0.08
      && Number.isFinite(sample.rate) && sample.rate > 0 && Number.isFinite(sample.now);
    if (!active) {
      this.active = false;
      this.clearWindow();
      return false;
    }
    if (!this.active) {
      this.active = true;
      this.lastRate = sample.rate;
      this.settleUntil = Math.max(this.settleUntil, sample.now + RESUME_SETTLE_MS);
      this.lastClockAt = sample.now;
      this.lastClockTime = sample.currentTime;
      // Treat a resumed/seeking media element as waiting for a fresh frame so a
      // permanently frozen video pipeline is still detected when audio moves.
      this.lastFrameAt = sample.now;
      return true;
    }
    if (sample.rate !== this.lastRate) {
      this.lastRate = sample.rate;
      this.settleUntil = Math.max(this.settleUntil, sample.now + RESUME_SETTLE_MS);
      this.skewSince = null;
      this.skewed = false;
      this.healthySince = null;
      this.lastFrameAt = sample.now;
      this.lastClockAt = sample.now;
      this.lastClockTime = sample.currentTime;
      return false;
    }
    return true;
  }

  private retireExpiredAttempts(now: number) {
    if (this.healthySince !== null && now - this.healthySince >= HEALTHY_RESET_MS) {
      this.lastSoftAt = null;
      this.lastReloadAt = null;
    }
    if (this.lastSoftAt !== null && now - this.lastSoftAt >= ESCALATION_WINDOW_MS) this.lastSoftAt = null;
    if (this.lastReloadAt !== null && now - this.lastReloadAt >= RELOAD_GAP_MS) this.lastReloadAt = null;
  }

  observeFrame(sample: MediaSyncFrame) {
    if (!this.usable(sample) || !Number.isFinite(sample.mediaTime)) return;
    this.lastFrameAt = sample.now;
    this.retireExpiredAttempts(sample.now);
    if (sample.now < this.settleUntil) return;
    const skew = sample.mediaTime - sample.currentTime;
    if (Math.abs(skew) >= MEDIA_SYNC_SKEW_SECONDS) {
      if (!this.skewed) {
        this.skewed = true;
        this.skewSince = sample.now;
      }
    } else if (Math.abs(skew) <= RELEASE_SKEW_SECONDS) {
      this.skewed = false;
      this.skewSince = null;
    }
    if (Math.abs(skew) <= HEALTHY_SKEW_SECONDS && !this.skewed) this.healthySince ??= sample.now;
    else this.healthySince = null;
  }

  inspect(sample: MediaSyncSample): MediaSyncAction | null {
    if (!this.usable(sample) || this.lastFrameAt === null) return null;
    const now = sample.now;
    this.retireExpiredAttempts(now);
    if (now < this.settleUntil) {
      this.lastClockAt = now;
      this.lastClockTime = sample.currentTime;
      return null;
    }
    const clockAdvanced = sample.currentTime > this.lastClockTime + 0.02;
    const framesStalled = now - this.lastFrameAt >= FRAME_STALE_MS && clockAdvanced;
    const skewPersisted = this.skewed && this.skewSince !== null && now - this.skewSince >= SUSTAIN_MS;
    this.lastClockAt = now;
    this.lastClockTime = sample.currentTime;
    if (!framesStalled && !skewPersisted) return null;
    if (this.lastSoftAt !== null && now - this.lastSoftAt < ESCALATION_WINDOW_MS) {
      if (this.lastReloadAt !== null && now - this.lastReloadAt < RELOAD_GAP_MS) return null;
      this.lastReloadAt = now;
      this.beginSettlement(now, sample.currentTime, RELOAD_SETTLE_MS);
      return 'reload';
    }
    this.lastSoftAt = now;
    this.beginSettlement(now, sample.currentTime, SOFT_SETTLE_MS);
    return 'soft-seek';
  }

  private beginSettlement(now: number, currentTime: number, settleMs: number) {
    this.skewSince = null;
    this.skewed = false;
    this.healthySince = null;
    this.lastFrameAt = now;
    this.lastClockAt = now;
    this.lastClockTime = currentTime;
    this.settleUntil = Math.max(this.settleUntil, now + settleMs);
  }
}
