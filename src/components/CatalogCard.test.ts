import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import type { Series } from '../../shared/contracts';
import { SeriesCard } from './Catalog';

const series: Series = {
  id: '12345678', title: '测试剧集', cover: '', intro: '', totalEpisodes: 112, tags: ['反转'], actors: ['李知白', '林清鸢'],
  recommendText: '993万推荐', heatText: '4373万热度', likeText: '387.2万点赞', favoriteText: '61.3万收藏',
  expectText: '1452万期待', reserveText: '454.2万人预约',
};
const render = (value: Series) => renderToStaticMarkup(createElement(SeriesCard, {
  series: value, index: 0, favorite: false, onOpen: vi.fn(), onFavorite: vi.fn(),
}));

describe('片单卡片数据', () => {
  it('展示上游真实推荐、热度、点赞和收藏数据', () => {
    const html = render(series);
    expect(html).toContain('aria-label="作品数据"');
    expect(html).toContain('993万推荐');
    expect(html).toContain('4373万热度');
    expect(html).toContain('387.2万点赞');
    expect(html).toContain('61.3万收藏');
    expect(html).toContain('1452万期待');
    expect(html).toContain('454.2万人预约');
    expect(html).toContain('series-stat expect');
    expect(html).toContain('series-stat reserve');
    expect(html).toContain('01');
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
});
