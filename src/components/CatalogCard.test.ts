/**
 * 红果桌面片单卡片展示单元测试。
 * 参考 src/components/Catalog.tsx、src/components/SeasonCount.tsx 与 src/components/WatchBadges.tsx（1.5.40）。
 * 流程：
 * 1) 渲染 SeriesCard 静态 HTML → 2) 校验真实榜单统计字段及缺省/脏数据过滤 →
 * 3) 校验 .season-count / SeriesMeta 与右上角「看到第 N 季」并存且题材区不重复展示季数标签。
 * 参数与依赖：依赖 Vitest、react-dom/server 与 SeriesCard，无浏览器 DOM 或网络依赖。
 */
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { Series, WatchBadge } from '../../shared/contracts';
import { SeriesCard } from './Catalog';
import { CurrentSeason } from './SeasonCount';

const series: Series = {
  id: '12345678', title: '测试剧集', cover: '', intro: '', totalEpisodes: 112, tags: ['反转'], actors: ['李知白', '林清鸢'],
  recommendText: '993万推荐', heatText: '4373万热度', likeText: '387.2万点赞', favoriteText: '61.3万收藏',
  expectText: '1452万期待', reserveText: '454.2万人预约',
};
const render = (value: Series, badge?: WatchBadge) => renderToStaticMarkup(createElement(SeriesCard, {
  series: value, index: 0, favorite: false, onOpen: vi.fn(), onFavorite: vi.fn(), badge,
}));

describe('片单卡片数据', () => {
  it('展示上游真实推荐、热度、点赞和收藏数据', () => {
    const html = render(series);
    expect(html).toContain('aria-label="作品数据"');
    expect(html).toContain('993万推荐');
    expect(html).toContain('4373万');
    expect(html).toContain('4373万热度');
    expect(html).toContain('387.2万点赞');
    expect(html).toContain('61.3万收藏');
    expect(html).toContain('1452万期待');
    expect(html).toContain('454.2万人预约');
    expect(html).toContain('series-stat recommend primary');
    expect(html).toContain('series-stat heat secondary');
    expect(html).not.toContain('series-stat expect');
    expect(html).toContain('01');
    const reserveOnly = render({
      ...series, recommendText: '', heatText: '', likeText: '', favoriteText: '',
    });
    expect(reserveOnly).toContain('series-stat expect primary');
    expect(reserveOnly).toContain('1452万期待');
    expect(reserveOnly).toContain('series-stat reserve secondary');
    expect(reserveOnly).toContain('454.2万');
  });
  it('字段缺失时不渲染统计占位或伪造数据', () => {
    const { recommendText, heatText, likeText, favoriteText, expectText, reserveText, ...plain } = series;
    const html = render(plain);
    expect(html).not.toContain('aria-label="作品数据"');
    expect(html).not.toContain('推荐');
    expect(html).not.toContain('热度');
    expect(html).not.toContain('期待');
    expect(html).not.toContain('预约');
  });
  it('空白或异常类型的统计字段会被忽略，真实文案裁掉首尾空白', () => {
    const dirty = {
      ...series,
      recommendText: '  ', heatText: 123 as unknown as string, likeText: {} as unknown as string,
      favoriteText: '  61.3万收藏  ',
    };
    const html = render(dirty);
    expect(html).toContain('61.3万收藏');
    expect(html).not.toContain('[object Object]');
    expect(html).not.toContain('series-stat recommend');
    expect(html).not.toContain('series-stat heat');
    expect(html).not.toContain('series-stat like');
    expect(html).not.toContain('推荐</span>');
    expect(html).not.toContain('热度</span>');
  });

  it('SeriesMeta 展示季数并过滤题材区中的季数标签，同时与右上角「看到第 N 季」并存', () => {
    const multiSeasonSeries: Series = {
      ...series,
      seasonCount: 3,
      tags: ['更新至第3季', '第2季', '第3季', '反转', '都市'],
    };
    const badge: WatchBadge = {
      watched: true, episode: 15, totalEpisodes: 112, finished: false,
      season: 2, watchedSeason: 2, multiSeason: true,
    };
    const html = render(multiSeasonSeries, badge);
    const metaHtml = html.match(/<p class="series-meta">.*?<\/p>/)?.[0] || '';
    expect(html).toContain('<span class="card-seasons-watched">看到第2季</span>');
    expect(metaHtml).toBe('<p class="series-meta"><span class="series-genre" title="反转 · 都市">反转 · 都市</span><span class="season-count">共3季</span></p>');
    expect(metaHtml).not.toContain('更新至第3季');
    expect(metaHtml).not.toContain('第2季');
    expect(html).not.toContain('第3季');
    expect(html.match(/共3季/g)).toHaveLength(1);
  });

  it('仅有旧版季数标签时由 SeasonCount 渲染且不与题材区重复', () => {
    const labeled: Series = {
      ...series,
      seasonLabel: '第4季上新',
      tags: ['第4季上新', '悬疑', '年代'],
    };
    const html = render(labeled);
    expect(html).toContain('<p class="series-meta"><span class="series-genre" title="悬疑 · 年代">悬疑 · 年代</span><span class="season-count" title="第4季上新">4季上新</span></p>');
    expect(html.match(/第4季上新/g)).toHaveLength(1);
  });

  it('播放器标题使用当前季徽标，不显示共几季', () => {
    const html = renderToStaticMarkup(createElement(CurrentSeason, { series: { ...series, seasonIndex: 2, seasonCount: 2 } }));
    expect(html).toContain('第2季');
    expect(html).toContain('当前第 2 季');
    expect(html).not.toContain('共2季');
  });
});
