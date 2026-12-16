import { describe, expect, it } from 'vitest';
import { COVER_PROTOCOL, decodeCoverProxyUrl, imageSource, isCoverUrl, isHeicCoverUrl } from './cover-url';

const heic = 'https://p3-reading-sign.fqnovelpic.com/asset~tplv-template:400:0.heic?x-expires=1&x-signature=a%2Bb';

describe('HEIC cover source mapping', () => {
  it('routes supported HEIC URL with its signature intact and round-trips it', () => {
    expect(isHeicCoverUrl(heic)).toBe(true);
    const mapped = imageSource(heic);
    expect(mapped.startsWith(`${COVER_PROTOCOL}://image?url=`)).toBe(true);
    expect(decodeCoverProxyUrl(mapped)).toBe(heic);
  });

  it.each([
    'https://p9-reading-sign.fqnovelpic.com/a.HEIF?x=1',
  ])('accepts the allowlisted HTTPS image host %s', value => {
    expect(isHeicCoverUrl(value)).toBe(true);
  });

  it.each([
    '',
    'https://example.com/a.heic',
    'https://fqnovelpic.com.evil.example/a.heic',
    'https://evilfqnovelpic.com/a.heic',
    'https://fqnovelpic.com/a.heic',
    'http://p3-reading-sign.fqnovelpic.com/a.heic',
    ['https://', 'user', ':', 'fixture', '@p3-reading-sign.fqnovelpic.com/a.heic'].join(''),
    'https://p3-reading-sign.fqnovelpic.com:8443/a.heic',
    'https://p3-reading-sign.fqnovelpic.com/a.heic#fragment',
    'https://p3-reading-sign.fqnovelpic.com/a.svg',
    'https://p3-reading-sign.fqnovelpic.com/a.gif',
    'https://p3-reading-sign.fqnovelpic.com/a.heic?' + 'x'.repeat(4096),
  ])('leaves invalid or non-HEIC input untouched: %s', value => {
    expect(isHeicCoverUrl(value)).toBe(false);
    expect(isCoverUrl(value)).toBe(false);
    expect(imageSource(value)).toBe(value);
  });

  it.each([
    'https://p3-reading-sign.fqnovelpic.com/a.image?x=1',
    'https://p3-reading-sign.fqnovelpic.com/a.jpg?x=1',
    'https://p3-reading-sign.fqnovelpic.com/a.webp?x=1',
    'https://p6-novel.byteimg.com/novel-pic/a~tplv-shrink:640:0.image?x=1',
  ])('routes allowlisted non-HEIC covers through the local disk cache: %s', value => {
    expect(isCoverUrl(value)).toBe(true);
    expect(isHeicCoverUrl(value)).toBe(false);
    expect(imageSource(value)).toBe(`${COVER_PROTOCOL}://image?url=${encodeURIComponent(value)}`);
  });

  it('leaves foreign, local and empty sources unchanged', () => {
    for (const value of ['https://example.com/a.image?x=1', '', 'data:image/png;base64,AA==']) {
      expect(imageSource(value)).toBe(value);
    }
  });

  it.each([
    `${COVER_PROTOCOL}://image?url=`,
    `${COVER_PROTOCOL}://image?url=https%3A%2F%2Fexample.com%2Fa.heic`,
    `${COVER_PROTOCOL}://image?url=${encodeURIComponent(heic)}&extra=1`,
    `${COVER_PROTOCOL}://other?url=${encodeURIComponent(heic)}`,
    `${COVER_PROTOCOL}://image/source?url=${encodeURIComponent(heic)}`,
    `${COVER_PROTOCOL}://image?url=${encodeURIComponent(heic)}#x`,
    'https://p3-reading-sign.fqnovelpic.com/a.heic',
  ])('rejects malformed or foreign protocol requests: %s', value => {
    expect(decodeCoverProxyUrl(value)).toBeNull();
  });
});
