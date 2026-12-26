/**
 * 剧集详情合并与统计展示。参考 现有首屏详情和补充数据合同。
 * 合并同作品列表与详情 → 当分类替换旧榜单标签时保留显式季数 → 格式化统计。
 * 输入公开 Series，依赖 season-info。
 */
import { listedSeasons } from './season-info';
import type { Series, SeriesDetail } from '../shared/contracts';

const fallbackFields = [
  'score', 'scoreCount', 'recommendText', 'heatText', 'likeText', 'favoriteText', 'expectText', 'reserveText',
  'playCount', 'followCount', 'diggCount', 'hotScore', 'commentCount',
  'copyright', 'producer', 'status', 'premiere', 'cast',
] as const;

const present = (value: unknown) => typeof value === 'number' ? Number.isFinite(value) && value > 0
  : Array.isArray(value) ? value.length > 0
  : typeof value === 'string' ? value.trim().length > 0 : value != null;

/** Detail responses are authoritative, while list metadata remains available for fields detail may omit. */
export function mergeDetailSeries(listed: Series, fetched: Series): Series {
  if (String(listed.id) !== String(fetched.id)) return fetched;
  const merged: Series = { ...listed, ...fetched };
  const season = listedSeasons(fetched) ?? listedSeasons(listed);
  const seasonIndex = [fetched.seasonIndex, listed.seasonIndex].find(value =>
    typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 999);
  if (season) {
    delete merged.seasonCount; delete merged.seasonLabel; delete merged.seasonIndex;
    if (season.kind === 'total') merged.seasonCount = season.count;
    else merged.seasonLabel = season.text;
  }
  if (seasonIndex) merged.seasonIndex = seasonIndex;
  if (!fetched.title || fetched.title === '未命名短剧') merged.title = listed.title;
  for (const key of fallbackFields) if (!present(fetched[key]) && present(listed[key])) (merged as unknown as Record<string, unknown>)[key] = listed[key];
  if (!fetched.tags?.length && listed.tags?.length) merged.tags = listed.tags;
  if (!fetched.actors?.length && listed.actors?.length) merged.actors = listed.actors;
  if (!fetched.intro && listed.intro) merged.intro = listed.intro;
  if (!fetched.cover && listed.cover) merged.cover = listed.cover;
  if (!(Number.isFinite(fetched.totalEpisodes) && fetched.totalEpisodes > 0)
    && Number.isFinite(listed.totalEpisodes) && listed.totalEpisodes > 0) merged.totalEpisodes = listed.totalEpisodes;
  return merged;
}

export function mergeSeriesDetail(listed: Series, detail: SeriesDetail): SeriesDetail {
  return { ...detail, series: mergeDetailSeries(listed, detail.series) };
}

/** Applies async public enrichment (score/counts/cast/producer) without dropping loaded fields. */
export function applyDetailEnrichment(current: Series, enrichment: Partial<Series>): Series {
  if (enrichment.id && String(enrichment.id) !== String(current.id)) return current;
  return mergeDetailSeries(current, { ...current, ...enrichment, id: current.id });
}

export function compactCount(value: unknown): string {
  const numeric = typeof value === 'number' ? value
    : typeof value === 'string' && value.trim() ? Number(value) : NaN;
  if (!Number.isFinite(numeric) || numeric <= 0) return '';
  if (numeric >= 100000000) return `${(numeric / 100000000).toFixed(1).replace(/\.0$/, '')}亿`;
  if (numeric >= 10000) return `${(numeric / 10000).toFixed(1).replace(/\.0$/, '')}万`;
  return String(Math.floor(numeric));
}

export function metricValue(text: string | undefined, count?: number): string {
  const clean = (text || '').trim().replace(/^(?:红果热度值|累计收藏量|累计收藏|评分)\s*/u, '').replace(/(?:次点赞|推荐|热度|点赞|收藏)$/u, '').trim();
  return clean || compactCount(count);
}

export function scoreValue(score: string | undefined): string {
  const clean = (score || '').trim().replace(/^评分\s*/u, '').replace(/分$/u, '');
  return clean ? `${clean}分` : '';
}
