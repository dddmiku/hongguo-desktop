/**
 * 红果桌面作品季数展示。参考片单标签、全部季概览与播放器当前季标题。
 * 先显示已知季数 → 共用可见性观察器补齐缺项 → 同步详情和播放器返回的结果。
 * 传入 Series；passive 用于已有完整概览请求的入口。依赖 React 和可选的桌面季数桥。
 */
import { useCallback, useEffect, useRef, useSyncExternalStore } from 'react';
import type { Series } from '../../shared/contracts';
import { compactSeasonText, currentSeasonNumber, displaySeasonInfo, genreTags, summarySeasons, validSeriesId, visibleSeasonInfo } from '../season-info';
import { seasonStore } from '../season-store';

const watchers = new WeakMap<Element, (visible: boolean) => void>();
let observer: IntersectionObserver | undefined;
function inViewport(target: Element) {
  const rect = target.getBoundingClientRect();
  return (rect.width > 0 || rect.height > 0)
    && rect.bottom >= -60 && rect.top <= (window.innerHeight || 900) + 60
    && rect.right >= -60 && rect.left <= (window.innerWidth || 1440) + 60;
}
function observe(target: Element, id: string) {
  if (typeof IntersectionObserver === 'undefined') return seasonStore.enter(id);
  observer ??= new IntersectionObserver(entries => {
    for (const entry of entries) watchers.get(entry.target)?.(entry.isIntersecting || inViewport(entry.target));
  }, { rootMargin: '60px 0px' });
  let release: (() => void) | undefined;
  const update = (visible: boolean) => {
    if (visible) release ??= seasonStore.enter(id);
    else { release?.(); release = undefined; }
  };
  watchers.set(target, update);
  observer.observe(target);
  if (inViewport(target)) update(true);
  return () => { observer?.unobserve(target); watchers.delete(target); release?.(); };
}

export function SeasonCount({ series, passive = false, compact = false }: { series: Series; passive?: boolean; compact?: boolean }) {
  const id = series.id, listed = summarySeasons(series);
  const subscribe = useCallback((notify: () => void) => seasonStore.subscribe(id, notify), [id]);
  const cached = useSyncExternalStore(subscribe, () => seasonStore.get(id), () => undefined);
  const info = visibleSeasonInfo(displaySeasonInfo(listed, cached));
  const text = compact ? compactSeasonText(info) : (info?.text || '');
  const node = useRef<HTMLSpanElement>(null);
  // Explicit upstream labels can still count an upcoming season, so they also
  // enter the shared store and get replaced by the playable-season overview.
  const lookup = !passive && validSeriesId(id) && typeof window !== 'undefined' && !!window.hongguo?.seasonSummaries;
  useEffect(() => {
    if (lookup && node.current) return observe(node.current, id);
  }, [lookup, id]);
  if (!text && !lookup) return null;
  const tip = info && text && text !== info.text ? info.text : undefined;
  return <span ref={node} className={text ? 'season-count' : 'season-probe'} title={tip} aria-hidden={!text || undefined}>{text}</span>;
}

/** Player title badge: show the season being watched, never the family total. */
export function CurrentSeason({ series, className = '' }: { series: Series; className?: string }) {
  const season = currentSeasonNumber(series);
  return <span className={`season-count current-season${className ? ` ${className}` : ''}`} aria-label={`当前第 ${season} 季`}>第{season}季</span>;
}

/** Genre stays left-aligned while the compact season chip sits flush right. */
export function SeriesMeta({ series, fallback = '红果短剧' }: { series: Series; fallback?: string }) {
  const tags = genreTags(series).slice(0, 2).join(' · ') || series.actors?.slice(0, 2).join(' · ') || fallback;
  return <p className="series-meta"><span className="series-genre" title={tags}>{tags}</span><SeasonCount series={series} compact/></p>;
}

