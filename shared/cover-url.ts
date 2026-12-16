/** Route the image CDN's covers through the desktop converter and its disk cache. */
export const COVER_PROTOCOL = 'hongguo-cover';
const IMAGE_HOST_SUFFIXES = ['.fqnovelpic.com', '.byteimg.com'];
const MAX_COVER_URL = 4096;
const COVER_PATH = /\.(?:heic|heif|image|jpe?g|png|webp)$/i;

export function isCoverUrl(value: string): boolean {
  if (typeof value !== 'string' || value.length > MAX_COVER_URL) return false;
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password
        || (url.port && url.port !== '443') || url.hash) return false;
    const host = url.hostname.toLowerCase();
    if (host.endsWith('.')) return false;
    if (!IMAGE_HOST_SUFFIXES.some(suffix => host.endsWith(suffix) && host.length > suffix.length)) return false;
    return COVER_PATH.test(url.pathname);
  } catch {
    return false;
  }
}

export function isHeicCoverUrl(value: string): boolean {
  if (!isCoverUrl(value)) return false;
  return /\.(?:heic|heif)$/i.test(new URL(value).pathname);
}

export function imageSource(cover: string): string {
  if (!isCoverUrl(cover)) return cover;
  return `${COVER_PROTOCOL}://image?url=${encodeURIComponent(cover)}`;
}

export function decodeCoverProxyUrl(value: string): string | null {
  try {
    const url = new URL(value);
    if (url.protocol !== `${COVER_PROTOCOL}:` || url.hostname !== 'image'
        || (url.port && url.port !== '') || !['', '/'].includes(url.pathname) || url.hash) return null;
    const keys = [...url.searchParams.keys()];
    const source = url.searchParams.get('url');
    if (keys.length !== 1 || keys[0] !== 'url' || !source || !isCoverUrl(source)) return null;
    return source;
  } catch {
    return null;
  }
}
