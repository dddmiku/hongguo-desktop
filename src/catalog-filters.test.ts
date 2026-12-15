import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { CatalogSelection } from './catalog-filters';
const storage = new Map<string, string>();
const selected: CatalogSelection = { board: 'hot', sort: 'hot_score', theme: 'cate_5000', setting: 'cate_5221', background: 'cate_5338', gender: '', days: '', status: '', style: '', expanded: true };
beforeEach(() => { vi.resetModules(); storage.clear(); vi.stubGlobal('localStorage', { getItem: (key: string) => storage.get(key) || null, setItem: (key: string, value: string) => storage.set(key, value) }); });

describe('真实分类查询与返回状态', () => {
  it('旧首页分类不会改变发现流，片库保留设定、背景的独立上游 ID', async () => {
    const { catalogRoute } = await import('./catalog-filters');
    expect(catalogRoute('discover', '', 'short_play', selected)).toBe('/catalog/home?genre=short_play&mode=discover');
    expect(catalogRoute('browse', '', 'short_play', selected)).toBe('/catalog/browse?genre=short_play&sort=hot_score&theme=cate_5000&setting=cate_5221&background=cate_5338');
    expect(catalogRoute('browse', '', 'short_play', { ...selected, theme: 'cate_5021', setting: '', background: '' })).toContain('theme=cate_5021&setting=&background=');
  });
  it('未选分类的首页仍请求公开发现，展开面板不会改变片单查询', async () => {
    const { catalogRoute } = await import('./catalog-filters');
    expect(catalogRoute('discover', '', 'short_play', { ...selected, theme: '', setting: '', background: '' })).toBe('/catalog/home?genre=short_play&mode=discover');
    expect(catalogRoute('browse', '', 'short_play', selected)).toBe(catalogRoute('browse', '', 'short_play', { ...selected, expanded: false }));
  });
  it('页面和作品类型切换后分别恢复筛选，重启也保留公开选项', async () => {
    let helper = await import('./catalog-filters');
    helper.saveCatalogSelection('browse:short_play', selected);
    helper.saveCatalogSelection('browse:comic_series', { ...selected, theme: 'cate_5876' });
    expect(helper.readCatalogSelection('discover:short_play').theme).toBe('');
    expect(helper.readCatalogSelection('browse:short_play')).toEqual(selected);
    vi.resetModules(); helper = await import('./catalog-filters');
    expect(helper.readCatalogSelection('browse:short_play')).toEqual(selected);
    expect(helper.readCatalogSelection('browse:comic_series').theme).toBe('cate_5876');
  });
  it('忽略持久化旧发现分类且不再保存发现分类偏好', async () => {
    storage.set('hongguo:catalog-selection-v1', JSON.stringify([['discover:short_play', selected], ['browse:short_play', selected]]));
    const helper = await import('./catalog-filters');
    expect(helper.readCatalogSelection('discover:short_play')).toMatchObject({ theme: '', setting: '', background: '', expanded: false });
    expect(helper.readCatalogSelection('browse:short_play')).toEqual(selected);
    helper.saveCatalogSelection('discover:short_play', selected);
    expect(helper.readCatalogSelection('discover:short_play').theme).toBe('');
    helper.saveCatalogSelection('browse:comic_series', selected);
    expect(storage.get('hongguo:catalog-selection-v1')).not.toContain('discover:');
  });
  it('仅排列真实上游选项，不给缺少爱情的 AI 分类补造标签', async () => {
    const { catalogGroups } = await import('./catalog-filters');
    const rows = catalogGroups({ groups: [{ type: 'category_dim_theme', items: [{ id: 'cate_316', name: '剧情' }, { id: 'cate_6', name: '奇幻' }] }] });
    expect(rows[0].items.map(item => item.name)).toEqual(['剧情', '奇幻']);
    const live = catalogGroups({ groups: [{ type: 'category_dim_theme', items: [{ id: 'cate_5001', name: '家庭' }, { id: 'cate_5021', name: '年代' }, { id: 'cate_5000', name: '爱情' }] }] });
    expect(live[0].items.map(item => item.id)).toEqual(['cate_5000', 'cate_5021', 'cate_5001']);
  });
  it('系列剧使用独立推荐榜和新季榜接口，不影响原作品类型和片库查询', async () => {
    const { catalogRoute, rankBoards, readCatalogSelection } = await import('./catalog-filters');
    const series = readCatalogSelection('rank:series');
    expect(series.board).toBe('recommend');
    expect(rankBoards('series')).toEqual([{ id: 'recommend', title: '推荐榜' }, { id: 'new', title: '新季榜' }]);
    expect(catalogRoute('rank', '', 'short_play', series, 'series')).toBe('/catalog/rank?board=recommend&genre=series');
    expect(catalogRoute('rank', '', 'comic_series', { ...series, board: 'new' }, 'series')).toBe('/catalog/rank?board=new&genre=series');
    expect(catalogRoute('rank', '', 'comic_series', selected)).toBe('/catalog/rank?board=hot&genre=comic_series');
    expect(catalogRoute('discover', '', 'short_play', selected, 'series')).toBe('/catalog/home?genre=short_play&mode=discover');
    expect(catalogRoute('browse', '', 'short_play', selected, 'series')).toBe(catalogRoute('browse', '', 'short_play', selected));
  });
  it('系列剧和原榜单分别记住子榜选择，重启后不会串榜', async () => {
    let helper = await import('./catalog-filters');
    helper.saveCatalogSelection('rank:series', { ...selected, board: 'new' });
    helper.saveCatalogSelection('rank:short_play', selected);
    vi.resetModules(); helper = await import('./catalog-filters');
    expect(helper.readCatalogSelection('rank:series').board).toBe('new');
    expect(helper.readCatalogSelection('rank:short_play').board).toBe('hot');
    expect(helper.readCatalogSelection('rank:comic_series').board).toBe('hot');
    helper.saveCatalogSelection('rank:series', { ...selected, board: 'recommend' });
    vi.resetModules(); helper = await import('./catalog-filters');
    expect(helper.readCatalogSelection('rank:series').board).toBe('recommend');
  });
  it('拒绝给原榜单恢复推荐榜，系列剧旧热播选择回落到推荐榜', async () => {
    storage.set('hongguo:catalog-selection-v1', JSON.stringify([['rank:series', selected], ['rank:short_play', { ...selected, board: 'recommend' }]]));
    const { readCatalogSelection, catalogRoute } = await import('./catalog-filters');
    expect(readCatalogSelection('rank:series').board).toBe('recommend');
    expect(readCatalogSelection('rank:short_play').board).toBe('hot');
    expect(catalogRoute('rank', '', 'short_play', selected, 'series')).toBe('/catalog/rank?board=recommend&genre=series');
  });
  it('新筛选仅转发真实选项ID，保留女频零值，展开与否不改变请求', async () => {
    const { catalogRoute, categorySelected } = await import('./catalog-filters');
    const combined = { ...selected, gender: '0', days: '7', status: '1', style: 'style_3d' };
    expect(catalogRoute('browse', '', 'comic_series', combined)).toBe('/catalog/browse?genre=comic_series&sort=hot_score&theme=cate_5000&setting=cate_5221&background=cate_5338&gender=0&days=7&status=1&style=style_3d');
    expect(catalogRoute('browse', '', 'comic_series', { ...combined, expanded: false })).toBe(catalogRoute('browse', '', 'comic_series', combined));
    expect(categorySelected({ ...selected, theme: '', setting: '', background: '', gender: '0' })).toBe(true);
    expect(catalogRoute('rank', '', 'comic_series', combined)).not.toContain('gender=');
  });
  it('新维度按作品类型恢复，旧偏好缺少字段时安全回落空值', async () => {
    const legacy = { board: 'hot', sort: 'hot_score', theme: 'cate_5000', setting: '', background: '', expanded: false };
    storage.set('hongguo:catalog-selection-v1', JSON.stringify([['browse:short_play', legacy]]));
    let helper = await import('./catalog-filters');
    expect(helper.readCatalogSelection('browse:short_play')).toMatchObject({ ...legacy, gender: '', days: '', status: '', style: '' });
    const combined = { ...selected, gender: '0', days: '14', status: '1', style: 'style_3d' };
    helper.saveCatalogSelection('browse:comic_series', combined);
    vi.resetModules(); helper = await import('./catalog-filters');
    expect(helper.readCatalogSelection('browse:comic_series')).toEqual(combined);
    expect(helper.readCatalogSelection('browse:ai_series')).toMatchObject({ gender: '', days: '', status: '', style: '', expanded: false });
  });
  it('只展示存在的真实受众、上新、状态和画风分组，不给其他类型补造维度', async () => {
    const { catalogGroups } = await import('./catalog-filters');
    const rows = catalogGroups({ groups: [
      { type: 'gender', items: [{ id: '0', name: '女频' }] },
      { type: 'online_time', items: [{ id: '7', name: '近期上新' }] },
      { type: 'creation_status', items: [{ id: '1', name: '连载' }] },
      { type: 'category_dim_art_style', items: [{ id: 'style_3d', name: '3D' }] },
      { type: 'unknown_dimension', items: [{ id: 'fake', name: '不支持' }] },
    ] });
    expect(rows.map(row => row.name)).toEqual(['受众', '上新', '状态', '画风']);
    expect(rows[0].items[0].id).toBe('0');
    expect(catalogGroups({ groups: [{ type: 'gender', items: [{ id: '0', name: '女频' }] }] })).toHaveLength(1);
  });
  it('已选的长列表项置前但不删除或修改其它真实选项', async () => {
    const { prioritizeCategoryOptions } = await import('./catalog-filters');
    const items = Array.from({ length: 52 }, (_, index) => ({ id: 'category_' + index, name: '分类' + index }));
    const ordered = prioritizeCategoryOptions(items, 'category_51');
    expect(ordered[0]).toBe(items[51]);
    expect(ordered).toHaveLength(52);
    expect(new Set(ordered.map(item => item.id))).toEqual(new Set(items.map(item => item.id)));
    expect(items[0].id).toBe('category_0');
    expect(prioritizeCategoryOptions(items, 'missing')).toEqual(items);
  });
  it('全局受众映射为真实请求参数，只在发现、推荐和非系列榜单追加', async () => {
    const { catalogRankRoute, catalogRoute, contentGenderFilter } = await import('./catalog-filters');
    expect(contentGenderFilter('all')).toBe('');
    expect(contentGenderFilter('male')).toBe('1');
    expect(contentGenderFilter('female')).toBe('0');
    expect(catalogRoute('discover', '', 'short_play', selected, 'short_play', '1'))
      .toBe('/catalog/home?genre=short_play&mode=discover&gender=1');
    expect(catalogRoute('recommend', '', 'short_play', selected, 'short_play', '0'))
      .toBe('/catalog/home?genre=short_play&mode=recommend&gender=0');
    expect(catalogRoute('rank', '', 'short_play', selected, 'short_play', '1'))
      .toBe('/catalog/rank?board=hot&genre=short_play&gender=1');
    expect(catalogRoute('rank', '', 'short_play', selected, 'series', '1'))
      .toBe('/catalog/rank?board=recommend&genre=series');
    expect(catalogRankRoute('new', 'comic_series', '0'))
      .toBe('/catalog/rank?board=new&genre=comic_series&gender=0');
    expect(catalogRankRoute('new', 'series', '0'))
      .toBe('/catalog/rank?board=new&genre=series');
  });
  it('探索片库默认跟随全局受众，手动选择后独立于全局设置', async () => {
    let helper = await import('./catalog-filters');
    const initial = helper.readCatalogSelection('browse:short_play');
    expect(helper.resolveCatalogSelection(initial, 'all').gender).toBe('');
    expect(helper.resolveCatalogSelection(initial, 'male').gender).toBe('1');
    expect(helper.resolveCatalogSelection(initial, 'female').gender).toBe('0');
    const themed = helper.updateCatalogSelection(initial, { theme: 'cate_5000' });
    expect(themed.genderManual).toBeUndefined();
    expect(helper.resolveCatalogSelection(themed, 'female').gender).toBe('0');
    const manualMale = helper.updateCatalogSelection(initial, { gender: '1' });
    expect(manualMale.genderManual).toBe(true);
    expect(helper.resolveCatalogSelection(manualMale, 'female').gender).toBe('1');
    const manualAll = helper.updateCatalogSelection(manualMale, { gender: '' });
    expect(manualAll.genderManual).toBe(true);
    expect(helper.resolveCatalogSelection(manualAll, 'female').gender).toBe('');
    helper.saveCatalogSelection('browse:short_play', manualAll);
    vi.resetModules();
    helper = await import('./catalog-filters');
    expect(helper.readCatalogSelection('browse:short_play')).toMatchObject({ gender: '', genderManual: true });
    expect(helper.resolveCatalogSelection(helper.readCatalogSelection('browse:short_play'), 'female').gender).toBe('');
  });
});
