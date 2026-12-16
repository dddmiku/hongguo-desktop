import { describe, expect, it } from 'vitest';
import { MediaSyncGuard, type MediaSyncFrame, type MediaSyncSample } from './MediaSyncGuard';

const sample = (now: number, currentTime: number, patch: Partial<MediaSyncSample> = {}): MediaSyncSample => ({
  now, currentTime, enabled: true, paused: false, ended: false, seeking: false,
  readyState: 4, bufferedAhead: 12, rate: 1, ...patch,
});
const frame = (now: number, currentTime: number, mediaTime: number, patch: Partial<MediaSyncFrame> = {}): MediaSyncFrame => ({
  ...sample(now, currentTime, patch), mediaTime,
});

describe('MediaSyncGuard', () => {
  it('ignores aligned 3x playback and normal resume settles', () => {
    const guard = new MediaSyncGuard();
    guard.observeFrame(frame(0, 10, 10, { rate: 3 }));
    expect(guard.inspect(sample(300, 10.9, { rate: 3 }))).toBeNull();
    for (let i = 1; i <= 12; i++) {
      const current = 10 + i * 0.45;
      guard.observeFrame(frame(i * 300, current, current - 0.04, { rate: 3 }));
      expect(guard.inspect(sample(i * 300 + 100, current + 0.3, { rate: 3 }))).toBeNull();
    }

    guard.observeFrame(frame(4000, 20, 19.2));
    expect(guard.inspect(sample(4700, 20.7))).toBeNull();
    expect(guard.inspect(sample(4800, 20.8, { paused: true }))).toBeNull();
    expect(guard.inspect(sample(5000, 20.9, { paused: true }))).toBeNull();
    expect(guard.inspect(sample(5300, 20.9))).toBeNull();
    guard.observeFrame(frame(5400, 21, 21));
    expect(guard.inspect(sample(6000, 21.6))).toBeNull();
  });

  it('soft corrects sustained skew, then reloads if drift persists', () => {
    const guard = new MediaSyncGuard();
    guard.observeFrame(frame(0, 10, 10));
    expect(guard.inspect(sample(250, 10.25))).toBeNull();
    guard.observeFrame(frame(600, 10.6, 9.8));
    expect(guard.inspect(sample(1000, 11))).toBeNull();
    expect(guard.inspect(sample(1500, 11.5))).toBeNull();
    expect(guard.inspect(sample(2100, 12.1))).toBe('soft-seek');

    // Frames still arriving with the same offset during the settle window must
    // not immediately re-trigger; sustained drift afterwards reloads the source.
    guard.observeFrame(frame(2200, 12.2, 11.4));
    guard.observeFrame(frame(2700, 12.7, 11.9));
    guard.observeFrame(frame(3200, 13.2, 12.4));
    expect(guard.inspect(sample(3000, 13))).toBeNull();
    guard.observeFrame(frame(3600, 13.6, 12.8));
    expect(guard.inspect(sample(4000, 14))).toBeNull();
    expect(guard.inspect(sample(5100, 15.1))).toBe('reload');
  });

  it('detects a stalled video frame pipeline while audio keeps moving', () => {
    const guard = new MediaSyncGuard();
    guard.observeFrame(frame(0, 10, 10));
    expect(guard.inspect(sample(600, 10.6))).toBeNull();
    expect(guard.inspect(sample(1500, 11.5))).toBeNull();
    expect(guard.inspect(sample(2400, 12.4))).toBe('soft-seek');
    expect(guard.inspect(sample(3000, 13))).toBeNull();
    expect(guard.inspect(sample(4000, 14))).toBeNull();
  });

  it('starts a fresh frame watchdog after seek or pause even without new frames', () => {
    const guard = new MediaSyncGuard();
    guard.observeFrame(frame(0, 10, 10));
    guard.inspect(sample(600, 10.6));
    expect(guard.inspect(sample(900, 10.9, { seeking: true }))).toBeNull();
    expect(guard.inspect(sample(1200, 11.2))).toBeNull();
    expect(guard.inspect(sample(2100, 12.1))).toBeNull();
    expect(guard.inspect(sample(3200, 13.2))).toBe('soft-seek');
  });

  it('does not treat pauses, seeks, rate changes, hidden playback or low buffer as drift', () => {
    const guard = new MediaSyncGuard();
    guard.observeFrame(frame(0, 10, 10));
    guard.observeFrame(frame(700, 10.7, 9.9));
    expect(guard.inspect(sample(1300, 13, { seeking: true }))).toBeNull();
    expect(guard.inspect(sample(1400, 13))).toBeNull();
    expect(guard.inspect(sample(1600, 13.2, { rate: 2 }))).toBeNull();
    expect(guard.inspect(sample(1900, 13.8, { rate: 2 }))).toBeNull();
    expect(guard.inspect(sample(2300, 14.4, { rate: 2, bufferedAhead: 0.02 }))).toBeNull();
    expect(guard.inspect(sample(2800, 15, { rate: 2, enabled: false }))).toBeNull();
    guard.observeFrame(frame(3400, 16, 16, { rate: 2 }));
    expect(guard.inspect(sample(3600, 16.4, { rate: 2 }))).toBeNull();
    expect(guard.inspect(sample(4500, 18.2, { rate: 2 }))).toBeNull();
  });

  it('resets escalation history after sustained healthy playback', () => {
    const guard = new MediaSyncGuard();
    guard.observeFrame(frame(0, 10, 10));
    guard.inspect(sample(600, 10.6));
    guard.observeFrame(frame(700, 10.7, 9.9));
    guard.observeFrame(frame(2150, 12.15, 11.35));
    expect(guard.inspect(sample(2200, 12.2))).toBe('soft-seek');
    let now = 2200, current = 12.2;
    for (let index = 0; index < 60; index++) {
      now += 250;
      current += 0.25;
      guard.observeFrame(frame(now, current, current));
      expect(guard.inspect(sample(now + 100, current + 0.1))).toBeNull();
    }
    guard.observeFrame(frame(now + 300, current + 0.3, current - 0.5));
    guard.observeFrame(frame(now + 2000, current + 2, current + 1.2));
    expect(guard.inspect(sample(now + 2100, current + 2.1))).toBe('soft-seek');
  });
});
