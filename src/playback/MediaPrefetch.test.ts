import {afterEach,describe,expect,it,vi} from 'vitest';
import {MediaPrefetch} from './MediaPrefetch';

const target=(episode:number)=>({seriesId:'12345678',episode,quality:'1080p',compatible:true});
const tick=async()=>{for(let i=0;i<5;i++)await Promise.resolve();};

afterEach(()=>vi.useRealTimers());

describe('后五集整集磁盘预缓存',()=>{
  it('为后续五集创建整集任务，等服务报告 complete 后再释放会话',async()=>{
    vi.useFakeTimers();
    const states=new Map<string,'preparing'|'complete'>(),posts:{path:string;options:any}[]=[];
    const request=vi.fn(async(path:string,options:any={})=>{
      if(path==='/media/session'&&options.method==='POST'){
        const id='prefetch-'+options.body.episode;states.set(id,'preparing');posts.push({path,options});
        return {id,phase:'preparing',url:'/'+id+'.m3u8'};
      }
      if(path.startsWith('/media/session/')&&options.method==='DELETE')return {phase:'cancelled'};
      const id=path.split('/').pop()!;return {id,phase:states.get(id)||'preparing',url:'/'+id+'.m3u8'};
    });
    const cache=new MediaPrefetch({request},async()=>false);
    cache.prepare([2,3,4,5,6].map(target));await tick();
    expect(posts).toHaveLength(5);
    expect(posts.map(item=>item.options.body)).toEqual(expect.arrayContaining([
      expect.objectContaining({episode:2,start:0,prefetch:true}),expect.objectContaining({episode:6,start:0,prefetch:true}),
    ]));
    for(const id of states.keys())states.set(id,'complete');
    await vi.advanceTimersByTimeAsync(350);await tick();
    expect(request.mock.calls.filter(([path,options])=>path.startsWith('/media/session/')&&options?.method==='DELETE')).toHaveLength(5);
  });

  it('重复安排同一集不重复创建，改集后取消旧任务',async()=>{
    const request=vi.fn(async(path:string,options:any={})=>{
      if(path==='/media/session')return new Promise(resolve=>setTimeout(()=>resolve({id:'old',phase:'preparing',url:'/old.m3u8'}),10));
      return {id:'old',phase:'preparing',url:'/old.m3u8'};
    });
    const cache=new MediaPrefetch({request},async()=>false);
    cache.prepare([target(2)]);cache.prepare([target(2)]);expect(request).toHaveBeenCalledOnce();
    cache.prepare([target(3)]);await new Promise(resolve=>setTimeout(resolve,20));
    expect(request.mock.calls.some(([path,options])=>path==='/media/session/old'&&options?.method==='DELETE')).toBe(true);
    cache.clear();
  });
});
