import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { Series } from '../../shared/contracts';
import { imageSource } from '../../shared/cover-url';
import PlaybackPlaceholder from './PlaybackPlaceholder';
import { Poster } from './ui';

const heic = 'https://p3-reading-sign.fqnovelpic.com/asset~tplv-template:400:0.heic?x-expires=1&x-signature=a%2Bb';
const series: Series = {
  id: '12345678',
  title: '封面回归样片',
  cover: heic,
  intro: '',
  totalEpisodes: 1,
  tags: [],
  actors: [],
};

describe('cover render paths', () => {
  it('maps HEIC poster covers through the desktop converter', () => {
    const html = renderToStaticMarkup(createElement(Poster, { cover: series.cover, title: series.title, priority: true }));
    expect(html).toContain(`src="${imageSource(series.cover)}"`);
    expect(html).toMatch(/fetchPriority="high"/i);
  });

  it('routes allowlisted non-HEIC covers through the cached converter and leaves foreign sources unchanged', () => {
    const jpeg = 'https://p3-reading-sign.fqnovelpic.com/asset~tplv-template:400:0.image?x=1';
    const html = renderToStaticMarkup(createElement(Poster, { cover: jpeg, title: series.title }));
    expect(html).toContain(`src="${imageSource(jpeg)}"`);
    expect(html).toContain('hongguo-cover://image?url=');
    const foreign = renderToStaticMarkup(createElement(Poster, { cover: 'https://example.com/a.jpg', title: series.title }));
    expect(foreign).toContain('src="https://example.com/a.jpg"');
  });

  it('maps the playback startup placeholder cover through the same converter', () => {
    const html = renderToStaticMarkup(createElement(PlaybackPlaceholder, { series }));
    expect(html).toContain('class="playback-placeholder"');
    expect(html).toContain(`src="${imageSource(heic)}"`);
  });
});
