import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { Series, WatchBadge } from '../../shared/contracts';
import { CardBadges, watchedSeasonText, watchProgressText, watchStateText } from './WatchBadges';

const series: Series = { id: '12345678', title: '测试剧', cover: '', intro: '', totalEpisodes: 159, tags: [], actors: [] };

describe('观看徽标', () => {
  it('已看完只保留看到第几季与集数进度，不显示当前季标签', () => {
    const badge: WatchBadge = { watched: true, episode: 159, totalEpisodes: 159, finished: true, season: 8, watchedSeason: 8, multiSeason: true };
    const html = renderToStaticMarkup(createElement(CardBadges, { series, badge }));
    expect(html).toContain('看到第8季');
    expect(html).not.toContain('card-season-badge');
    expect(html).not.toContain('>第8季<');
    expect(html).not.toContain('看过');
    expect(html).toContain('已看完');
    expect(html).toContain('第159集/共159集');
    expect(html).toContain('card-watch-bar');
    expect(watchedSeasonText(series, badge)).toBe('看到第8季');
    expect(watchStateText(series, badge)).toBe('已看完');
    expect(watchProgressText(series, badge)).toBe('第159集/共159集');
  });

  it('看到一半只保留看到第几季与右下角集数进度，不显示当前季标签和看到第几集状态块', () => {
    const badge: WatchBadge = { watched: true, episode: 12, totalEpisodes: 70, finished: false, season: 2, watchedSeason: 2, multiSeason: true };
    const html = renderToStaticMarkup(createElement(CardBadges, { series, badge }));
    expect(html).toContain('看到第2季');
    expect(html).not.toContain('card-season-badge');
    expect(html).not.toContain('>第2季<');
    expect(html).toContain('第12集/共70集');
    expect(html).not.toContain('看到第12集');
    expect(html).not.toContain('card-watch-state');
    expect(html).not.toContain('已看完');
  });

  it('未看过当前季时只显示同系列看到第几季，不显示当前季标签和观看进度', () => {
    const badge: WatchBadge = { watched: false, episode: 0, totalEpisodes: 70, finished: false, season: 3, watchedSeason: 1, multiSeason: true };
    const html = renderToStaticMarkup(createElement(CardBadges, { series, badge }));
    expect(html).toContain('看到第1季');
    expect(html).not.toContain('>第3季<');
    expect(html).not.toContain('card-season-badge');
    expect(html).not.toContain('已看完');
    expect(html).not.toContain('card-watch-footer');
  });

  it('未看过的多季作品不显示任何季数标签', () => {
    const badge: WatchBadge = { watched: false, episode: 0, totalEpisodes: 70, finished: false, season: 5, watchedSeason: 0, multiSeason: true };
    expect(renderToStaticMarkup(createElement(CardBadges, { series, badge }))).toBe('');
  });

  it('单季作品不显示看到第几季', () => {
    const badge: WatchBadge = { watched: true, episode: 12, totalEpisodes: 70, finished: false, season: 1, watchedSeason: 1, multiSeason: false };
    const html = renderToStaticMarkup(createElement(CardBadges, { series, badge }));
    expect(html).not.toContain('看到第1季');
    expect(html).not.toContain('card-season-badge');
    expect(html).toContain('第12集/共70集');
  });

  it('没有徽标时不渲染任何内容', () => {
    expect(renderToStaticMarkup(createElement(CardBadges, { series }))).toBe('');
  });
});
