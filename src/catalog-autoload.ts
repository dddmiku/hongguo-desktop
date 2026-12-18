export const AUTO_LOAD_DISTANCE = 480;

/**
 * 排行榜是有限榜单（实测全部 21 个官方榜单在 50–101 部内结束）。
 * 连续后台补批直到 hasMore=false；500 只是防止异常上游游标的保护上限。
 */
export const RANK_PREFETCH_LIMIT = 500;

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

/** 排行榜进入页面或切榜后持续补批到全部榜单，不等待用户滚动。 */
export function shouldPrefetchNextBatch(page: string, state: {
  hasMore: boolean;
  loading: boolean;
  moreLoading: boolean;
  moreError: boolean;
  updating?: boolean;
  cursor: string;
  count: number;
  limit?: number;
}) {
  // 首屏仍在后台刷新时不能按旧游标自动补批，否则会把上一轮会话的
  // 续页拼进刷新后的新榜单里。等刷新完成后再从确认过的游标继续。
  return page === 'rank' && !state.updating && state.hasMore && !state.loading && !state.moreLoading
    && !state.moreError && !!state.cursor && state.count < (state.limit ?? RANK_PREFETCH_LIMIT);
}

/**
 * 搜索/推荐/片库仍只在接近容器底部时续页，避免进入页面就连续翻页；
 * 排行榜由 shouldPrefetchNextBatch 连续补批到全部加载完毕。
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
