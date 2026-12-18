import { describe, expect, it } from 'vitest';
import { AUTO_LOAD_DISTANCE, RANK_PREFETCH_LIMIT, canAutoLoadMore, isNearCatalogEnd, shouldAutoLoadNow, shouldPrefetchNextBatch } from './catalog-autoload';

const ready = {
  hasMore: true, loading: false, moreLoading: false, moreError: false,
  cursor: 'next-page', attemptedCursor: '',
};

describe('目录滚动自动续页', () => {
  it('首屏成功且游标未尝试时才允许自动请求', () => {
    expect(canAutoLoadMore(ready)).toBe(true);
    expect(canAutoLoadMore({ ...ready, hasMore: false })).toBe(false);
    expect(canAutoLoadMore({ ...ready, loading: true })).toBe(false);
    expect(canAutoLoadMore({ ...ready, moreLoading: true })).toBe(false);
    expect(canAutoLoadMore({ ...ready, moreError: true })).toBe(false);
    expect(canAutoLoadMore({ ...ready, cursor: '' })).toBe(false);
    expect(canAutoLoadMore({ ...ready, attemptedCursor: 'next-page' })).toBe(false);
  });

  it('进入容器底部提前量时触发，远离底部不预取', () => {
    expect(isNearCatalogEnd(899, 900)).toBe(true);
    expect(isNearCatalogEnd(900 + AUTO_LOAD_DISTANCE, 900)).toBe(true);
    expect(isNearCatalogEnd(900 + AUTO_LOAD_DISTANCE + 1, 900)).toBe(false);
    expect(isNearCatalogEnd(Number.NaN, 900)).toBe(false);
  });

  it('短页允许首次自动补页，长页首屏不提前请求', () => {
    expect(shouldAutoLoadNow(true, {
      sentinelTop: 620, viewportBottom: 800, scrollTop: 0, scrollHeight: 700, clientHeight: 800,
    })).toBe(true);
    expect(shouldAutoLoadNow(true, {
      sentinelTop: 960, viewportBottom: 800, scrollTop: 0, scrollHeight: 1200, clientHeight: 800,
    })).toBe(false);
    expect(shouldAutoLoadNow(true, {
      sentinelTop: 760, viewportBottom: 800, scrollTop: 400, scrollHeight: 700, clientHeight: 800,
    })).toBe(true);
    expect(shouldAutoLoadNow(true, {
      sentinelTop: 760, viewportBottom: 800, scrollTop: 400, scrollHeight: 1300, clientHeight: 800,
    })).toBe(false);
    expect(shouldAutoLoadNow(false, {
      sentinelTop: 1400, viewportBottom: 900, scrollTop: 300, scrollHeight: 1800, clientHeight: 900,
    })).toBe(false);
    expect(shouldAutoLoadNow(false, {
      sentinelTop: 1300, viewportBottom: 900, scrollTop: 300, scrollHeight: 1800, clientHeight: 900,
    })).toBe(true);
  });
});

describe('排行榜后台连续补批', () => {
  const state = {
    hasMore: true, loading: false, moreLoading: false, moreError: false,
    cursor: 'next-page', count: 10,
  };

  it('排行榜首批完成后无需滚动就允许继续补批', () => {
    expect(shouldPrefetchNextBatch('rank', state)).toBe(true);
    expect(shouldPrefetchNextBatch('rank', { ...state, loading: true })).toBe(false);
    expect(shouldPrefetchNextBatch('rank', { ...state, moreLoading: true })).toBe(false);
    expect(shouldPrefetchNextBatch('rank', { ...state, moreError: true })).toBe(false);
    expect(shouldPrefetchNextBatch('rank', { ...state, hasMore: false })).toBe(false);
    expect(shouldPrefetchNextBatch('rank', { ...state, cursor: '' })).toBe(false);
  });

  it('达到全部加载完成或保护上限后停止，不自动补其它目录页', () => {
    expect(shouldPrefetchNextBatch('rank', { ...state, count: 99, hasMore: false })).toBe(false);
    expect(shouldPrefetchNextBatch('rank', { ...state, count: RANK_PREFETCH_LIMIT })).toBe(false);
    for (const page of ['browse', 'search', 'recommend', 'discover']) {
      expect(shouldPrefetchNextBatch(page, state)).toBe(false);
    }
  });

  it('首屏仍在后台刷新时先不按旧游标自动补批', () => {
    expect(shouldPrefetchNextBatch('rank', { ...state, updating: true })).toBe(false);
    expect(shouldPrefetchNextBatch('rank', { ...state, updating: false })).toBe(true);
  });
});
