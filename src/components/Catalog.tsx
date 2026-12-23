/**
 * 红果桌面片库与推荐、榜单、搜索。参考 1.5.40 卡片及季数摘要。
 * 首批与续页合并 → 展示作品季数和标签 → 保留收藏、进度与明细动作。
 * 依赖 React 与桌面桥，page、genre、query 来自 App。
 */
import { ArrowRight, Bookmark, CalendarHeart, Check, ChevronDown, Film, Flame, Grid2X2, LoaderCircle, Play, RefreshCw, Search, SlidersHorizontal, ThumbsUp, TrendingUp } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import type { ContentGender, Genre, HistoryItem, Series, WatchBadge } from '../../shared/contracts';
import { Empty, Failure, Poster, message } from './ui';
import { canAutoLoadMore, shouldAutoLoadNow, shouldPrefetchNextBatch } from '../catalog-autoload';
import { isConfirmedEmptySearch, readCatalog, writeCatalog } from '../catalog-cache';
import { isExpiredCursor, mergeContinuation, resumableCursor, uniqueCatalogItems } from '../catalog-pagination';
import type { CatalogFilterGroup, CatalogFilters, CatalogResult } from '../catalog-cache';
import { catalogGroups, catalogPageFilters, catalogRoute, categoryKeys, categorySelected, contentGenderFilter, effectiveRankPanel, isRankFilterId, rankBoards, rankDefaultGenre, readCatalogSelection, resolveCatalogSelection, saveCatalogSelection, toggleRankFilterValue, updateCatalogSelection } from '../catalog-filters';
import type { CatalogPage, CatalogSelection, RankGenre } from '../catalog-filters';
import { continueWatchingLabel } from '../history-query';
import Discovery, { DiscoverySkeleton } from './Discovery';
import type { DiscoveryDestination } from './Discovery';
import CatalogCategories from './CatalogCategories';
import { CardBadges, useWatchBadges } from './WatchBadges';
import { SeasonCount, SeriesMeta } from './SeasonCount';
import { genreTags } from '../season-info';
import './Catalog.css';

export type { CatalogPage } from '../catalog-filters';
interface Props { page: CatalogPage; query: string; genre: Genre; contentGender: ContentGender; accountKey: string; favorites: Series[]; history: HistoryItem[]; onOpen: (series: Series, play?: boolean, progress?: HistoryItem) => void; onFavorite: (series: Series) => void; onPrefetch?: (series: Series) => void; paused?: boolean; watchSignal?: string; onGenre: (genre: Genre) => void; onReady?: () => void; onNavigate?: (page: DiscoveryDestination, genre?: Genre) => void; }
const genres: { id: Genre; title: string }[] = [{ id: 'short_play', title: '真人短剧' }, { id: 'comic_series', title: '漫剧' }, { id: 'ai_series', title: 'AI 剧' }];
const titles = { discover: '发现好剧', recommend: '为你推荐', rank: '热播排行榜', browse: '探索片库', search: '搜索结果' };
const subtitles = { discover: '热门剧集与新故事，找到下一部想看的剧。', recommend: '来自红果推荐流，刷新看看更多故事。', rank: '按热度或更新时间，看看大家正在追什么。', browse: '按题材和排序筛选，轻松找到想看的作品。', search: '搜索剧名、演员或关键词。' };
// 排行榜首屏与手动刷新统一取小批次，续页按小批次继续，不重复聚合整榜。
const RANK_FIRST_BATCH = 10, RANK_CONTINUE_BATCH = 27;
function rankFilterGroups(filters?: CatalogFilters): CatalogFilterGroup[] {
  const rows = Array.isArray(filters) ? filters : filters?.groups || [];
  return rows.filter(row => row && typeof row.type === 'string' && Array.isArray(row.items)).map(row => ({
    type: row.type, name: row.name || row.type,
    items: row.items.filter(item => item && (item.id === '' || isRankFilterId(item.id)) && typeof item.name === 'string').slice(0, 200),
  })).filter(row => row.items.length > 0).slice(0, 24);
}

function compactStatValue(text: string) {
  const match = /^([0-9]+(?:\.[0-9]+)?\s*[万亿]?)(?:次?点赞|人?预约|收藏|热度|推荐|热搜|期待)?$/u.exec(text.trim());
  return match ? match[1].replace(/\s+/gu, '') : text;
}

export function SeriesCard({ series, index, favorite, onOpen, onFavorite, onPrefetch, badge }: { series: Series; index?: number; favorite: boolean; onOpen: () => void; onFavorite: () => void; onPrefetch?: () => void; badge?: WatchBadge }) {
  const hoverTimer = useRef<ReturnType<typeof setTimeout>|undefined>(undefined);
  useEffect(() => () => clearTimeout(hoverTimer.current), []);
  // 鼠标在卡片上停留片刻先预取详情，真正点击时直接命中本地缓存。
  const startPrefetch = () => { clearTimeout(hoverTimer.current); if (onPrefetch) hoverTimer.current = setTimeout(onPrefetch, 220); };
  const cancelPrefetch = () => clearTimeout(hoverTimer.current);
  const statText = (value: unknown) => typeof value === 'string' ? value.trim().slice(0, 80) : '';
  const stats = [
    { kind: 'recommend', text: statText(series.recommendText), icon: <TrendingUp size={12} /> },
    { kind: 'heat', text: statText(series.heatText), icon: <Flame size={11} /> },
    { kind: 'like', text: statText(series.likeText), icon: <ThumbsUp size={11} /> },
    { kind: 'favorite', text: statText(series.favoriteText), icon: <Bookmark size={11} /> },
    { kind: 'expect', text: statText(series.expectText), icon: <Flame size={11} /> },
    { kind: 'reserve', text: statText(series.reserveText), icon: <CalendarHeart size={11} /> },
  ].filter(item => !!item.text);
  const visibleStats = stats.slice(0, 2);
  const statsSummary = stats.map(item => item.text).join(' · ');
  const watched = !!badge?.watched;
  return <article className="series-card" data-series-id={series.id} onMouseEnter={startPrefetch} onMouseLeave={cancelPrefetch}>
    <button className="series-poster-button" onClick={onOpen} aria-label={`查看 ${series.title}`}>
      <Poster cover={series.cover} title={series.title} />
      {index !== undefined && <span className={`rank-number rank-${index + 1}`}>{String(index + 1).padStart(2, '0')}</span>}
      {!watched && <span className="poster-label">{series.totalEpisodes ? `${series.totalEpisodes} 集` : '连载中'}</span>}
      <CardBadges series={series} badge={badge} hasRank={index !== undefined} />
      <span className="poster-play"><Play size={27} fill="currentColor" /></span>
    </button>
    <div className="series-info">
      <button className="series-title" title={series.title} onClick={onOpen}>{series.title}</button>
      <button className={`card-favorite ${favorite ? 'saved' : ''}`} onClick={onFavorite} aria-label={`${favorite ? '取消收藏' : '收藏'} ${series.title}`}>{favorite ? <Check size={16} /> : <Bookmark size={16} />}</button>
      <SeriesMeta series={series}/>
      {visibleStats.length > 0 && <div className="series-stats" aria-label="作品数据" title={statsSummary}>{visibleStats.map((item, idx) => <span className={`series-stat ${item.kind} ${idx === 0 ? 'primary' : 'secondary'}`} key={item.kind} title={item.text}>{item.icon}<span className="series-stat-value">{idx === 0 ? item.text : compactStatValue(item.text)}</span></span>)}</div>}
    </div>
  </article>;
}

export default function Catalog({ page, query, genre, contentGender, accountKey, favorites, history, onOpen, onFavorite, onPrefetch, paused, watchSignal, onGenre, onReady, onNavigate }: Props) {
  // 只有用户主动点过排行榜页签，才记忆其选择；否则排行榜固定默认第一个页签。
  const [rankPicked, setRankPicked] = useState<RankGenre>(rankDefaultGenre);
  const rankGenre = page === 'rank' ? rankPicked : genre;
  const preferenceKey = `${page}:${page === 'rank' ? rankGenre : genre}`;
  const [selection, setSelection] = useState(() => ({ scope: preferenceKey, value: readCatalogSelection(preferenceKey) }));
  const savedSelection = selection.scope === preferenceKey ? selection.value : readCatalogSelection(preferenceKey);
  const selected = resolveCatalogSelection(savedSelection, contentGender);
  const rankFilterScope = page === 'rank' ? `${rankGenre}:${selected.board}` : '';
  const changeSelection = (patch: Partial<CatalogSelection>) => {
    const value = updateCatalogSelection(savedSelection, patch);
    saveCatalogSelection(preferenceKey, value);
    setSelection({ scope: preferenceKey, value });
  };
  const [reload, setReload] = useState(0), [filterReload, setFilterReload] = useState(0);
  // A private result and its in-flight request belong to the account that opened it.
  const catalogPath = catalogRoute(page, query, genre, selected, rankGenre, contentGenderFilter(contentGender));
  // Ranking pages request a small first batch so the grid paints immediately.
  // A cached board refreshes against the full 99-work batch while old cards stay visible.
  const path = catalogPath;
  const rankOptions = page === 'rank' ? { timeout: 180000 } : undefined;
  const cacheKey = path + (page === 'recommend' || page === 'search' ? `#account=${accountKey}` : '');
  const initial = readCatalog(cacheKey);
  const [rankFilterState, setRankFilterState] = useState<{ scope: string; groups: CatalogFilterGroup[] }>(() => ({
    scope: rankFilterScope, groups: page === 'rank' ? rankFilterGroups(initial?.filters) : [],
  }));
  const [items, setItems] = useState<Series[]>(initial?.items || []), [loading, setLoading] = useState(true), [error, setError] = useState('');
  // A restored prefix is display-only: its continuation token died with the
  // previous app session, so wait for the live first page before offering more.
  const [cursor, setCursor] = useState(''), [hasMore, setHasMore] = useState(false), [moreLoading, setMoreLoading] = useState(false), [moreRecovered, setMoreRecovered] = useState(false);
  const [filterState, setFilterState] = useState<{ genre: Genre; groups: CatalogFilterGroup[] }>(() => ({ genre, groups: catalogGroups(initial?.filters || readCatalog(`/catalog/filters?genre=${genre}`)?.filters) }));
  const groups = filterState.genre === genre ? filterState.groups : catalogGroups(readCatalog(`/catalog/filters?genre=${genre}`)?.filters);
  const [filterLoading, setFilterLoading] = useState(false), [filterError, setFilterError] = useState('');
  const generation = useRef(0), scope = useRef(''), liveScope = useRef(''), force = useRef(false), ready = useRef(onReady);
  const moreInFlight = useRef(false), attemptedCursor = useRef(''), loadMoreRef = useRef<() => void>(() => {});
  const loadMoreSentinel = useRef<HTMLDivElement>(null);
  const [liveRevision, setLiveRevision] = useState(0);
  ready.current = onReady;
  const [cached, setCached] = useState(!!initial), [updating, setUpdating] = useState(false), [slow, setSlow] = useState(false);
  const [moreError, setMoreError] = useState(false);
  const showCategories = page === 'browse', filtered = showCategories && categorySelected(selected);
  useEffect(() => {
    if (!showCategories) return;
    const key = `/catalog/filters?genre=${genre}`, known = readCatalog(key);
    let cancelled = false;
    if (known?.filters) setFilterState({ genre, groups: catalogGroups(known.filters) });
    setFilterLoading(!known?.filters); setFilterError('');
    void window.hongguo.request<CatalogResult>(key).then(data => {
      if (cancelled) return;
      setFilterState({ genre, groups: catalogGroups(data.filters) }); writeCatalog(key, data);
    }).catch(error => { if (!cancelled) setFilterError(message(error)); }).finally(() => { if (!cancelled) setFilterLoading(false); });
    return () => { cancelled = true; };
  }, [genre, showCategories, filterReload]);
  useEffect(() => {
    const id = ++generation.current;
    const known = readCatalog(cacheKey), forced = force.current; force.current = false;
    let poll: ReturnType<typeof setTimeout> | undefined, polls = 0, first = true;
    const apply = (data: CatalogResult, retained = false, manual = false) => {
      const keep = !retained && !data.items?.length && (
        (page === 'discover' && !!readCatalog(cacheKey)?.items.length) ||
        (page === 'search' && !isConfirmedEmptySearch(data))
      );
      const resumable = data.resumable === true, cachedView = retained || !!data.cached;
      // A server-cached first page must not shrink a longer persisted list
      // whose prefix still matches; rankings changed only when the prefix differs.
      const preservePrefix = !retained && !manual && resumable && !!known
        && known.items.length > (data.items?.length || 0)
        && (data.items || []).every((item, index) => known.items[index]?.id === item.id);
      if (!keep && !preservePrefix) {
        setItems(uniqueCatalogItems(data.items || []));
        setCursor(resumableCursor(cachedView, data.cursor, resumable));
        setHasMore((resumable || !cachedView) && !!data.hasMore);
      }
      if (!retained) { liveScope.current = cacheKey; setLiveRevision(value => value + 1); }
      setCached(keep || retained || !!data.cached);
      setUpdating(!!data.updating);
      if (page === 'browse' && data.filters) { setFilterState({ genre, groups: catalogGroups(data.filters) }); setFilterError(''); }
      if (page === 'rank' && data.filters) setRankFilterState({ scope: rankFilterScope, groups: rankFilterGroups(data.filters) });
      return preservePrefix;
    };
    if (scope.current !== cacheKey) {
      liveScope.current = '';
      if (known) apply(known, true); else { setItems([]); setCursor(''); setHasMore(false); setCached(false); }
    }
    scope.current = cacheKey;
    moreInFlight.current = false;
    attemptedCursor.current = '';
    setLoading(true); setSlow(false); setError(''); setMoreError(false); setMoreLoading(false); setMoreRecovered(false);
    if (known) requestAnimationFrame(() => ready.current?.());
    const slowTimer = setTimeout(() => { if (id === generation.current) setSlow(true); }, 6000);
    const request = async (refresh = false) => {
      try {
        const target = page === 'rank' ? `${path}&limit=${RANK_FIRST_BATCH}` : path;
        const data = await window.hongguo.request<CatalogResult>(target + (refresh && (page === 'discover' || page === 'recommend' || page === 'search' || page === 'rank') ? '&refresh=true' : ''), rankOptions);
        if (id !== generation.current) return;
        const preserved = apply(data, false, refresh);
        const filtersForCache = catalogPageFilters(page, data.filters, rankGroups, groups);
        if (!preserved) writeCatalog(cacheKey, filtersForCache ? { ...data, filters: filtersForCache } : data);
        setError(data.warning || '');
        if (first) { first = false; requestAnimationFrame(() => ready.current?.()); }
        if (data.updating && polls++ < 10) poll = setTimeout(() => void request(), 1500);
        else setUpdating(false);
      } catch (e) { if (id === generation.current) { setError(message(e)); setUpdating(false); } }
      finally { if (id === generation.current) { setLoading(false); setSlow(false); clearTimeout(slowTimer); if (first) { first = false; requestAnimationFrame(() => ready.current?.()); } } }
    };
    void request(forced);
    return () => { generation.current++; clearTimeout(slowTimer); clearTimeout(poll); };
  }, [path, cacheKey, page, reload]);
  const refresh = () => { force.current = true; setReload(v => v + 1); };
  const continuationRoute = (token: string) => page === 'rank'
    ? `${path}&limit=${RANK_CONTINUE_BATCH}&cursor=${encodeURIComponent(token)}`
    : `${path}&cursor=${encodeURIComponent(token)}`;
  const freshRoute = page === 'rank'
    ? `${path}&limit=${RANK_FIRST_BATCH}&refresh=true`
    : `${path}${path.includes('?') ? '&' : '?'}refresh=true`;
  const loadMore = async (retry = false) => {
    if (moreInFlight.current || moreLoading || loading || updating || !hasMore || !cursor || (!retry && moreError)) return;
    moreInFlight.current = true;
    const id = generation.current; setMoreLoading(true);
    const commit = (pageData: CatalogResult, recovered = false) => {
      if (id !== generation.current) return;
      setItems(current => {
        const merged = mergeContinuation(current, { items: pageData.items || [], hasMore: !!pageData.hasMore, cursor: pageData.cursor || '' });
        const cachedFilters = catalogPageFilters(page, pageData.filters, rankGroups, groups);
        writeCatalog(cacheKey, { ...pageData, ...(cachedFilters ? { filters: cachedFilters } : {}), items: merged.items });
        setHasMore(merged.hasMore); setCursor(merged.cursor);
        return merged.items;
      });
      setError(pageData.warning || ''); setMoreError(false); setMoreRecovered(recovered);
    };
    try {
      let pageData: CatalogResult, recovered = false;
      try { pageData = await window.hongguo.request<CatalogResult>(continuationRoute(cursor), rankOptions); }
      catch (error) {
        if (!isExpiredCursor(error)) throw error;
        // The continuation token expired (for example after the window sat
        // idle). Reload this exact filter/board session and resume one page
        // from its fresh cursor instead of dropping the user into a retry.
        // Bypass a cached first page: it may still carry the same dead token.
        const fresh = await window.hongguo.request<CatalogResult>(freshRoute, rankOptions);
        if (id !== generation.current) return;
        recovered = true;
        if (!fresh.cursor) { commit({ ...fresh, items: [], hasMore: false, cursor: '' }, true); return; }
        pageData = await window.hongguo.request<CatalogResult>(continuationRoute(fresh.cursor), rankOptions);
      }
      commit(pageData, recovered);
    } catch (e) { if (id === generation.current) { setError(message(e)); setMoreError(true); } }
    finally { if (id === generation.current) { moreInFlight.current = false; setMoreLoading(false); } }
  };
  loadMoreRef.current = () => { void loadMore(); };
  useEffect(() => {
    if (paused || !shouldPrefetchNextBatch(page, { hasMore, loading, moreLoading, moreError, updating, cursor, count: items.length })) return;
    if (scope.current !== cacheKey || liveScope.current !== cacheKey) return;
    if (attemptedCursor.current === cursor) return;
    const timer = setTimeout(() => {
      if (scope.current !== cacheKey || liveScope.current !== cacheKey) return;
      if (attemptedCursor.current === cursor) return;
      attemptedCursor.current = cursor;
      loadMoreRef.current();
    }, 0);
    return () => clearTimeout(timer);
  }, [page, hasMore, loading, moreLoading, moreError, updating, cursor, items.length, cacheKey, liveRevision, paused]);
  useEffect(() => {
    if (paused || page === 'discover' || updating || !hasMore || loading || moreLoading || moreError || !cursor) return;
    const sentinel = loadMoreSentinel.current;
    const scroller = sentinel?.closest('.content-scroll') as HTMLElement | null;
    if (!sentinel || !scroller) return;
    let frame = 0, disposed = false;
    const guard = () => canAutoLoadMore({ hasMore, loading, moreLoading, moreError, cursor, attemptedCursor: attemptedCursor.current })
      && scope.current === cacheKey && liveScope.current === cacheKey;
    const inspect = (initial: boolean) => {
      if (disposed || !guard() || !sentinel.getClientRects().length || scroller.clientHeight <= 0) return;
      const marker = sentinel.getBoundingClientRect(), view = scroller.getBoundingClientRect();
      if (!shouldAutoLoadNow(initial, {
        sentinelTop: marker.top, viewportBottom: view.bottom, scrollTop: scroller.scrollTop,
        scrollHeight: scroller.scrollHeight, clientHeight: scroller.clientHeight,
      })) return;
      attemptedCursor.current = cursor;
      loadMoreRef.current();
    };
    const schedule = () => {
      if (disposed) return;
      if (frame) cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => { frame = 0; inspect(false); });
    };
    const resize = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => {
      if (disposed) return;
      if (frame) cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => { frame = 0; inspect(true); });
    });
    scroller.addEventListener('scroll', schedule, { passive: true });
    resize?.observe(scroller);
    frame = requestAnimationFrame(() => { frame = 0; inspect(true); });
    return () => {
      disposed = true;
      cancelAnimationFrame(frame);
      scroller.removeEventListener('scroll', schedule);
      resize?.disconnect();
    };
  }, [page, hasMore, loading, moreLoading, moreError, updating, cursor, cacheKey, items.length, liveRevision, paused]);
  // A cached page must already have its full height when the parent's layout effect restores scrolling.
  const visibleItems = scope.current === cacheKey ? items : initial?.items || [];
  const badges = useWatchBadges(visibleItems, `${accountKey}:${watchSignal || ''}`);
  const ids = new Set(favorites.map(s => s.id)), hero = visibleItems[0];
  // 排行榜页签顺序按运营确认：系列剧 -> 漫剧 -> AI 剧 -> 真人短剧，默认落第 1 项。
  const rankOrder: RankGenre[] = ['series', 'comic_series', 'ai_series', 'short_play'];
  const rankTitles: Record<string, string> = { series: '系列剧', comic_series: '漫剧', ai_series: 'AI 剧', short_play: '真人短剧' };
  const tabs: { id: RankGenre; title: string }[] = page === 'rank' ? rankOrder.map(id => ({ id, title: rankTitles[id] })) : genres;
  const activeGenre = page === 'rank' ? rankGenre : genre, boards = rankBoards(rankGenre);
  const activeBoard = boards.find(board => board.id === selected.board) || boards[0];
  const activeBoardTitle = activeBoard?.title || '推荐榜';
  const pageTitle = page === 'rank' ? `${rankTitles[activeGenre]}排行榜` : titles[page];
  const pageSubtitle = page === 'rank' ? `${activeBoardTitle} · 官方榜单按顺序展示。` : subtitles[page];
  const rankGroups = page === 'rank' ? (rankFilterState.scope === rankFilterScope ? rankFilterState.groups : rankFilterGroups(readCatalog(cacheKey)?.filters)) : [];
  const panelGroups = rankGroups.filter(group => group.type !== 'rank_background');
  const backgroundGroups = rankGroups.filter(group => group.type === 'rank_background');
  const panelIds = (selected.rankPanel || '').split(',').filter(Boolean), backgroundIds = (selected.rankBackground || '').split(',').filter(Boolean);
  const effectivePanelIds = effectiveRankPanel(selected.rankPanel, rankGroups, contentGender);
  const selectedFilterNames = rankGroups.flatMap(group => {
    const active = group.type === 'rank_background' ? backgroundIds : effectivePanelIds;
    return group.items.filter(item => !!item.id && active.includes(item.id)).map(item => item.name);
  });
  const rankFilterLabel = selectedFilterNames.length ? `分类 · ${selectedFilterNames.slice(0, 2).join('、')}${selectedFilterNames.length > 2 ? ` +${selectedFilterNames.length - 2}` : ''}` : '分类';
  const rankMenuRef = useRef<HTMLDetailsElement>(null);
  const toggleRankFilter = (group: CatalogFilterGroup, id: string) => {
    const source = group.type === 'rank_background' ? backgroundIds : panelIds;
    const next = toggleRankFilterValue(group, id, source).filter(Boolean).join(',');
    changeSelection(group.type === 'rank_background' ? { rankBackground: next } : { rankPanel: next });
  };
  const rankMenu = page === 'rank' && rankGroups.length > 0 && <details className="rank-filter-menu" ref={rankMenuRef}>
    <summary aria-label={`选择榜单分类，当前${rankFilterLabel}`}><SlidersHorizontal size={14} /><span>{rankFilterLabel}</span><ChevronDown size={14} /></summary>
    <div className="rank-filter-panel">
      <div className="rank-filter-panel-head"><strong>榜单分类</strong><button type="button" onClick={() => changeSelection({ rankPanel: '', rankBackground: '' })}>重置</button></div>
      {[...panelGroups, ...backgroundGroups].map(group => {
        const active = group.type === 'rank_background' ? backgroundIds : effectivePanelIds;
        const activeInGroup = group.items.filter(item => !!item.id && active.includes(item.id));
        return <div className="rank-filter-group" key={`${group.type}-${group.name}`}>
          <span>{group.name}</span>
          <div>{group.items.map(item => {
            const pressed = item.id ? active.includes(item.id) : activeInGroup.length === 0;
            return <button type="button" className={pressed ? 'active' : ''} aria-pressed={pressed} key={item.id || 'all'} onClick={() => toggleRankFilter(group, item.id)}>{item.name}</button>;
          })}</div>
        </div>;
      })}
      <button type="button" className="rank-filter-done" onClick={() => { if (rankMenuRef.current) rankMenuRef.current.open = false; }}>查看所选榜单</button>
    </div>
  </details>;
  const rankGroupKey = rankGroups.map(group => `${group.type}:${group.items.map(item => item.id).join(',')}`).join('|');
  useEffect(() => {
    if (page !== 'rank' || !rankGroups.length) return;
    const allowed = new Set(rankGroups.flatMap(group => group.items.map(item => item.id)).filter(Boolean));
    const cleanPanel = panelIds.filter(id => allowed.has(id)).join(','), cleanBackground = backgroundIds.filter(id => allowed.has(id)).join(',');
    if (cleanPanel !== (selected.rankPanel || '') || cleanBackground !== (selected.rankBackground || '')) changeSelection({ rankPanel: cleanPanel, rankBackground: cleanBackground });
  }, [page, rankFilterScope, rankGroupKey, selected.rankPanel, selected.rankBackground]);
  const rankControls = page === 'rank' && <div className="rank-controls">
    <div className="chips" role="group" aria-label="排行榜类型">{boards.map(b => <button className={`chip ${selected.board === b.id ? 'active' : ''}`} aria-pressed={selected.board === b.id} key={b.id} onClick={() => changeSelection({ board: b.id, rankPanel: '', rankBackground: '' })}>{b.title}</button>)}</div>
    {rankMenu}
  </div>;
  const changeGenre = (value: RankGenre) => {
    if (page === 'rank') setRankPicked(value);
    if (value !== 'series') onGenre(value);
  };
  const filterBar = page !== 'search' && <div className="catalog-filter"><div className="genre-tabs" role="tablist" aria-label="作品类型">{tabs.map(g => <button key={g.id} role="tab" aria-selected={activeGenre === g.id} className={activeGenre === g.id ? 'active' : ''} onClick={() => changeGenre(g.id)}>{g.title}</button>)}</div>{rankControls}{(page === 'browse' || filtered) && <div className="chips catalog-sorts" role="group" aria-label="片单排序">{[{ id: 'hot_score', name: '热门' }, { id: 'online_time', name: '最新' }, { id: 'hot_collect', name: '收藏最多' }].map(option => <button key={option.id} className={`chip ${selected.sort === option.id ? 'active' : ''}`} aria-pressed={selected.sort === option.id} onClick={() => changeSelection({ sort: option.id })}>{option.name}</button>)}</div>}</div>;
  const activeFilters = groups.flatMap(group => { const key = categoryKeys[group.type], option = group.items.find(item => item.id === selected[key]); return option ? [{ key, name: option.name }] : []; });
  const categoryPanel = showCategories && <CatalogCategories groups={groups} selected={selected} loading={filterLoading} error={filterError} onChange={changeSelection} onRetry={() => setFilterReload(value => value + 1)} />;
  return <div className={`catalog-page catalog-${page} ${page === 'discover' ? 'discovery-page' : ''}`}><div className="page-heading"><div><h1>{page === 'search' ? `“${query}” 的搜索结果` : pageTitle}</h1><p>{page === 'search' && !loading && !error ? `找到 ${visibleItems.length} 部作品` : pageSubtitle}</p></div><div className="catalog-refresh"><span className="catalog-status" role="status">{visibleItems.length ? loading || updating ? '片单已显示，正在更新' : cached ? '已显示最近片单' : '' : slow ? '首次连接较慢，正在准备片单…' : ''}</span><button className="btn subtle refresh-button" onClick={refresh} disabled={loading}><RefreshCw size={16} className={loading || updating ? 'spin' : ''} />{page === 'recommend' ? '换一批' : '刷新'}</button></div></div>
    {filterBar}{categoryPanel}
    {loading && !visibleItems.length ? page === 'discover' ? <DiscoverySkeleton /> : <>{page === 'recommend' && <div className="hero-skeleton skeleton" />}<div className="series-grid">{Array.from({ length: 12 }, (_, i) => <div className="card-skeleton" key={i}><div className="skeleton" /><span className="skeleton" /><small className="skeleton" /></div>)}</div></> : error && !visibleItems.length ? <Failure text={error} retry={refresh} /> : !visibleItems.length ? <Empty title={page === 'search' ? '没有找到相关作品' : '暂时没有片单'} text={page === 'search' ? '试试完整剧名，或换一个关键词。' : '稍后刷新，看看有没有新故事。'} /> : <>
      {page === 'discover' ? <Discovery items={visibleItems} genre={genre} contentGender={contentGender} history={history} favorites={ids} reload={reload} watchSignal={watchSignal} onOpen={onOpen} onFavorite={onFavorite} onNavigate={onNavigate} /> : <>
      {page === 'recommend' && !filtered && hero && <>
        <div className="feature-layout"><section className="hero feature-main"><div className="feature-backdrop"><Poster cover={hero.cover} title={hero.title} priority /><div /></div><div className="hero-copy"><span className="hero-kicker"><Film size={15} />{page === 'recommend' ? '为你挑选' : '现在值得看'}</span><h2>{hero.title}</h2><p>{hero.intro || '打开剧集详情，选择想看的那一集。'}</p><div className="hero-tags"><SeasonCount series={hero}/>{genreTags(hero).slice(0, 3).map(tag => <span key={tag}>{tag}</span>)}{hero.totalEpisodes > 0 && <span>{hero.totalEpisodes} 集</span>}{badges[hero.id]?.watched && <span className={`hero-watch-state${badges[hero.id].finished ? ' finished' : ''}`}>{badges[hero.id].finished ? '已看完' : `看到第${badges[hero.id].episode}集`}</span>}</div><div className="hero-actions"><button className="btn primary" onClick={() => onOpen(hero, true)}><Play size={18} fill="currentColor" />立即播放</button><button className="feature-detail" onClick={() => onOpen(hero)}>剧集详情<ArrowRight size={16} /></button></div></div></section>
          {visibleItems.length > 1 && <aside className="feature-picks"><div className="feature-picks-label">也值得一看</div>{visibleItems.slice(1, 3).map(s => <button className="feature-secondary" key={s.id} onClick={() => onOpen(s)} aria-label={`查看 ${s.title}`}><Poster cover={s.cover} title={s.title} /><span className="feature-secondary-shade" /><span className="feature-secondary-info"><strong>{s.title}</strong><small className="compact-meta"><SeasonCount series={s}/><span>{genreTags(s).slice(0, 2).join(' · ') || `${s.totalEpisodes} 集`}</span></small></span><span className="feature-secondary-play"><Play size={18} fill="currentColor" /></span></button>)}</aside>}
        </div>
        {history.length > 0 && <section className="continue-section"><div className="continue-title"><h3>接着看</h3><span>从上次停下的地方继续</span></div><div className="continue-strip">{history.map(item => <button key={item.series.id} className="continue-card" onClick={() => onOpen(item.series, true, item)} aria-label={`继续观看 ${item.series.title}`}><Poster cover={item.series.cover} title={item.series.title} /><span><strong>{item.series.title}</strong><small>{continueWatchingLabel(item)}</small></span><Play size={16} fill="currentColor" /></button>)}</div></section>}
      </>}

      <div className="section-heading catalog-results"><h2>{page === 'rank' ? <><TrendingUp size={21} />{`${rankTitles[activeGenre]} · ${activeBoardTitle}`}</> : page === 'search' ? <><Search size={21} />相关作品</> : <><Grid2X2 size={20} />{filtered ? activeFilters.map(option => option.name).join(' · ') || '分类作品' : page === 'browse' ? '全部作品' : '值得追的故事'}</>}</h2><span>{visibleItems.length} 部作品{hasMore ? ' · 可继续浏览' : ''}</span></div>
<div className="series-grid">{visibleItems.map((s, i) => <SeriesCard key={s.id} series={s} index={page === 'rank' ? i : undefined} favorite={ids.has(s.id)} onOpen={() => onOpen(s)} onFavorite={() => onFavorite(s)} onPrefetch={onPrefetch ? () => onPrefetch(s) : undefined} badge={badges[s.id]} />)}</div>
      </>}
      {moreRecovered && !error && <p className="catalog-recovered" role="status">{page === 'search' ? '搜索结果已更新' : page === 'browse' ? '片单已更新' : '榜单已更新'}，已自动继续加载</p>}
      {error && <div className="catalog-warning" role="status"><span>{visibleItems.length ? '已保留片单。' : ''}{error}</span><button className="btn subtle" onClick={() => moreError ? void loadMore(true) : refresh()} disabled={loading || moreLoading}>重试<RefreshCw size={14} /></button></div>}{hasMore && page !== 'discover' && <div className={`load-more ${moreLoading ? 'loading' : ''}`} ref={loadMoreSentinel} data-auto-load="true" aria-live="polite">{moreLoading ? <span role="status"><LoaderCircle className="spin" size={17} />正在加载更多…</span> : <span>{moreError ? '加载失败，可点击上方重试' : '继续下滑加载更多'}</span>}</div>}
    </>}
  </div>;
}
