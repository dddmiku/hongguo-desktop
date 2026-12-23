/**
 * 红果桌面剧集详情元数据与统计组件单元测试。
 * 参考 src/detail-metadata.ts、src/components/DetailMetadata.tsx 与 src/season-info.ts（1.5.40）。
 * 流程：
 * 1) 校验评分/热度等数值格式化与统计渲染 → 2) 校验列表与详情合并回填（含季数保留）→
 * 3) 校验 DetailMetadata 标签列表过滤剧集进度伪标签与季数文案。
 * 参数与依赖：依赖 Vitest、react-dom/server、DetailMetadata 与 mergeSeriesDetail，无外部网络依赖。
 */
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { Series } from '../../shared/contracts';
import { compactCount, mergeSeriesDetail, metricValue, scoreValue } from '../detail-metadata';
import DetailMetadata from './DetailMetadata';

const base: Series = {
  id: '12345678', title: '测试剧集', cover: '', intro: '简介', totalEpisodes: 112,
  tags: ['青春', '校园生活', '奇幻脑洞'], actors: ['方洛', '楚涵雅'],
  score: '8.6', scoreCount: 937, recommendText: '993万推荐', heatText: '4398万热度', likeText: '387.2万点赞',
  favoriteText: '61.3万收藏', hotScore: 43980000, followCount: 613000, diggCount: 3872000, commentCount: 698,
  status: '完结', premiere: '2026-11-20', copyright: '点燃剧场',
  cast: [{ name: '方洛', role: '主演', kind: '主演', avatar: 'https://example.com/fang.jpg' }, { name: '楚涵雅', role: '配角', kind: '配角' }],
};

describe('详情统计数据', () => {
  it('展示真实评分、热度、收藏、标签、演员和评论数，不伪造缺失字段', () => {
    const html = renderToStaticMarkup(createElement(DetailMetadata, { series: base, episodeCount: 112 }));
    expect(html).toContain('8.6分');
    expect(html).toContain('937人评分');
    expect(html).toContain('4398万');
    expect(html).toContain('61.3万');
    expect(html).toContain('387.2万');
    expect(html).toContain('全 112 集');
    expect(html).toContain('青春');
    expect(html).toContain('方洛');
    expect(html).toContain('点燃剧场');
    expect(html).toContain('剧评');
    expect(html).toContain('698');
    expect(html).not.toContain('data:image');
    const bare = renderToStaticMarkup(createElement(DetailMetadata, { series: { id: '12345678', title: '空数据', cover: '', intro: '', totalEpisodes: 0, tags: [], actors: [] } }));
    expect(bare).toBe('');
  });
  it('数值格式化避免无意义小数并规范化上游带后缀文案', () => {
    expect(compactCount(937)).toBe('937');
    expect(compactCount('937')).toBe('937');
    expect(compactCount(true)).toBe('');
    expect(compactCount({})).toBe('');
    expect(compactCount([937])).toBe('');
    expect(compactCount(43980000)).toBe('4398万');
    expect(compactCount(123456789)).toBe('1.2亿');
    expect(metricValue('4535万热度', 1)).toBe('4535万');
    expect(metricValue('红果热度值4398万', 1)).toBe('4398万');
    expect(metricValue('', 613000)).toBe('61.3万');
    expect(scoreValue('评分8.6')).toBe('8.6分');
    expect(scoreValue('')).toBe('');
  });
  it('详情响应缺少榜单字段时保留同一作品的列表元数据，详情字段保持优先', () => {
    const fetched = { ...base, id: '12345678', title: '详情标题', score: '9.0', heatText: undefined, cast: undefined };
    const merged = mergeSeriesDetail(base, { series: fetched, episodes: [] });
    expect(merged.series.title).toBe('详情标题');
    expect(merged.series.score).toBe('9.0');
    expect(merged.series.heatText).toBe('4398万热度');
    expect(merged.series.cast).toEqual(base.cast);
    expect(mergeSeriesDetail(base, { series: { ...base, id: '87654321', title: '另一部' }, episodes: [] }).series.id).toBe('87654321');
  });
  it('详情里为 0 的统计视为缺失并回填列表真实值，异常类型不会打断渲染', () => {
    const fetched = { ...base, scoreCount: 0, followCount: 0, commentCount: 0, totalEpisodes: 0 };
    const merged = mergeSeriesDetail(base, { series: fetched, episodes: [] }).series;
    expect(merged.scoreCount).toBe(937);
    expect(merged.followCount).toBe(613000);
    expect(merged.commentCount).toBe(698);
    expect(merged.totalEpisodes).toBe(112);
    expect(mergeSeriesDetail(base, { series: { ...fetched, title: '' }, episodes: [] }).series.title).toBe('测试剧集');
    expect(mergeSeriesDetail(base, { series: { ...fetched, title: '未命名短剧' }, episodes: [] }).series.title).toBe('测试剧集');
    const dirty = {
      ...base,
      score: 8.6 as unknown as string,
      heatText: { text: '伪造' } as unknown as string,
      producer: ['异常'] as unknown as string,
      tags: ['青春', 42 as unknown as string, ''],
      cast: [null as unknown as { name: string }, { name: 42 as unknown as string, role: '不应显示' },
        { name: '方洛', kind: {} as unknown as string, role: 7 as unknown as string, avatar: ['x'] as unknown as string }],
    };
    const html = renderToStaticMarkup(createElement(DetailMetadata, { series: dirty }));
    expect(html).toContain('青春');
    expect(html).toContain('方洛');
    expect(html).not.toContain('[object Object]');
    expect(html).not.toContain('不应显示');
  });
  it('过滤剧集进度伪标签，并把公开头像地址升级到安全协议', () => {
    const html = renderToStaticMarkup(createElement(DetailMetadata, { series: {
      ...base, tags: ['全112集', '红果热度值4398万', '青春'],
      cast: [{ name: '方洛', kind: '主演', avatar: 'http://example.com/fang.jpg' }], producer: '点燃剧场',
    }, episodeCount: 112 }));
    expect(html).not.toContain('全112集');
    expect(html).not.toContain('红果热度值4398万');
    expect(html).toContain('青春');
    expect(html).toContain('src="https://example.com/fang.jpg"');
    expect(html.indexOf('主演')).toBeLessThan(html.indexOf('出品方'));
  });

  it('合并详情时保留列表季数信息，详情自身带有季数时以详情为准', () => {
    const listedWithCount: Series = { ...base, seasonCount: 3, tags: ['共3季', '青春'] };
    const fetchedWithoutSeason: Series = { ...base, tags: ['校园生活', '反转'] };
    const mergedCount = mergeSeriesDetail(listedWithCount, { series: fetchedWithoutSeason, episodes: [] }).series;
    expect(mergedCount.seasonCount).toBe(3);
    expect(mergedCount.seasonLabel).toBeUndefined();

    const listedWithTagSeason: Series = { ...base, tags: ['更新至第4季', '青春'] };
    const mergedLabel = mergeSeriesDetail(listedWithTagSeason, { series: fetchedWithoutSeason, episodes: [] }).series;
    expect(mergedLabel.seasonLabel).toBe('更新至第4季');
    expect(mergedLabel.seasonCount).toBeUndefined();

    const fetchedAuthoritative: Series = { ...base, seasonCount: 5, tags: ['校园生活'] };
    const mergedOverride = mergeSeriesDetail(
      { ...base, seasonLabel: '更新至第4季' },
      { series: fetchedAuthoritative, episodes: [] },
    ).series;
    expect(mergedOverride.seasonCount).toBe(5);
    expect(mergedOverride.seasonLabel).toBeUndefined();
  });

  it('详情标签区过滤季数文案但保留普通题材和含年份标签', () => {
    const html = renderToStaticMarkup(createElement(DetailMetadata, {
      series: {
        ...base,
        seasonCount: 3,
        tags: ['共3季', '更新至第3季', '第2季上新', '第2季', '青春', '回到1998'],
      },
      episodeCount: 112,
    }));
    expect(html).toContain('青春');
    expect(html).toContain('回到1998');
    expect(html).not.toContain('共3季');
    expect(html).not.toContain('更新至第3季');
    expect(html).not.toContain('第2季上新');
    expect(html).not.toContain('第2季');
  });
});
