/** Route only the image CDN's HEIC covers through the desktop converter. */
export const COVER_PROTOCOL = 'hongguo-cover';
const IMAGE_HOST_SUFFIX = '.fqnovelpic.com';
const MAX_COVER_URL = 4096;

export function isHeicCoverUrl(value: string): boolean {
  if (typeof value !== 'string' || value.length > MAX_COVER_URL) return false;
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password
        || (url.port && url.port !== '443') || url.hash) return false;
    const host = url.hostname.toLowerCase();
    if (!host.endsWith(IMAGE_HOST_SUFFIX)) return false;
    return /\.(?:heic|heif)$/i.test(url.pathname);
  } catch {
    return false;
  }
}

export function imageSource(cover: string): string {
  if (!isHeicCoverUrl(cover)) return cover;
  return `${COVER_PROTOCOL}://image?url=${encodeURIComponent(cover)}`;
}

export function decodeCoverProxyUrl(value: string): string | null {
  try {
    const url = new URL(value);
    if (url.protocol !== `${COVER_PROTOCOL}:` || url.hostname !== 'image'
        || (url.port && url.port !== '') || !['', '/'].includes(url.pathname) || url.hash) return null;
    const keys = [...url.searchParams.keys()];
    const source = url.searchParams.get('url');
    if (keys.length !== 1 || keys[0] !== 'url' || !source || !isHeicCoverUrl(source)) return null;
    return source;
  } catch {
    return null;
  }
}
