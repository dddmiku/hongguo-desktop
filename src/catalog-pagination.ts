export interface MergePage<T> { items:T[]; hasMore:boolean; cursor:string; }
/** First occurrence wins, including on first pages and restored older prefixes. */
export function uniqueCatalogItems<T extends { id: string }>(...pages: (readonly T[])[]): T[] {
  const seen = new Set<string>();
  const items: T[] = [];
  for (const page of pages) {
    for (const item of page) {
      if (!item?.id || seen.has(item.id)) continue;
      seen.add(item.id);
      items.push(item);
    }
  }
  return items;
}
/** Merge a resumed page with the prefix already on screen, preferring the reload's fresh cursor. */
export function mergeContinuation<T extends {id:string}>(prefix:T[], page:MergePage<T>):MergePage<T> {
  return { items: uniqueCatalogItems(prefix, page.items), hasMore: !!page.hasMore, cursor: page.cursor || '' };
}
/** Cached prefixes resume only when the server confirmed the cursor is durable. */
export function resumableCursor(cached:boolean|undefined, cursor:string|undefined, resumable=false) {
  return cached && !resumable ? '' : cursor || '';
}
// ipcRenderer.invoke only transports Error.message, so the provider's exact,
// fixed continuation-expired texts distinguish this recoverable case.
const EXPIRED_TEXTS = ['搜索结果已更新，请刷新后继续', '榜单已更新，请刷新后继续', '片单已更新，请刷新后继续浏览'];
export function isExpiredCursor(error:unknown) {
  const value = error as {code?:unknown; message?:unknown} | null;
  if (!value) return false;
  if (value.code === 'CURSOR_EXPIRED') return true;
  const text = String(value.message || '');
  return text.includes('CURSOR_EXPIRED') || EXPIRED_TEXTS.some(label => text.includes(label));
}
