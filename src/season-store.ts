/**
 * 红果桌面季数共享：参考 /catalog/series/:id/seasons 和季数摘要 IPC。
 * 可见项合并为每批最多 20 个 ID；任何来自上游的季数/上新/多季提示都可能把
 * 预约季算进去，因此在批查空闲后以受限并发补查轻量 summary，避免串行等待。
 * 详情、播放和列表复用同一份按作品 ID 限时保存的结果，换账号时丢弃旧请求。
 * 输入 NativeBridge，依赖浏览器定时器；不保存播放进度、原始响应或搜索记录。
 */
import type { NativeBridge, SeasonOverview } from '../shared/contracts';
import { displaySeasonInfo, listedSeasons, overviewSeasons, summarySeasons, validSeriesId, type SeasonInfo } from './season-info';

type Bridge = Pick<NativeBridge, 'seasonSummaries' | 'request'>;
type Entry = { info?: SeasonInfo; expires: number; version: number };
const LIMIT = 20, CAPACITY = 512, BATCH_CONCURRENCY = 2, OVERVIEW_CONCURRENCY = 4, OVERVIEW_DELAY = 300;

export async function requestSeasonOverview(bridge: Pick<NativeBridge, 'request'>, seriesId: string, refresh = false, summary = false) {
  const query = refresh ? '?refresh=true' : summary ? '?summary=true' : '';
  const result = await bridge.request<SeasonOverview>('/catalog/series/' + seriesId + '/seasons' + query, { timeout: 90000 });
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
  private summaryReads = new Map<string, Promise<SeasonOverview>>();
  private batchTimer?: ReturnType<typeof setTimeout>;
  private multiTimer?: ReturnType<typeof setTimeout>;
  private activeBatches = 0;
  private activeOverviews = 0;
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
    if (this.batchTimer || this.activeBatches >= BATCH_CONCURRENCY || !this.batch.size) return;
    this.batchTimer = setTimeout(() => { this.batchTimer = undefined; void this.flush(); }, 100);
  }

  private async flush() {
    while (this.activeBatches < BATCH_CONCURRENCY && this.batch.size) {
      const ids = [...this.batch].slice(0, LIMIT);
      ids.forEach(id => this.batch.delete(id));
      const epoch = this.generation, version = ++this.sequence;
      this.activeBatches++;
      void (async () => {
        try {
          const result = await this.bridge().seasonSummaries!(ids);
          if (epoch !== this.generation) return;
          for (const id of ids) {
            if (this.reads.has(id) || (this.cache.get(id)?.version ?? 0) > version) continue;
            const hint = result?.[id], info = listedSeasons(hint);
            if (info) {
              this.put(id, info, version, 600000);
              // Raw seasonCount/seasonLabel can include an unreleased season.
              // Keep the immediate hint, then verify it against the overview.
              if (hint?.seasonVerified !== true && this.visible.has(id)) this.multi.add(id);
            } else if (hint?.multiSeason === true) {
              const provisional = summarySeasons(hint);
              if (provisional) this.put(id, displaySeasonInfo(this.get(id), provisional), version, 120000);
              // Queue lightweight summary overview for multi-season items lacking an exact total.
              if (this.visible.has(id) && (!provisional || provisional.kind === 'multi' || provisional.kind === 'floor')) this.multi.add(id);
            } else if (!this.get(id)) this.put(id, undefined, version, 60000);
          }
          this.scheduleOverview();
        } catch { /* Missing optional metadata must never block the catalog. */ }
        finally {
          if (epoch === this.generation) {
            this.activeBatches--;
            this.scheduleBatch();
            if (!this.activeBatches && !this.batch.size) this.scheduleOverview();
          }
        }
      })();
    }
  }

  private scheduleOverview() {
    if (this.multiTimer || this.activeBatches > 0 || this.batch.size > 0 || this.activeOverviews >= OVERVIEW_CONCURRENCY || !this.multi.size) return;
    this.multiTimer = setTimeout(() => {
      this.multiTimer = undefined;
      if (this.activeBatches > 0 || this.batch.size > 0) return;
      while (this.activeOverviews < OVERVIEW_CONCURRENCY && this.multi.size) {
        const id = this.multi.values().next().value;
        if (!id) break;
        this.multi.delete(id);
        this.activeOverviews++;
        const epoch = this.generation;
        void this.overview(id, false, true)
          .catch(() => { /* The user-initiated overview can retry independently. */ })
          .finally(() => {
            if (epoch === this.generation) { this.activeOverviews--; this.scheduleOverview(); }
          });
      }
    }, OVERVIEW_DELAY);
  }

  overview(id: string, refresh = false, summary = false) {
    this.batch.delete(id); this.multi.delete(id);
    const bucket = summary ? this.summaryReads : this.reads;
    const pending = summary ? (this.reads.get(id) ?? this.summaryReads.get(id)) : this.reads.get(id);
    if (pending && !refresh) return pending;
    const epoch = this.generation, version = ++this.sequence;
    const read = requestSeasonOverview(this.bridge(), id, refresh, summary).then(result => {
      if (epoch !== this.generation || bucket.get(id) !== read) return result;
      const info = overviewSeasons(result);
      if (info) {
        const merged = displaySeasonInfo(this.get(id), info) ?? info;
        const ttl = merged.kind === 'total' && merged.count > 1 ? 600000 : 120000;
        this.put(id, merged, version, ttl);
        if (result.source === 'official') for (const row of result.seasons) {
          if (row.series.id !== id) this.put(row.series.id, displaySeasonInfo(this.get(row.series.id), merged) ?? merged, version, ttl);
        }
      } else if (result.status === 'ambiguous') this.put(id, undefined, version, 120000);
      else if (!this.get(id)) this.put(id, undefined, version, 120000);
      return result;
    }).finally(() => { if (bucket.get(id) === read) bucket.delete(id); });
    bucket.set(id, read);
    return read;
  }

  clear() {
    this.generation++;
    clearTimeout(this.multiTimer); clearTimeout(this.batchTimer);
    this.multiTimer = this.batchTimer = undefined;
    this.activeBatches = 0; this.activeOverviews = 0;
    this.cache.clear(); this.reads.clear(); this.summaryReads.clear(); this.multi.clear(); this.batch.clear();
    this.listeners.forEach(rows => rows.forEach(notify => notify()));
    this.visible.forEach((_, id) => this.batch.add(id)); this.scheduleBatch();
  }
}

export const seasonStore = new SeasonStore(() => window.hongguo);
