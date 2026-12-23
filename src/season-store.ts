/**
 * 红果桌面季数共享：参考 /catalog/series/:id/seasons 和季数摘要 IPC。
 * 可见项合并为每批最多 20 个 ID；仅明确多季但缺数量的项目在停留后串行查概览。
 * 详情、播放和列表复用同一份按作品 ID 限时保存的结果，换账号时丢弃旧请求。
 * 输入 NativeBridge，依赖浏览器定时器；不保存播放进度、原始响应或搜索记录。
 */
import type { NativeBridge, SeasonOverview } from '../shared/contracts';
import { listedSeasons, overviewSeasons, validSeriesId, type SeasonInfo } from './season-info';

type Bridge = Pick<NativeBridge, 'seasonSummaries' | 'request'>;
type Entry = { info?: SeasonInfo; expires: number; version: number };
const LIMIT = 20, CAPACITY = 512;

export async function requestSeasonOverview(bridge: Pick<NativeBridge, 'request'>, seriesId: string, refresh = false) {
  const result = await bridge.request<SeasonOverview>('/catalog/series/' + seriesId + '/seasons' + (refresh ? '?refresh=true' : ''), { timeout: 90000 });
  if (!result || result.seriesId !== seriesId || !Array.isArray(result.seasons)) throw new Error('季信息与当前剧集不一致，请重试');
  return result;
}

export class SeasonStore {
  private cache = new Map<string, Entry>();
  private listeners = new Map<string, Set<() => void>>();
  private visible = new Map<string, number>();
  private batch = new Set<string>();
  private multi = new Set<string>();
  private reads = new Map<string, Promise<SeasonOverview>>();
  private batchTimer?: ReturnType<typeof setTimeout>;
  private multiTimer?: ReturnType<typeof setTimeout>;
  private batching = false;
  private resolving = false;
  private generation = 0;
  private sequence = 0;

  constructor(private bridge: () => Bridge) {}

  subscribe(id: string, notify: () => void) {
    const listeners = this.listeners.get(id) ?? new Set();
    listeners.add(notify); this.listeners.set(id, listeners);
    return () => { listeners.delete(notify); if (!listeners.size) this.listeners.delete(id); };
  }

  get(id: string) { return this.cache.get(id)?.info; }

  private put(id: string, info: SeasonInfo | undefined, version: number, ttl: number) {
    if ((this.cache.get(id)?.version ?? 0) > version) return;
    this.batch.delete(id); this.multi.delete(id);
    this.cache.delete(id);
    this.cache.set(id, { info, version, expires: Date.now() + ttl });
    if (this.cache.size > CAPACITY) this.cache.delete(this.cache.keys().next().value!);
    this.listeners.get(id)?.forEach(notify => notify());
  }

  enter(id: string) {
    if (!validSeriesId(id) || !this.bridge()?.seasonSummaries) return () => {};
    this.visible.set(id, (this.visible.get(id) || 0) + 1);
    if ((this.cache.get(id)?.expires ?? 0) <= Date.now() && !this.reads.has(id)) {
      this.batch.add(id); this.scheduleBatch();
    }
    return () => {
      const left = (this.visible.get(id) || 1) - 1;
      if (left) this.visible.set(id, left);
      else { this.visible.delete(id); this.batch.delete(id); this.multi.delete(id); }
    };
  }

  private scheduleBatch() {
    if (this.batchTimer || this.batching || !this.batch.size) return;
    this.batchTimer = setTimeout(() => { this.batchTimer = undefined; void this.flush(); }, 100);
  }

  private async flush() {
    const ids = [...this.batch].slice(0, LIMIT);
    if (!ids.length) return;
    const epoch = this.generation, version = ++this.sequence;
    ids.forEach(id => this.batch.delete(id)); this.batching = true;
    try {
      const result = await this.bridge().seasonSummaries!(ids);
      if (epoch !== this.generation) return;
      for (const id of ids) {
        if (this.reads.has(id) || (this.cache.get(id)?.version ?? 0) > version) continue;
        const hint = result?.[id], info = listedSeasons(hint);
        if (info) this.put(id, info, version, 600000);
        else if (hint?.multiSeason === true) {
          if (this.visible.has(id)) this.multi.add(id);
        } else if (!this.get(id)) this.put(id, undefined, version, 60000);
      }
      this.scheduleOverview();
    } catch { /* Missing optional metadata must never block the catalog. */ }
    finally {
      if (epoch === this.generation) { this.batching = false; this.scheduleBatch(); }
    }
  }

  private scheduleOverview() {
    if (this.multiTimer || this.resolving || !this.multi.size) return;
    this.multiTimer = setTimeout(async () => {
      this.multiTimer = undefined;
      const id = this.multi.values().next().value;
      if (!id) return;
      this.multi.delete(id);
      this.resolving = true;
      const epoch = this.generation;
      try { await this.overview(id); }
      catch { /* The user-initiated overview can retry independently. */ }
      finally {
        if (epoch === this.generation) { this.resolving = false; this.scheduleOverview(); }
      }
    }, 1300);
  }

  overview(id: string, refresh = false) {
    this.batch.delete(id); this.multi.delete(id);
    const pending = this.reads.get(id);
    if (pending && !refresh) return pending;
    const epoch = this.generation, version = ++this.sequence;
    const read = requestSeasonOverview(this.bridge(), id, refresh).then(result => {
      if (epoch !== this.generation || this.reads.get(id) !== read) return result;
      const info = overviewSeasons(result);
      if (info) {
        const ttl = info.kind === 'total' && info.count > 1 ? 600000 : 120000;
        this.put(id, info, version, ttl);
        if (result.source === 'official') for (const row of result.seasons) {
          if (row.series.id !== id) this.put(row.series.id, info, version, ttl);
        }
      } else if (result.status === 'ambiguous' || !this.get(id)) this.put(id, undefined, version, 120000);
      return result;
    }).finally(() => { if (this.reads.get(id) === read) this.reads.delete(id); });
    this.reads.set(id, read);
    return read;
  }

  clear() {
    this.generation++;
    clearTimeout(this.multiTimer); clearTimeout(this.batchTimer);
    this.multiTimer = this.batchTimer = undefined;
    this.batching = this.resolving = false;
    this.cache.clear(); this.reads.clear(); this.multi.clear(); this.batch.clear();
    this.listeners.forEach(rows => rows.forEach(notify => notify()));
    this.visible.forEach((_, id) => this.batch.add(id)); this.scheduleBatch();
  }
}

export const seasonStore = new SeasonStore(() => window.hongguo);
