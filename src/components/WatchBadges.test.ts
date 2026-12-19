import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { Series, WatchBadge } from '../../shared/contracts';
import { CardBadges, seasonBadgeText, watchedSeasonsText, watchProgressText, watchStateText } from './WatchBadges';

const series: Series = { id: '12345678', title: '测试剧', cover: '', intro: '', totalEpisodes: 159, tags: [], actors: [] };

describe('观看徽标', () => {
  it('已看完显示季数、看过季数与集数进度', () => {
    const badge: WatchBadge = { watched: true, episode: 159, totalEpisodes: 159, finished: true, season: 8, watchedSeasons: 4 };
    const html = renderToStaticMarkup(createElement(CardBadges, { series, badge }));
    expect(html).toContain('第8季');
    expect(html).toContain('看过4季');
    expect(html).toContain('已看完');
    expect(html).toContain('第159集/共159集');
    expect(html).toContain('card-watch-bar');
    expect(seasonBadgeText(series, badge)).toBe('第8季');
    expect(watchedSeasonsText(series, badge)).toBe('看过4季');
    expect(watchStateText(series, badge)).toBe('已看完');
    expect(watchProgressText(series, badge)).toBe('第159集/共159集');
  });

  it('看到一半显示当前集与进度，不显示已看完', () => {
    const badge: WatchBadge = { watched: true, episode: 12, totalEpisodes: 70, finished: false, season: 2, watchedSeasons: 1 };
    const html = renderToStaticMarkup(createElement(CardBadges, { series, badge }));
    expect(html).toContain('第2季');
    expect(html).not.toContain('看过1季');
    expect(html).toContain('看到第12集');
    expect(html).toContain('第12集/共70集');
    expect(html).not.toContain('已看完');
  });

  it('未看过的卡片不显示观看进度，但同系列看过两季以上仍显示季数', () => {
    const badge: WatchBadge = { watched: false, episode: 0, totalEpisodes: 70, finished: false, season: 3, watchedSeasons: 4 };
    const html = renderToStaticMarkup(createElement(CardBadges, { series, badge }));
    expect(html).toContain('第3季');
    expect(html).toContain('看过4季');
    expect(html).not.toContain('已看完');
    expect(html).not.toContain('card-watch-footer');
  });

  it('没有徽标时不渲染任何内容', () => {
    expect(renderToStaticMarkup(createElement(CardBadges, { series }))).toBe('');
  });
});
