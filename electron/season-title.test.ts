import { describe, expect, it } from 'vitest';
import { parseSeasonTitle } from './season-title';

describe('标题季数解析', () => {
  it('解析中文与阿拉伯数字季标并从基础标题拆出季数', () => {
    expect(parseSeasonTitle('聚宝仙盆之杂灵根才是真BOSS第十八季')).toMatchObject({ base: '聚宝仙盆之杂灵根才是真BOSS', season: 18 });
    expect(parseSeasonTitle('万妖图录传第十六季')).toMatchObject({ base: '万妖图录传', season: 16 });
    expect(parseSeasonTitle('我家院子有棵通天树第二季')).toMatchObject({ base: '我家院子有棵通天树', season: 2 });
    expect(parseSeasonTitle('某剧第8季')).toMatchObject({ base: '某剧', season: 8 });
    expect(parseSeasonTitle('遮天：第一季')).toMatchObject({ base: '遮天', season: 1 });
    expect(parseSeasonTitle('某剧（第2季）')).toMatchObject({ base: '某剧', season: 2 });
  });
  it('无季标或普通年份不误判', () => {
    expect(parseSeasonTitle('谁让这个文盲修仙的')).toMatchObject({ base: '谁让这个文盲修仙的', season: 1, explicit: false });
    expect(parseSeasonTitle('1988，山乡青年从野菜收购闯出路')).toMatchObject({ season: 1, explicit: false });
    expect(parseSeasonTitle('公路求生榜一第三季')).toMatchObject({ base: '公路求生榜一', season: 3 });
    expect(parseSeasonTitle('')).toMatchObject({ base: '', season: 1 });
  });
});
