/**
 * 红果桌面公开片单缓存单元测试。
 * 参考 src/catalog-cache.ts 与 1.5.40 公开片单/季数字段持久化合同。
 * 流程：
 * 1) 模拟 localStorage 并重置模块 → 2) 校验首屏去重、空搜索、私密隔离与容量上限 →
 * 3) 校验 seasonCount / seasonLabel / multiSeason 规范化写入与跨重启恢复。
 * 参数与依赖：依赖 Vitest 与 src/catalog-cache，无真实文件系统或网络依赖。
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { CatalogResult } from './catalog-cache';
const data: CatalogResult = { items: [{ id: '12345678', title: '测试剧', cover: 'https://example.com/poster.jpg', intro: '', totalEpisodes: 8, tags: [], actors: [] }], hasMore: false };
const storage = new Map<string, string>();
beforeEach(() => { vi.resetModules(); storage.clear(); vi.stubGlobal('localStorage', { getItem: (key: string) => storage.get(key) || null, setItem: (key: string, value: string) => storage.set(key, value) }); });
describe('首屏缓存和空搜索', () => {
  const key = '/catalog/search?q=example#account=local';
  const sample = data.items[0];
  const repeated = [sample, { ...sample, id: '12345679', title: '第二条' }, { ...sample, title: '重复项' }];
  it('首屏缓存去重时保留首次出现的记录和原始游标', async () => {
    const cache = await import('./catalog-cache');
    cache.writeCatalog(key, { items: repeated, cursor: 'next-three', hasMore: true });
    expect(cache.readCatalog(key)).toMatchObject({ items: repeated.slice(0, 2), cursor: 'next-three', hasMore: true });
    expect(repeated).toHaveLength(3);
  });
  it('从旧版磁盘缓存恢复时也过滤重复作品且不恢复游标', async () => {
    const publicKey = '/catalog/rank?board=hot&genre=short_play';
    storage.set('hongguo:public-catalog-v2', JSON.stringify([{ key: publicKey, at: Date.now(), data: { items: repeated, cursor: 'old', hasMore: true } }]));
    const cache = await import('./catalog-cache');
    expect(cache.readCatalog(publicKey)).toMatchObject({ items: repeated.slice(0, 2), cursor: '', hasMore: false });
  });
  it('确认空结果只清理本账号的同一关键词', async () => {
    const cache = await import('./catalog-cache');
    const other = ['/catalog/search?q=other#account=local', '/catalog/search?q=example#account=other'];
    for (const name of [key, ...other]) cache.writeCatalog(name, data);
    cache.writeCatalog(key, { items: [], hasMore: false, cursor: '' });
    expect(cache.readCatalog(key)).toBeNull();
    for (const name of other) expect(cache.readCatalog(name)?.items).toEqual(data.items);
  });
  it('失败、警告、后台更新、过期或仍有后续页时不能清理可用缓存', async () => {
    const cache = await import('./catalog-cache');
    cache.writeCatalog(key, data);
    for (const fields of [{ warning: '暂时无法补齐' }, { cached: true }, { updating: true }, { stale: true }, { cursor: 'next' }, { hasMore: true }]) {
      cache.writeCatalog(key, { items: [], filters: { groups: [] }, ...fields });
      expect(cache.readCatalog(key)?.items).toEqual(data.items);
    }
    cache.writeCatalog(key, {} as CatalogResult);
    expect(cache.readCatalog(key)?.items).toEqual(data.items);
  });
});
describe('公开片单缓存', () => {
  it('导航读取可直接呈现曾加载的真实片单，并与调用者隔离', async () => { const cache = await import('./catalog-cache'); cache.writeCatalog('/catalog/home?mode=discover', data); const first = cache.readCatalog('/catalog/home?mode=discover')!; first.items[0].title = '修改'; expect(cache.readCatalog('/catalog/home?mode=discover')?.items[0].title).toBe('测试剧'); });
  it('重启后可读取公开片单且不会保存账号秘密', async () => { const cache = await import('./catalog-cache'); cache.writeCatalog('/catalog/home?mode=discover', { ...data, token: 'credential', cookie: 'private' } as CatalogResult); expect([...storage.values()].join('')).not.toMatch(/credential|private/); vi.resetModules(); const restarted = await import('./catalog-cache'); expect(restarted.readCatalog('/catalog/home?mode=discover')?.items).toHaveLength(1); });
  it('推荐与搜索只保留在内存，换号可清理', async () => { const cache = await import('./catalog-cache'); cache.writeCatalog('/catalog/home?mode=recommend#uid-a', data); cache.writeCatalog('/catalog/search?q=test', data); expect([...storage.values()].join('')).not.toContain('测试剧'); cache.clearPrivateCatalogs(); expect(cache.readCatalog('/catalog/home?mode=recommend#uid-a')).toBeNull(); });
  it('失败或空数据不覆盖已有可用片单', async () => { const cache = await import('./catalog-cache'); cache.writeCatalog('/catalog/home?mode=discover', data); cache.writeCatalog('/catalog/home?mode=discover', { items: [] }); expect(cache.readCatalog('/catalog/home?mode=discover')?.items).toHaveLength(1); });
  it('存储损坏时仍允许下一次网络结果写入', async () => { storage.set('hongguo:public-catalog-v2', 'broken'); const cache = await import('./catalog-cache'); expect(cache.readCatalog('/catalog/home?mode=discover')).toBeNull(); cache.writeCatalog('/catalog/home?mode=discover', data); expect(cache.readCatalog('/catalog/home?mode=discover')?.items).toHaveLength(1); });
  it('缓存有数量上限', async () => { const cache = await import('./catalog-cache'); for (let n = 0; n < 30; n++) cache.writeCatalog(`/catalog/rank?board=${n}`, data); expect(JSON.parse([...storage.values()][0])).toHaveLength(12); });
  it('公开筛选面板可单独缓存并在重启后完整保留多维分类', async () => {
    let cache = await import('./catalog-cache');
    const groups = [{ type: 'category_dim_theme', name: '题材', items: [{ id: 'cate_5021', name: '年代' }] }, { type: 'category_dim_role', name: '设定', items: Array.from({ length: 80 }, (_, n) => ({ id: `cate_${5200 + n}`, name: `设定 ${n}` })) }];
    cache.writeCatalog('/catalog/filters?genre=short_play', { items: [], filters: { groups } });
    vi.resetModules(); cache = await import('./catalog-cache');
    expect(cache.readCatalog('/catalog/filters?genre=short_play')?.filters).toMatchObject({ groups });
  });
  it('片单缓存保留真实榜单与详情统计字段并过滤不安全地址', async () => {
    let cache = await import('./catalog-cache');
    const key = '/catalog/rank?board=recommend&genre=short_play&limit=99';
    const rich = { ...data.items[0], score: '8.6', scoreCount: 937, recommendText: '993万推荐', heatText: '4373万热度', likeText: '387.2万点赞',
      favoriteText: '61.3万收藏', expectText: '1452万期待', reserveText: '454.2万人预约', playCount: 4398, followCount: 613, commentCount: 698,
      copyright: '出品方有限公司', producer: '出品方有限公司',
      cast: [{ name: '方洛', role: '主演', avatar: 'https://example.com/a.jpg' }, { name: '楚涵雅', role: '配角', avatar: 'javascript:alert(1)' }] };
    cache.writeCatalog(key, { items: [rich], hasMore: false });
    vi.resetModules(); cache = await import('./catalog-cache');
    const restored = cache.readCatalog(key)!.items[0];
    expect(restored).toMatchObject({ score: '8.6', scoreCount: 937, recommendText: '993万推荐', heatText: '4373万热度', likeText: '387.2万点赞',
      favoriteText: '61.3万收藏', expectText: '1452万期待', reserveText: '454.2万人预约', playCount: 4398, followCount: 613, commentCount: 698,
      copyright: '出品方有限公司', producer: '出品方有限公司' });
    expect(restored.cast).toEqual([{ name: '方洛', role: '主演', avatar: 'https://example.com/a.jpg' }, { name: '楚涵雅', role: '配角' }]);
  });
  it('榜单分类与历史背景筛选组重启后完整保留，空 ID 总榜不被丢弃', async () => {
    let cache = await import('./catalog-cache');
    const key = '/catalog/rank?board=must_watch&genre=short_play&limit=99';
    const groups = [
      { type: 'other', name: '综合', items: [{ id: '', name: '总榜' }, { id: 'gender_male', name: '男频' }] },
      { type: 'theme_plot', name: '主题情节', items: [{ id: 'cate_739', name: '逆袭' }] },
      { type: 'rank_background', name: '2026年', items: [{ id: 'date_all', name: '总榜' }, { id: 'date_202612', name: '12月' }] },
    ];
    cache.writeCatalog(key, { items: [data.items[0]], filters: { groups } });
    vi.resetModules();
    cache = await import('./catalog-cache');
    expect(cache.readCatalog(key)?.filters).toMatchObject({ groups });
  });
  it('题材、设定、背景及后续页的缓存相互独立', async () => {
    const cache = await import('./catalog-cache');
    for (const [query, title] of [['theme=cate_5000', '爱情'], ['theme=cate_5021', '年代'], ['setting=cate_5221&background=cate_5338', '女强现代'], ['theme=cate_5000&cursor=next', '爱情第二页']]) cache.writeCatalog(`/catalog/browse?${query}`, { ...data, items: [{ ...data.items[0], title }] });
    expect(cache.readCatalog('/catalog/browse?theme=cate_5000')?.items[0].title).toBe('爱情');
    expect(cache.readCatalog('/catalog/browse?theme=cate_5000&cursor=next')?.items[0].title).toBe('爱情第二页');
    expect(cache.readCatalog('/catalog/browse?setting=cate_5221&background=cate_5338')?.items[0].title).toBe('女强现代');
  });
  it('服务端确认可续页的片单缓存保留游标，重启后可直接滚动续页', async () => {
    let cache = await import('./catalog-cache');
    const key = '/catalog/rank?board=hot&genre=short_play';
    const items = Array.from({ length: 37 }, (_, index) => ({ ...data.items[0], id: String(52345678 + index) }));
    cache.writeCatalog(key, { items, hasMore: true, cursor: 'durable-cursor', resumable: true });
    vi.resetModules();
    cache = await import('./catalog-cache');
    const restored = cache.readCatalog(key)!;
    expect(restored.items).toHaveLength(37);
    expect(restored.cursor).toBe('durable-cursor');
    expect(restored.hasMore).toBe(true);
    expect(restored.resumable).toBe(true);
  });
  it('未确认持久化的旧缓存游标仍按原规则丢弃', async () => {
    const key = '/catalog/rank?board=hot&genre=short_play';
    storage.set('hongguo:public-catalog-v2', JSON.stringify([{ key, at: Date.now(), data: { items: data.items, hasMore: true, cursor: 'old' } }]));
    const cache = await import('./catalog-cache');
    expect(cache.readCatalog(key)).toMatchObject({ items: data.items, cursor: '', hasMore: false });
  });
  it('磁盘快照受字符预算约束并保留最新的缓存条目', async () => {
    const cache = await import('./catalog-cache');
    const big = { ...data.items[0], intro: 'x'.repeat(1800) };
    for (let n = 0; n < 12; n++) {
      cache.writeCatalog(`/catalog/rank?board=b${n}&genre=short_play`, {
        items: Array.from({ length: 90 }, (_, i) => ({ ...big, id: String(62345678 + n * 100 + i) })),
        hasMore: false,
      });
    }
    const raw = storage.get('hongguo:public-catalog-v2') || '';
    expect(raw.length).toBeGreaterThan(0);
    expect(raw.length).toBeLessThanOrEqual(2_000_000);
    expect(JSON.parse(raw).length).toBeLessThan(12);
    const saved = JSON.parse(raw);
    expect(saved.some((row: { key: string }) => row.key === '/catalog/rank?board=b11&genre=short_play')).toBe(true);
  });
  it('超过160部的合并片单在内存保持完整，不能把截断片单和末页游标落盘', async () => {
    let cache = await import('./catalog-cache');
    const key = '/catalog/rank?board=recommend&genre=series';
    const items = Array.from({ length: 200 }, (_, index) => ({ ...data.items[0], id: String(12345678 + index) }));
    cache.writeCatalog(key, { items: items.slice(0, 160), hasMore: true, cursor: 'after-160' });
    cache.writeCatalog(key, { items, hasMore: true, cursor: 'after-200' });
    const restored = cache.readCatalog(key)!;
    expect(restored.items.map(item => item.id)).toEqual(items.map(item => item.id));
    expect(restored.cursor).toBe('after-200');
    expect(restored.hasMore).toBe(true);
    expect(JSON.parse([...storage.values()].at(-1)!).some((row: { key: string }) => row.key === key)).toBe(false);
    vi.resetModules(); cache = await import('./catalog-cache');
    expect(cache.readCatalog(key)).toBeNull();
  });
  it('恰好160部的完整片单可恢复，但一次性分页游标不跨重启', async () => {
    let cache = await import('./catalog-cache');
    const key = '/catalog/rank?board=new&genre=series';
    const items = Array.from({ length: 160 }, (_, index) => ({ ...data.items[0], id: String(22345678 + index) }));
    cache.writeCatalog(key, { items, hasMore: true, cursor: 'after-160' });
    vi.resetModules(); cache = await import('./catalog-cache');
    expect(cache.readCatalog(key)).toMatchObject({ items, hasMore: false, cursor: '' });
  });
  it('片单超过内存容量时整条退出缓存，不能继续恢复过期前缀或游标', async () => {
    let cache = await import('./catalog-cache');
    const key = '/catalog/rank?board=recommend&genre=series';
    cache.writeCatalog(key, { ...data, hasMore: true, cursor: 'after-1' });
    cache.writeCatalog(key, { items: Array.from({ length: 1001 }, (_, index) => ({ ...data.items[0], id: String(32345678 + index) })), hasMore: true, cursor: 'after-1001' });
    expect(cache.readCatalog(key)).toBeNull();
    vi.resetModules(); cache = await import('./catalog-cache');
    expect(cache.readCatalog(key)).toBeNull();
  });
  it('不恢复旧版可能已截断但保留后续游标的片单', async () => {
    const key = '/catalog/rank?board=recommend&genre=series';
    storage.set('hongguo:public-catalog-v1', JSON.stringify([{ key, at: Date.now(), data: { ...data, hasMore: true, cursor: 'after-200' } }]));
    const cache = await import('./catalog-cache');
    expect(cache.readCatalog(key)).toBeNull();
  });
  it('磁盘条目超过容量时整条忽略，不截断其分页前缀', async () => {
    const key = '/catalog/rank?board=recommend&genre=series';
    storage.set('hongguo:public-catalog-v2', JSON.stringify([{ key, at: Date.now(), data: { items: Array.from({ length: 200 }, (_, index) => ({ ...data.items[0], id: String(42345678 + index) })), hasMore: true, cursor: 'after-200' } }]));
    const cache = await import('./catalog-cache');
    expect(cache.readCatalog(key)).toBeNull();
  });
  it('持久化并跨重启恢复 seasonCount、seasonLabel 与 multiSeason，规范化旧版季数标签', async () => {
    let cache = await import('./catalog-cache');
    const key = '/catalog/rank?board=recommend&genre=series';
    const items = [
      { ...data.items[0], id: '52345671', title: '总数作品', seasonCount: 3, multiSeason: true },
      { ...data.items[0], id: '52345672', title: '上新作品', seasonLabel: '第2季上新', multiSeason: true },
      { ...data.items[0], id: '52345673', title: '仅多季标记', multiSeason: true },
      { ...data.items[0], id: '52345674', title: '旧版标签作品', seasonCount: 0, tags: ['更新至第5季', '悬疑'] },
      { ...data.items[0], id: '52345675', title: '普通单季', seasonCount: -1, multiSeason: false, tags: ['回到1998'] },
    ];
    cache.writeCatalog(key, { items, hasMore: false });
    vi.resetModules();
    cache = await import('./catalog-cache');
    const restored = cache.readCatalog(key)!.items;

    expect(restored[0]).toMatchObject({ id: '52345671', seasonCount: 3 });
    expect(restored[0].seasonLabel).toBeUndefined();
    expect(restored[0].multiSeason).toBeUndefined();

    expect(restored[1]).toMatchObject({ id: '52345672', seasonLabel: '第2季上新' });
    expect(restored[1].seasonCount).toBeUndefined();

    expect(restored[2]).toMatchObject({ id: '52345673', multiSeason: true });
    expect(restored[2].seasonCount).toBeUndefined();
    expect(restored[2].seasonLabel).toBeUndefined();

    expect(restored[3]).toMatchObject({ id: '52345674', seasonLabel: '更新至第5季', tags: ['更新至第5季', '悬疑'] });
    expect(restored[4].seasonCount).toBeUndefined();
    expect(restored[4].seasonLabel).toBeUndefined();
    expect(restored[4].multiSeason).toBeUndefined();
  });
});
import {readCatalog,writeCatalog} from './catalog-cache';
describe('片单缓存不落盘一次性分页令牌',()=>{
  it('显示缓存仍在，恢复后的分页游标为空',async()=>{
    const key='/catalog/rank?board=recommend&genre=series';
    const item={id:'12345678',title:'缓存剧',cover:'',intro:'',totalEpisodes:1,tags:[],actors:[]};
    writeCatalog(key,{items:[item],hasMore:true,cursor:'one-time-token'});
    vi.resetModules();
    const restored=(await import('./catalog-cache')).readCatalog(key);
    expect(restored?.items).toHaveLength(1);
    expect(restored?.hasMore).toBe(false);
    expect(restored?.cursor).toBe('');
  });
});
