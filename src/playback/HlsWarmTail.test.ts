/**
 * 红果 PC 整集预热与片尾交接回归，参考 HlsDeckLoader 和 hls.js 的 BUFFER_EOS/BUFFERED_TO_END 契约。
 * 模拟解码帧和 VOD 片段 → 触发封尾及迟到补片 → 检查重新封尾、交接门槛和释放后的回调。
 * 在仓库根运行 npm test -- src/playback/HlsWarmTail.test.ts；依赖 Vitest，不访问网络或账号。
 */
import {afterEach,expect,it,vi} from 'vitest';
vi.mock('hls.js',()=>{
  class Engine {
    static instances:Engine[]=[];
    static Events={MANIFEST_PARSED:'manifest',LEVEL_UPDATED:'level',FRAG_BUFFERED:'buffered',ERROR:'error',BUFFER_EOS:'eos',BUFFERED_TO_END:'bufferedEnd'};
    static ErrorTypes={NETWORK_ERROR:'network',MEDIA_ERROR:'media'};
    static ErrorDetails={BUFFER_FULL_ERROR:'full'};
    static isSupported=()=>true;
    config:any;levels:any[]=[];currentLevel=0;handlers=new Map<string,Function[]>();
    constructor(config:any){this.config=config;Engine.instances.push(this);}
    on(name:string,fn:Function){this.handlers.set(name,[...(this.handlers.get(name)||[]),fn]);}
    emit(name:string,data?:unknown){for(const fn of this.handlers.get(name)||[])fn(name,data);}
    bufferedToEnd=false;
    trigger=vi.fn();
    attachMedia(){}loadSource(){}startLoad(){}stopLoad(){}destroy(){}
  }
  return {default:Engine};
});
vi.mock('./capabilities',()=>({hardwareHevc:vi.fn(async()=>false)}));
import Hls from 'hls.js';
import {hardwareHevc} from './capabilities';
import {HlsDeckLoader} from './HlsDeck';
import type {NativeBridge} from '../../shared/contracts';
import type {PreparationHandoff} from './SeamlessSwitcher';

afterEach(()=>{vi.useRealTimers();vi.restoreAllMocks();vi.unstubAllGlobals();(Hls as any).instances=[];vi.mocked(hardwareHevc).mockResolvedValue(false);});

async function warm(hevc=false,options:{handoff?:PreparationHandoff;holdFrame?:boolean}={}){
  vi.useFakeTimers();vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
  vi.mocked(hardwareHevc).mockResolvedValue(hevc);
  let end=8;const listeners=new Map<string,Set<()=>void>>();
  let frame:(()=>void)|undefined;
  const element={readyState:4,videoWidth:1920,duration:50.166666,currentTime:.15,paused:true,ended:false,
    buffered:{length:1,start:()=>0,end:()=>end},style:{visibility:''},muted:false,volume:1,
    pause:vi.fn(()=>{element.paused=true;}),play:vi.fn(async()=>{element.paused=false;}),
    load:vi.fn(),removeAttribute:vi.fn(),
    addEventListener:vi.fn((name:string,fn:()=>void)=>{const handlers=listeners.get(name)||new Set();handlers.add(fn);listeners.set(name,handlers);}),
    removeEventListener:vi.fn((name:string,fn:()=>void)=>listeners.get(name)?.delete(fn)),
    requestVideoFrameCallback:vi.fn((fn:()=>void)=>{if(options.holdFrame)frame=fn;else queueMicrotask(fn);return 1;}),cancelVideoFrameCallback:vi.fn()};
  const request=vi.fn(async(route:string,options?:any)=>route==='/media/session'
    ?{id:'local-tail',phase:'complete',duration:50.166666,videoCodec:options.body?.acceptHevc?'hevc':'h264',url:'/fixture/index.m3u8'}:{});
  const loader=new HlsDeckLoader([element as unknown as HTMLVideoElement],{request} as unknown as NativeBridge,vi.fn(),undefined,()=>false,()=>3);
  const target={seriesId:'12345678',episode:191,quality:'1080p',start:0};
  const abort=new AbortController();let outcome='pending';
  const promise=loader.prepare(0,target,abort.signal,true,options.handoff);
  void promise.then(()=>{outcome='ready';},()=>{outcome='failed';});
  const engine=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(1);return (Hls as any).instances[0];});
  engine.levels=[{details:{live:false,fragments:[{sn:0},{sn:1},{sn:2}]}}];
  engine.emit(Hls.Events.MANIFEST_PARSED);
  await vi.advanceTimersByTimeAsync(0);
  return {engine,element,request,loader,target,outcome:()=>outcome,decodeFrame:()=>{const fn=frame;frame=undefined;fn?.();},setEnd:(value:number)=>{end=value;},emit:(name:string)=>{for(const fn of listeners.get(name)||[])fn();},
    close:async()=>{abort.abort();await promise.then(deck=>deck.release(),()=>{});}};
}

it('final VOD fragment with a 67ms audio/video tail difference must finish warm preparation',async()=>{
  const f=await warm();
  try{
    f.setEnd(50.1);f.engine.emit(Hls.Events.FRAG_BUFFERED,{frag:{type:'main',sn:2}});
    await vi.advanceTimersByTimeAsync(0);
    expect(f.outcome()).toBe('ready');
  }finally{await f.close();}
});

it.each([1,2])('restores EOS after a late append of VOD fragment %i reopens the completed stream',async sn=>{
  const f=await warm(true);
  const append=(sn:number)=>f.engine.emit(Hls.Events.FRAG_BUFFERED,{frag:{type:'main',sn}});
  try{
    f.setEnd(50.06);append(2);
    await vi.advanceTimersByTimeAsync(0);
    expect(f.outcome()).toBe('ready');
    expect(f.engine.trigger).toHaveBeenCalledWith(Hls.Events.BUFFER_EOS,{type:null});
    append(2); // EOS queued but not yet applied by the MediaSource
    f.engine.bufferedToEnd=true;f.engine.emit(Hls.Events.BUFFERED_TO_END);
    append(2);
    expect(f.engine.trigger).toHaveBeenCalledTimes(1);
    f.engine.bufferedToEnd=false;
    f.engine.emit(Hls.Events.LEVEL_UPDATED);
    expect(f.engine.trigger).toHaveBeenCalledTimes(1);
    append(sn);append(sn);
    expect(f.engine.trigger).toHaveBeenCalledTimes(2);
    expect(f.element.play).toHaveBeenCalledTimes(1);
  }finally{await f.close();}
});

it('never re-seals a missing tail, discontinuous buffer, growing playlist or released decoder',async()=>{
  const f=await warm();
  const append=()=>f.engine.emit(Hls.Events.FRAG_BUFFERED,{frag:{type:'main',sn:2}});
  try{
    f.setEnd(50.1);append();await vi.advanceTimersByTimeAsync(0);
    f.engine.emit(Hls.Events.BUFFERED_TO_END);
    f.setEnd(47);append();
    f.setEnd(50.1);f.element.buffered.start=()=>49;append();
    f.element.buffered.start=()=>0;f.engine.levels[0].details.live=true;append();
    f.engine.levels[0].details.live=false;
    expect(f.engine.trigger).toHaveBeenCalledTimes(1);
  }finally{await f.close();}
  append();expect(f.engine.trigger).toHaveBeenCalledTimes(1);
});

it('a requested warm slot hands off its decoded prefix when the tail later fails',async()=>{
  const handoff={promoted:false},f=await warm(false,{handoff});
  try{
    expect(f.outcome()).toBe('pending');
    handoff.promoted=true;f.loader.promote(0,f.target);
    await vi.advanceTimersByTimeAsync(0);
    expect(f.outcome()).toBe('pending');
    f.engine.emit(Hls.Events.ERROR,{fatal:true,type:Hls.ErrorTypes.NETWORK_ERROR,details:'fragLoadError'});
    await vi.advanceTimersByTimeAsync(0);
    expect(f.outcome()).toBe('ready');
  }finally{await f.close();}
});

it('a promoted warm slot still cannot finish before its first decoded frame',async()=>{
  const handoff={promoted:false},f=await warm(false,{handoff,holdFrame:true});
  try{
    handoff.promoted=true;f.loader.promote(0,f.target);
    await vi.advanceTimersByTimeAsync(0);
    expect(f.outcome()).toBe('pending');
    f.decodeFrame();await vi.advanceTimersByTimeAsync(0);
    expect(f.outcome()).toBe('pending');
    f.engine.emit(Hls.Events.ERROR,{fatal:true,type:Hls.ErrorTypes.NETWORK_ERROR,details:'fragLoadError'});
    await vi.advanceTimersByTimeAsync(0);
    expect(f.outcome()).toBe('ready');
  }finally{await f.close();}
});

it('a handoff promoted before preparation starts still waits for the tail unless loading fails',async()=>{
  const f=await warm(false,{handoff:{promoted:true}});
  try{
    expect(f.outcome()).toBe('pending');
    f.engine.emit(Hls.Events.ERROR,{fatal:true,type:Hls.ErrorTypes.NETWORK_ERROR,details:'fragLoadError'});
    await vi.advanceTimersByTimeAsync(0);
    expect(f.outcome()).toBe('ready');
  }finally{await f.close();}
});

it('an already decoded HEVC frame must not time out while the rest of its warm buffer loads',async()=>{
  const f=await warm(true);
  try{
    f.engine.emit(Hls.Events.FRAG_BUFFERED,{frag:{type:'main',sn:0}});
    await vi.advanceTimersByTimeAsync(12001);
    expect((Hls as any).instances).toHaveLength(1);
    expect(f.outcome()).toBe('pending');
  }finally{await f.close();}
});

it('a missing final segment cannot be accepted just because its timestamp is near the tail',async()=>{
  const f=await warm();
  try{
    f.setEnd(50.1);f.engine.emit(Hls.Events.FRAG_BUFFERED,{frag:{type:'main',sn:1}});
    await vi.advanceTimersByTimeAsync(0);expect(f.outcome()).toBe('pending');
  }finally{await f.close();}
});

it.each(['durationchange','bufferedEnd'])('endOfStream settles after %s without another fragment event or priming play',async(event)=>{
  const f=await warm();
  try{
    f.element.duration=51;f.setEnd(50.1);
    f.engine.emit(Hls.Events.FRAG_BUFFERED,{frag:{type:'main',sn:2}});
    await vi.advanceTimersByTimeAsync(0);expect(f.outcome()).toBe('pending');
    const plays=f.element.play.mock.calls.length;
    f.element.duration=50.099999;
    if(event==='durationchange')f.emit(event);else f.engine.emit(Hls.Events.BUFFERED_TO_END);
    await vi.advanceTimersByTimeAsync(0);
    expect(f.outcome()).toBe('ready');expect(f.element.play).toHaveBeenCalledTimes(plays);
  }finally{await f.close();}
});
