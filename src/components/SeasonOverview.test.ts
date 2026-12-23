/**
 * 红果桌面全部季概览读取与共享回写单元测试。
 * 参考 src/components/SeasonOverview.tsx 与 src/season-store.ts（1.5.40）。
 * 流程：
 * 1) 校验 requestSeasonOverview 对错作品响应、不完整结果与多季顺序的边界处理 →
 * 2) 校验通过 seasonStore.overview 首次加载与刷新回写共享缓存及触发订阅通知。
 * 参数与依赖：依赖 Vitest、SeasonOverview 与 seasonStore，使用 stub window.hongguo 无外部网络依赖。
 */
import {afterEach,describe,expect,it,vi} from 'vitest';
import type {NativeBridge,SeasonOverview} from '../../shared/contracts';
import {requestSeasonOverview} from './SeasonOverview';
import {seasonStore} from '../season-store';

const source='12345678';
const overview:SeasonOverview={seriesId:source,status:'single',source:null,currentSeason:1,seasons:[]};
const bridge=(request:(route:string,options?:unknown)=>Promise<unknown>)=>({request} as Pick<NativeBridge,'request'>);

describe('全部季读取边界',()=>{
  it('错误作品的响应进入可重试错误，后续刷新可以读到当前作品',async()=>{
    let attempt=0;
    const request=vi.fn(async()=>attempt++===0?{...overview,seriesId:'87654321'}:overview);
    const api=bridge(request);
    await expect(requestSeasonOverview(api,source)).rejects.toThrow('季信息与当前剧集不一致，请重试');
    await expect(requestSeasonOverview(api,source,true)).resolves.toBe(overview);
    expect(request.mock.calls[1]).toEqual([`/catalog/series/${source}/seasons?refresh=true`,{timeout:90000}]);
  });
  it('正确作品的单季结果保持正常并使用现有超时预算',async()=>{
    const request=vi.fn(async()=>overview);
    await expect(requestSeasonOverview(bridge(request),source)).resolves.toBe(overview);
    expect(request).toHaveBeenCalledWith(`/catalog/series/${source}/seasons`,{timeout:90000});
  });
  it('不完整的当季结果保留完整性提示，刷新能补回其余官方季',async()=>{
    const first={id:source,title:'第一季',cover:'',intro:'',totalEpisodes:12,tags:[],actors:[]};
    const partial:SeasonOverview={...overview,complete:false,warning:'部分季暂未补齐，可刷新重试。',seasons:[{season:1,series:first}]};
    const complete:SeasonOverview={...partial,status:'found',complete:true,warning:undefined,seasons:[...partial.seasons,{season:2,series:{...first,id:'87654321',title:'第二季',totalEpisodes:22}}]};
    const request=vi.fn(async(route:string)=>route.includes('refresh=true')?complete:partial);
    const api=bridge(request);
    const current=await requestSeasonOverview(api,source);
    expect(current.complete).toBe(false);expect(current.warning).toBe(partial.warning);expect(current.seasons).toEqual(partial.seasons);
    const refreshed=await requestSeasonOverview(api,source,true);
    expect(refreshed.complete).toBe(true);expect(refreshed.seasons.map(item=>item.season)).toEqual([1,2]);
    expect(current.complete).toBe(false);expect(current.seasons).toHaveLength(1);
  });
  it('第十八季读取和刷新都保留完整十九季及官方季顺序',async()=>{
    const complete:SeasonOverview={seriesId:source,status:'found',source:'official',currentSeason:18,complete:true,
      seasons:Array.from({length:19},(_,index)=>({season:index+1,series:{id:String(Number(source)-17+index),title:`第 ${index+1} 季`,cover:'',intro:'',totalEpisodes:101+index,tags:[],actors:[]}}))};
    const refreshed:SeasonOverview={...complete,seasons:complete.seasons.map(item=>item.season===19?{...item,series:{...item.series,totalEpisodes:120}}:item)};
    const request=vi.fn(async(route:string)=>route.endsWith('?refresh=true')?refreshed:complete);
    const api=bridge(request);
    const initial=await requestSeasonOverview(api,source);
    const updated=await requestSeasonOverview(api,source,true);
    expect(initial).toEqual(complete);expect(updated).toEqual(refreshed);
    for(const result of [initial,updated]){
      expect(result.complete).toBe(true);expect(result.currentSeason).toBe(18);
      expect(result.seasons).toHaveLength(19);
      expect(result.seasons.map(item=>item.season)).toEqual(Array.from({length:19},(_,index)=>index+1));
      expect(result.seasons[17].series.id).toBe(source);
      expect(result.seasons[18].series.title).toBe('第 19 季');
    }
    expect(initial.seasons[18].series.totalEpisodes).toBe(119);
    expect(updated.seasons[18].series.totalEpisodes).toBe(120);
    expect(request.mock.calls).toEqual([[`/catalog/series/${source}/seasons`,{timeout:90000}],[`/catalog/series/${source}/seasons?refresh=true`,{timeout:90000}]]);
  });
});

describe('seasonStore.overview 共享与刷新回写',()=>{
  afterEach(()=>{
    seasonStore.clear();
    vi.unstubAllGlobals();
  });

  it('首次读取与刷新都会把核实结果回写共享缓存并同步同系列官方季',async()=>{
    const s1={id:source,title:'第一季',cover:'',intro:'',totalEpisodes:60,tags:[],actors:[]};
    const s2={...s1,id:'87654321',title:'第二季'};
    const s3={...s1,id:'87654322',title:'第三季'};
    const partial:SeasonOverview={
      seriesId:source,status:'found',source:'official',currentSeason:1,complete:false,
      warning:'部分季暂未补齐，可刷新重试。',
      seasons:[{season:1,series:s1},{season:2,series:s2}],
    };
    const complete:SeasonOverview={
      seriesId:source,status:'found',source:'official',currentSeason:1,complete:true,
      seasons:[{season:1,series:s1},{season:2,series:s2},{season:3,series:s3}],
    };
    const request=vi.fn(async(route:string)=>route.includes('refresh=true')?complete:partial);
    vi.stubGlobal('window',{hongguo:bridge(request)});

    const onSource=vi.fn();
    const onSecond=vi.fn();
    const unsub1=seasonStore.subscribe(source,onSource);
    const unsub2=seasonStore.subscribe(s2.id,onSecond);

    await expect(seasonStore.overview(source)).resolves.toEqual(partial);
    expect(seasonStore.get(source)).toEqual({count:2,text:'已找到2季',kind:'partial'});
    expect(seasonStore.get(s2.id)).toEqual({count:2,text:'已找到2季',kind:'partial'});
    expect(onSource).toHaveBeenCalledTimes(1);
    expect(onSecond).toHaveBeenCalledTimes(1);

    await expect(seasonStore.overview(source,true)).resolves.toEqual(complete);
    expect(seasonStore.get(source)).toEqual({count:3,text:'共3季',kind:'total'});
    expect(seasonStore.get(s2.id)).toEqual({count:3,text:'共3季',kind:'total'});
    expect(seasonStore.get(s3.id)).toEqual({count:3,text:'共3季',kind:'total'});
    expect(onSource).toHaveBeenCalledTimes(2);
    expect(onSecond).toHaveBeenCalledTimes(2);
    expect(request.mock.calls).toEqual([[`/catalog/series/${source}/seasons`,{timeout:90000}],[`/catalog/series/${source}/seasons?refresh=true`,{timeout:90000}]]);
    unsub1();unsub2();
  });
});
