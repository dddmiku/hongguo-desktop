/**
 * 红果桌面 SeasonStore 季数状态管理单元测试。
 * 参考 src/season-store.ts 与 shared/contracts.ts 的批量摘要及概览共享合同（1.5.40）。
 * 流程：
 * 1) 构造伪造 NativeBridge 与假定时器 → 2) 校验批量合并（单批 <= 20、去重与离屏取消）→
 * 3) 校验仅 multiSeason:true 且缺数量项延迟串行补查概览 →
 * 4) 校验 overview() 并发去重、强制刷新与官方多季回写共享缓存 →
 * 5) 校验订阅通知与 clear() 清空缓存及丢弃过期请求。
 * 参数与依赖：依赖 Vitest 假定时器与 src/season-store，无真实 IPC 或网络依赖。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { NativeBridge, SeasonOverview, SeasonSummary, Series } from '../shared/contracts';
import { visibleSeasonInfo } from './season-info';
import { SeasonStore } from './season-store';

type MockBridge = Pick<NativeBridge, 'seasonSummaries' | 'request'>;

const makeSeries = (id: string, title = '测试剧'): Series => ({
  id, title, cover: '', intro: '', totalEpisodes: 60, tags: [], actors: [],
});

const makeOverview = (
  seriesId: string,
  seasons: { season: number; id: string }[],
  overrides: Partial<SeasonOverview> = {},
): SeasonOverview => ({
  seriesId,
  status: seasons.length > 1 ? 'found' : 'single',
  source: seasons.length > 1 ? 'official' : null,
  currentSeason: seasons.find(item => item.id === seriesId)?.season ?? 1,
  complete: true,
  seasons: seasons.map(item => ({ season: item.season, series: makeSeries(item.id, `第${item.season}季`) })),
  ...overrides,
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

describe('SeasonStore 批量合并、补查与共享缓存', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('按单批最多 20 个合并去重请求，忽略非法 ID 并在离屏后取消待查项', async () => {
    const calls: string[][] = [];
    const seasonSummaries = vi.fn(async (ids: string[]) => {
      calls.push(ids);
      const out: Record<string, SeasonSummary> = {};
      for (const id of ids) out[id] = { seasonCount: 2 };
      return out;
    });
    const request = vi.fn();
    const store = new SeasonStore(() => ({ seasonSummaries, request } as MockBridge));

    const ids = Array.from({ length: 25 }, (_, i) => String(10000001 + i));
    // 重复 enter 同一 ID、混入非法 ID，并在防抖前释放一个离屏项
    store.enter('invalid-id');
    store.enter('1234567');
    const releaseFirstA = store.enter(ids[0]);
    store.enter(ids[0]);
    releaseFirstA(); // 引用计数仍为 1，不应被取消

    const releaseCancelled = store.enter('29999999');
    releaseCancelled(); // 引用计数归 0，应在发批前移除

    for (const id of ids.slice(1)) store.enter(id);

    await vi.advanceTimersByTimeAsync(100);
    expect(calls).toHaveLength(2);
    expect(calls[0]).toHaveLength(20);
    expect(new Set(calls[0]).size).toBe(20);
    expect(calls[0]).toContain(ids[0]);
    expect(calls[0]).not.toContain('29999999');
    expect(calls[1]).toHaveLength(5);
    expect([...calls[0], ...calls[1]]).toEqual(ids);
    expect(store.get(ids[0])).toEqual({ count: 2, text: '共2季', kind: 'total' });
    expect(store.get(ids[24])).toEqual({ count: 2, text: '共2季', kind: 'total' });
    expect(request).not.toHaveBeenCalled();

    // 未过期命中缓存的 ID 再次 enter 不再重复请求
    store.enter(ids[0]);
    await vi.advanceTimersByTimeAsync(200);
    expect(seasonSummaries).toHaveBeenCalledTimes(2);
  });

  it('未核实多季项不展示“多季”，显式更新标签也进入轻量 summary 核实并排除预约季', async () => {
    const idCount = '10000001';
    const idLabel = '10000002';
    const idSingle = '10000003';
    const idMultiA = '10000004';
    const idMultiB = '10000005';
    const idMultiLeft = '10000006';
    const idMultiC = '10000007';

    const pendingA = deferred<SeasonOverview>();
    const pendingB = deferred<SeasonOverview>();
    const pendingC = deferred<SeasonOverview>();
    const pendingLabel = deferred<SeasonOverview>();
    const seasonSummaries = vi.fn(async () => ({
      [idCount]: { seasonCount: 3, seasonVerified: true },
      [idLabel]: { seasonLabel: '第2季上新', multiSeason: true },
      [idSingle]: { multiSeason: false },
      [idMultiA]: { multiSeason: true, seasonIndex: 17 },
      [idMultiB]: { multiSeason: true },
      [idMultiLeft]: { multiSeason: true },
      [idMultiC]: { multiSeason: true },
    }));
    const request = vi.fn((route: string) => {
      if (route.includes(idLabel)) return pendingLabel.promise;
      if (route.includes(idMultiA)) return pendingA.promise;
      if (route.includes(idMultiB)) return pendingB.promise;
      if (route.includes(idMultiC)) return pendingC.promise;
      throw new Error('unexpected route: ' + route);
    });
    const store = new SeasonStore(() => ({ seasonSummaries, request } as MockBridge));

    store.enter(idCount);
    store.enter(idLabel);
    store.enter(idSingle);
    store.enter(idMultiA);
    store.enter(idMultiB);
    const leaveThird = store.enter(idMultiLeft);
    store.enter(idMultiC);

    // 触发批量摘要
    await vi.advanceTimersByTimeAsync(100);
    expect(store.get(idCount)).toEqual({ count: 3, text: '共3季', kind: 'total' });
    expect(store.get(idLabel)).toEqual({ count: 2, text: '第2季上新', kind: 'latest' });
    expect(store.get(idSingle)).toBeUndefined();
    // 仅凭 multiSeason/seasonIndex 不展示标签，避免把预约季算进“多季”
    expect(store.get(idMultiA)).toBeUndefined();
    expect(store.get(idMultiB)).toBeUndefined();
    expect(store.get(idMultiC)).toBeUndefined();
    expect(request).not.toHaveBeenCalled();

    // 离屏项在延迟到期前离开视口
    leaveThird();

    // 未到 300ms 不发起概览请求
    await vi.advanceTimersByTimeAsync(250);
    expect(request).not.toHaveBeenCalled();

    // 到达 300ms 按并发上限 4 发起显式标签与 multi 项的轻量 summary 补查
    await vi.advanceTimersByTimeAsync(50);
    expect(request).toHaveBeenCalledTimes(4);
    expect(request).toHaveBeenNthCalledWith(1, `/catalog/series/${idLabel}/seasons?summary=true`, { timeout: 90000 });
    expect(request).toHaveBeenNthCalledWith(2, `/catalog/series/${idMultiA}/seasons?summary=true`, { timeout: 90000 });
    expect(request).toHaveBeenNthCalledWith(3, `/catalog/series/${idMultiB}/seasons?summary=true`, { timeout: 90000 });
    expect(request).toHaveBeenNthCalledWith(4, `/catalog/series/${idMultiC}/seasons?summary=true`, { timeout: 90000 });

    // 四个请求均在途时不会重复发起
    await vi.advanceTimersByTimeAsync(2000);
    expect(request).toHaveBeenCalledTimes(4);

    pendingLabel.resolve(makeOverview(idLabel, [{ season: 1, id: idLabel }]));
    pendingA.resolve(makeOverview(idMultiA, Array.from({ length: 17 }, (_, i) => ({ season: i + 1, id: i === 16 ? idMultiA : String(10000300 + i) }))));
    pendingB.resolve(makeOverview(idMultiB, [{ season: 1, id: idMultiB }, { season: 2, id: '10000052' }, { season: 3, id: '10000053' }]));
    pendingC.resolve(makeOverview(idMultiC, Array.from({ length: 5 }, (_, i) => ({ season: i + 1, id: i === 4 ? idMultiC : String(10000200 + i) }))));
    await Promise.resolve();
    await vi.advanceTimersByTimeAsync(2000);

    // 列表写“第2季上新”但概览只有一季可播时，核实结果覆盖旧标签且不展示季数徽标
    expect(store.get(idLabel)).toEqual({ count: 1, text: '共1季', kind: 'total' });
    expect(visibleSeasonInfo(store.get(idLabel))).toBeUndefined();
    // 离屏项、已有精确数量、非多季项均不会触发概览请求；其余项升级为精确总季数
    expect(request).toHaveBeenCalledTimes(4);
    expect(store.get(idMultiA)).toEqual({ count: 17, text: '共17季', kind: 'total' });
    expect(store.get(idMultiB)).toEqual({ count: 3, text: '共3季', kind: 'total' });
    expect(store.get('10000053')).toEqual({ count: 3, text: '共3季', kind: 'total' });
    expect(store.get(idMultiC)).toEqual({ count: 5, text: '共5季', kind: 'total' });
  });

  it('显式“共10季”经概览核实只有9个可播季后改为“共9季”', async () => {
    const id = '40000001';
    const seasonSummaries = vi.fn(async () => ({ [id]: { seasonLabel: '共10季' } }));
    const request = vi.fn(async () => makeOverview(id, Array.from({ length: 9 }, (_, i) => ({
      season: i + 1,
      id: i === 8 ? id : String(40000100 + i),
    }))));
    const store = new SeasonStore(() => ({ seasonSummaries, request } as MockBridge));

    store.enter(id);
    await vi.advanceTimersByTimeAsync(100);
    expect(store.get(id)).toEqual({ count: 10, text: '共10季', kind: 'total' });
    await vi.advanceTimersByTimeAsync(300);
    await Promise.resolve();

    expect(request).toHaveBeenCalledWith(`/catalog/series/${id}/seasons?summary=true`, { timeout: 90000 });
    expect(store.get(id)).toEqual({ count: 9, text: '共9季', kind: 'total' });
  });

  it('overview() 支持并发复用、强制刷新、同系列官方季回写与订阅通知', async () => {
    const id1 = '20000001';
    const id2 = '20000002';
    const id3 = '20000003';
    const firstRead = deferred<SeasonOverview>();
    const request = vi.fn((route: string) => {
      if (route.includes('refresh=true')) {
        return Promise.resolve(makeOverview(id1, [
          { season: 1, id: id1 }, { season: 2, id: id2 }, { season: 3, id: id3 },
        ]));
      }
      return firstRead.promise;
    });
    const store = new SeasonStore(() => ({ request } as MockBridge));

    const onId1 = vi.fn();
    const onId2 = vi.fn();
    const unsub1 = store.subscribe(id1, onId1);
    const unsub2 = store.subscribe(id2, onId2);

    // 同 ID 未 refresh 的并发读取复用同一请求
    const p1 = store.overview(id1);
    const p2 = store.overview(id1);
    expect(p1).toBe(p2);
    expect(request).toHaveBeenCalledTimes(1);

    firstRead.resolve(makeOverview(id1, [{ season: 1, id: id1 }, { season: 2, id: id2 }], { complete: false }));
    await p1;

    expect(store.get(id1)).toEqual({ count: 2, text: '已找到2季', kind: 'partial' });
    expect(store.get(id2)).toEqual({ count: 2, text: '已找到2季', kind: 'partial' });
    expect(onId1).toHaveBeenCalledTimes(1);
    expect(onId2).toHaveBeenCalledTimes(1);

    // 退订 id2 后不再收到刷新通知
    unsub2();
    await store.overview(id1, true);
    expect(request).toHaveBeenCalledTimes(2);
    expect(request).toHaveBeenLastCalledWith(`/catalog/series/${id1}/seasons?refresh=true`, { timeout: 90000 });
    expect(store.get(id1)).toEqual({ count: 3, text: '共3季', kind: 'total' });
    expect(store.get(id2)).toEqual({ count: 3, text: '共3季', kind: 'total' });
    expect(store.get(id3)).toEqual({ count: 3, text: '共3季', kind: 'total' });
    expect(onId1).toHaveBeenCalledTimes(2);
    expect(onId2).toHaveBeenCalledTimes(1);

    // 非 official 来源（title）只回写当前 seriesId，不扩散到其他季
    const idTitle1 = '20000011';
    const idTitle2 = '20000012';
    request.mockResolvedValueOnce(makeOverview(idTitle1, [
      { season: 1, id: idTitle1 }, { season: 2, id: idTitle2 },
    ], { source: 'title' }));
    await store.overview(idTitle1);
    expect(store.get(idTitle1)).toEqual({ count: 2, text: '共2季', kind: 'total' });
    expect(store.get(idTitle2)).toBeUndefined();

    // ambiguous 结果清除已有缓存
    request.mockResolvedValueOnce({
      seriesId: id1, status: 'ambiguous', source: null, currentSeason: null, seasons: [],
    });
    await store.overview(id1, true);
    expect(store.get(id1)).toBeUndefined();
    unsub1();
  });

  it('clear() 清空缓存、通知订阅者、丢弃在途旧响应并为仍可见项重新入批', async () => {
    const idVisible = '30000001';
    const idStale = '30000002';
    const inflightOverview = deferred<SeasonOverview>();
    let batchCall = 0;
    const seasonSummaries = vi.fn(async (ids: string[]) => {
      batchCall++;
      const out: Record<string, SeasonSummary> = {};
      for (const id of ids) out[id] = { seasonCount: batchCall === 1 ? 2 : 5 };
      return out;
    });
    const request = vi.fn(() => inflightOverview.promise);
    const store = new SeasonStore(() => ({ seasonSummaries, request } as MockBridge));

    const notifyVisible = vi.fn();
    const notifyStale = vi.fn();
    store.subscribe(idVisible, notifyVisible);
    store.subscribe(idStale, notifyStale);

    store.enter(idVisible);
    await vi.advanceTimersByTimeAsync(100);
    expect(store.get(idVisible)).toEqual({ count: 2, text: '共2季', kind: 'total' });

    // 发起一个在途概览，随后执行 clear()
    const staleRead = store.overview(idStale);
    store.clear();

    expect(store.get(idVisible)).toBeUndefined();
    expect(notifyVisible).toHaveBeenCalledTimes(2);
    expect(notifyStale).toHaveBeenCalledTimes(1);

    // 旧代在途响应返回时不能写回缓存
    inflightOverview.resolve(makeOverview(idStale, [{ season: 1, id: idStale }, { season: 2, id: '30000003' }]));
    await staleRead;
    expect(store.get(idStale)).toBeUndefined();
    expect(store.get('30000003')).toBeUndefined();

    // 仍可见的 idVisible 会在 clear() 后自动重新批量查询
    await vi.advanceTimersByTimeAsync(100);
    expect(seasonSummaries).toHaveBeenCalledTimes(2);
    expect(seasonSummaries).toHaveBeenLastCalledWith([idVisible]);
    expect(store.get(idVisible)).toEqual({ count: 5, text: '共5季', kind: 'total' });
  });
});
