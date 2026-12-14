export const AUTO_LOAD_DISTANCE = 480;

export interface AutoLoadGuard {
  hasMore: boolean;
  loading: boolean;
  moreLoading: boolean;
  moreError: boolean;
  cursor: string;
  attemptedCursor: string;
}

/** 只在首屏成功、无页内错误且游标确实变化时允许自动续页。 */
export function canAutoLoadMore(state: AutoLoadGuard) {
  return state.hasMore && !state.loading && !state.moreLoading && !state.moreError
    && !!state.cursor && state.attemptedCursor !== state.cursor;
}

/** 以滚动容器底边为基准，提前一个屏段取下一页。 */
export function isNearCatalogEnd(sentinelTop: number, viewportBottom: number, distance = AUTO_LOAD_DISTANCE) {
  return Number.isFinite(sentinelTop) && Number.isFinite(viewportBottom) && sentinelTop <= viewportBottom + distance;
}

/**
 * 首屏只有内容短到无法滚动时主动补页；其余情况必须等滚动事件，
 * 避免进入页面或刷新后就擅自连续翻页。
 */
export function shouldAutoLoadNow(initial: boolean, state: {
  sentinelTop: number;
  viewportBottom: number;
  scrollTop: number;
  scrollHeight: number;
  clientHeight: number;
}) {
  if (!initial) return isNearCatalogEnd(state.sentinelTop, state.viewportBottom);
  return state.clientHeight > 0 && state.scrollHeight <= state.clientHeight + 1;
}
