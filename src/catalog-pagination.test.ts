import {describe,expect,it} from 'vitest';
import {isExpiredCursor,mergeContinuation,resumableCursor} from './catalog-pagination';
const row=(id:string)=>({id,title:id});
describe('片单续页游标',()=>{
  it('缓存片单仅在服务端确认游标持久可用时才恢复续页',()=>{
    expect(resumableCursor(true,'stale')).toBe('');
    expect(resumableCursor(true,'durable',true)).toBe('durable');
    expect(resumableCursor(false,'fresh')).toBe('fresh');
    expect(resumableCursor(undefined,undefined)).toBe('');
  });
  it('令牌过期可从IPC仅保留的错误文案识别',()=>{
    expect(isExpiredCursor(Object.assign(new Error('x'),{code:'CURSOR_EXPIRED'}))).toBe(true);
    expect(isExpiredCursor(new Error("Error invoking remote method 'api:request': ContentRequestError: 榜单已更新，请刷新后继续"))).toBe(true);
    expect(isExpiredCursor(new Error('片单已更新，请刷新后继续浏览'))).toBe(true);
    expect(isExpiredCursor(new Error('榜单服务重复返回已有作品，已保留片单，请刷新重试'))).toBe(false);
    expect(isExpiredCursor(new Error('网络暂时不可用'))).toBe(false);
    expect(isExpiredCursor(null)).toBe(false);
  });
  it('续页去重且只采用新一页的真实游标与结束状态',()=>{
    expect(mergeContinuation([row('1'),row('2')],{items:[row('2'),row('3')],hasMore:true,cursor:'next'})).toEqual({items:[row('1'),row('2'),row('3')],hasMore:true,cursor:'next'});
    expect(mergeContinuation([row('1')],{items:[],hasMore:false,cursor:''})).toEqual({items:[row('1')],hasMore:false,cursor:''});
  });
  it('续页内部重复时保留最先出现的卡片，不改动已展示的前缀',()=>{
    const prefix = [row('1'),row('2')];
    const items = [row('2'),row('3'),{id:'3',title:'重复项'},row('4')];
    const merged = mergeContinuation(prefix,{items,hasMore:true,cursor:'page-3'});
    expect(merged).toEqual({items:[row('1'),row('2'),row('3'),row('4')],hasMore:true,cursor:'page-3'});
    expect(merged.items[1]).toBe(prefix[1]);
    expect(merged.items[2]).toBe(items[1]);
    expect(prefix).toHaveLength(2);
    expect(items).toHaveLength(4);
  });
  it('旧前缀和续页都重复时按首次出现顺序合并，仍沿用新游标',()=>{
    const prefix = [row('2'),row('1'),{id:'2',title:'重复前缀'}];
    const incoming = [row('1'),row('3'),{id:'3',title:'重复续页'}];
    const merged = mergeContinuation(prefix,{items:incoming,hasMore:true,cursor:'after-six'});
    expect(merged).toEqual({items:[row('2'),row('1'),row('3')],hasMore:true,cursor:'after-six'});
    expect(merged.items[0]).toBe(prefix[0]);
    expect(prefix).toHaveLength(3);
    expect(incoming).toHaveLength(3);
  });
});
