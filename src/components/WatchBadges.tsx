/**
 * 片单卡片观看徽标：第N季、看过N季、已看完/看到第N集、第N集/共M集。
 * 数据来自主进程 HistoryStore.watchBadges（按需查询当前可见卡片，最多 120 个）。
 */
import { useEffect, useState } from 'react';
import type { Series, WatchBadge, WatchBadgeQuery } from '../../shared/contracts';

export interface WatchDisplay {
  watched: boolean; episode: number; totalEpisodes: number;
  finished: boolean; season: number; watchedSeason: number; multiSeason: boolean;
}

export function watchDisplay(series: Series, badge?: WatchBadge): WatchDisplay | null {
  if (!badge) return null;
  return {
    watched: !!badge.watched,
    episode: badge.episode > 0 ? badge.episode : 0,
    totalEpisodes: badge.totalEpisodes > 0 ? badge.totalEpisodes : (series.totalEpisodes || 0),
    finished: !!badge.finished,
    season: badge.season > 1 ? badge.season : 0,
    watchedSeason: badge.watchedSeason > 0 ? badge.watchedSeason : 0,
    multiSeason: !!badge.multiSeason,
  };
}

export function watchStateText(series: Series, badge?: WatchBadge): string {
  const view = watchDisplay(series, badge);
  if (!view?.watched) return '';
  return view.finished ? '已看完' : `看到第${view.episode}集`;
}

export function watchProgressText(series: Series, badge?: WatchBadge): string {
  const view = watchDisplay(series, badge);
  if (!view?.watched || view.totalEpisodes <= 0) return '';
  return `第${view.episode}集/共${view.totalEpisodes}集`;
}

export function seasonBadgeText(series: Series, badge?: WatchBadge): string {
  const view = watchDisplay(series, badge);
  return view && view.season > 0 ? `第${view.season}季` : '';
}

export function watchedSeasonText(series: Series, badge?: WatchBadge): string {
  const view = watchDisplay(series, badge);
  return view && view.multiSeason && view.watchedSeason > 0 ? `看到第${view.watchedSeason}季` : '';
}

/** 放在海报按钮内部（需要父级 .series-poster-button 的 position:relative/overflow:hidden）。 */
export function CardBadges({ series, badge, hasRank = false }: { series: Series; badge?: WatchBadge; hasRank?: boolean }) {
  const view = watchDisplay(series, badge);
  if (!view) return null;
  const seasonText = view.season > 0 ? `第${view.season}季` : '';
  const watchedText = view.multiSeason && view.watchedSeason > 0 ? `看到第${view.watchedSeason}季` : '';
  const showTop = !!seasonText || !!watchedText;
  const percent = view.watched && view.totalEpisodes > 0
    ? Math.max(2, Math.min(100, Math.round(view.episode / view.totalEpisodes * 100))) : 0;
  const state = view.finished ? '已看完' : `看到第${view.episode}集`;
  const progress = view.totalEpisodes > 0 ? `第${view.episode}集/共${view.totalEpisodes}集` : '';
  return <>
    {showTop && <span className={`card-top-badges${hasRank ? ' has-rank' : ''}`}>
      {seasonText && <span className="card-season-badge">{seasonText}</span>}
      {watchedText && <span className="card-seasons-watched">{watchedText}</span>}
    </span>}
    {view.watched && (view.finished || progress) && <span className={`card-watch-footer${view.finished ? ' finished' : ' watching'}`} aria-label={view.finished ? `${state}${progress ? ` ${progress}` : ''}` : progress}>
      {view.finished && <span className="card-watch-state">{state}</span>}
      {progress && <span className="card-watch-progress">{progress}</span>}
    </span>}
    {percent > 0 && <span className="card-watch-bar" aria-hidden="true"><i style={{ width: `${percent}%` }} /></span>}
  </>;
}

/** 查询当前可见卡片的观看徽标；signal 变化（如进度保存、账号切换）时刷新。 */
export function useWatchBadges(items: Series[], signal = ''): Record<string, WatchBadge> {
  const [badges, setBadges] = useState<Record<string, WatchBadge>>({});
  const queries: WatchBadgeQuery[] = items.slice(0, 120).map(item => ({
    id: item.id, title: item.title, totalEpisodes: item.totalEpisodes > 0 ? item.totalEpisodes : 0,
  }));
  const key = queries.map(item => item.id).join(',');
  useEffect(() => {
    const load = window.hongguo?.historyBadges;
    if (!key || typeof load !== 'function') return;
    let cancelled = false;
    const timer = setTimeout(() => {
      void load(queries).then(result => {
        if (cancelled || !result || typeof result !== 'object') return;
        setBadges(previous => {
          const next = { ...previous };
          for (const id of key.split(',')) if (!(id in result)) delete next[id];
          return { ...next, ...result };
        });
      }).catch(() => {});
    }, 60);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [key, signal]);
  return badges;
}
