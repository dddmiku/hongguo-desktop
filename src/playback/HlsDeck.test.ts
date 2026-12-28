/**
 * 红果桌面 HLS 解码槽、首帧诊断与重连回归。
 * 参考 HlsDeckLoader、PlaybackTrace 和 hls.js 的事件约定。
 * 流程：本地模拟媒体会话与 HLS 事件 → 推进及撤销首帧/假时钟 → 核对改定位、恢复位置和释放行为。
 * 依赖 Vitest；在仓库根运行 npm test -- src/playback/HlsDeck.test.ts，无需账号或网络。
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
vi.mock('hls.js', () => {
  class FakeHls {
    static Events = { MANIFEST_PARSED: 'manifestParsed', LEVEL_UPDATED: 'levelUpdated', FRAG_BUFFERED: 'fragBuffered', ERROR: 'error' };
    static ErrorTypes = { NETWORK_ERROR: 'networkError', MEDIA_ERROR: 'mediaError' };
    static ErrorDetails = { BUFFER_FULL_ERROR: 'bufferFullError' };
    static instances: FakeHls[] = [];
    static isSupported = vi.fn(() => true);
    config: Record<string, unknown> = {};
    levels: unknown[] = [];
    currentLevel = 0;
    private handlers = new Map<string, ((event: string, data?: any) => void)[]>();
    constructor(config: Record<string, unknown> = {}) { this.config = config; FakeHls.instances.push(this); }
    on(event: string, handler: (event: string, data?: any) => void) { this.handlers.set(event, [...(this.handlers.get(event) ?? []), handler]); }
    emit(event: string, data?: any) { for (const handler of this.handlers.get(event) ?? []) handler(event, data); }
    attachMedia() {}
    loadSource() {}
    startLoad = vi.fn();
    stopLoad = vi.fn();
    destroy() {}
    trigger() {}
  }
  return { default: FakeHls };
});
vi.mock('./capabilities', () => ({ hardwareHevc: vi.fn(async () => false) }));
import Hls from 'hls.js';
import type { MediaSession, NativeBridge } from '../../shared/contracts';
import { hardwareHevc } from './capabilities';
import { HlsDeckLoader } from './HlsDeck';
import type { VideoDeck } from './HlsDeck';
import { PlaybackTrace } from './PlaybackTrace';

afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.mocked(hardwareHevc).mockReset().mockResolvedValue(false); (Hls as any).instances = []; });

describe('playlist buffer updates after preparation', () => {
  it('settled EVENT updates keep notifying with generated edges and final duration without reprime', async () => {
    vi.useFakeTimers();
    vi.stubGlobal('HTMLMediaElement', { HAVE_METADATA: 1, HAVE_CURRENT_DATA: 2 });
    const element = {
      readyState: 2, videoWidth: 1920, duration: 30, currentTime: 4, paused: true, ended: false,
      buffered: { length: 1, start: () => 0, end: () => 30 }, style: { visibility: '' }, muted: false, volume: 1,
      pause: vi.fn(() => { element.paused = true; }),
      play: vi.fn(async () => { element.paused = false; }),
      load: vi.fn(), removeAttribute: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(),
      requestVideoFrameCallback: vi.fn((callback: () => void) => { queueMicrotask(callback); return 1; }),
      cancelVideoFrameCallback: vi.fn(),
    };
    const request = vi.fn(async (_route: string, options?: { method?: string }) => options?.method === 'POST'
      ? { id: 'growing-buffer-session', phase: 'ready', url: '/media/growing-buffer.m3u8', videoCodec: 'h264' }
      : {});
    const updates: { duration: number; edge: number }[] = [];
    const onBufferUpdate = vi.fn((deck: VideoDeck) => {
      updates.push({ duration: deck.duration, edge: (deck.hls as any).latestLevelDetails?.edge ?? 0 });
    });
    const loader = new HlsDeckLoader([element as unknown as HTMLVideoElement], { request } as unknown as NativeBridge,
      vi.fn(), undefined, () => false, () => 3, undefined, onBufferUpdate);
    const abort = new AbortController();
    const preparing = loader.prepare(0, { seriesId: '12345678', episode: 1, quality: '1080p', start: 0, compatible: true }, abort.signal);
    let deck: VideoDeck | undefined;
    try {
      const engine = await vi.waitFor(() => { expect((Hls as any).instances).toHaveLength(1); return (Hls as any).instances[0]; });
      // The initial notification has no playlist yet; it must remain safe before
      // the active owner can apply its playback or paused buffering policy.
      expect(updates).toEqual([{ duration: 0, edge: 0 }]);
      const details = { live: true, edge: 30, targetduration: 2, fragments: [{ sn: 0 }] };
      engine.levels = [{ details }];
      engine.latestLevelDetails = details;
      engine.emit((Hls as any).Events.MANIFEST_PARSED);
      deck = await preparing;
      expect(deck.duration).toBe(0);
      element.play.mockClear(); element.pause.mockClear();
      updates.length = 0;

      details.edge = 90; element.duration = 90;
      engine.emit((Hls as any).Events.LEVEL_UPDATED);
      expect(updates).toEqual([{ duration: 0, edge: 90 }]);
      details.edge = 163; details.live = false; element.duration = 163;
      engine.emit((Hls as any).Events.LEVEL_UPDATED);
      expect(updates).toEqual([{ duration: 0, edge: 90 }, { duration: 163, edge: 163 }]);
      expect(element.play).not.toHaveBeenCalled();
      expect(element.pause).not.toHaveBeenCalled();

      deck.release();
      onBufferUpdate.mockClear();
      // Keep the mock emitter alive to exercise a queued event after destruction.
      engine.emit((Hls as any).Events.LEVEL_UPDATED);
      expect(onBufferUpdate).not.toHaveBeenCalled();
    } finally {
      deck?.release();
      abort.abort();
      await preparing.catch(() => {});
    }
  });

  it('only explicit buffer-full errors report a capacity limit, including before presentation', async () => {
    vi.useFakeTimers();
    const video = {
      readyState: 0, videoWidth: 0, duration: NaN, currentTime: 0, paused: true, ended: false,
      style: { visibility: '' }, muted: false, volume: 1,
      pause: vi.fn(), play: vi.fn(async () => {}), load: vi.fn(), removeAttribute: vi.fn(),
      addEventListener: vi.fn(), removeEventListener: vi.fn(),
    } as unknown as HTMLVideoElement;
    const request = vi.fn(async (_route: string, options?: { method?: string }) => options?.method === 'POST'
      ? { id: 'quota-before-present', phase: 'ready', url: '/media/quota-before-present.m3u8', duration: 163, videoCodec: 'h264' }
      : {});
    const fatal = vi.fn();
    const observations: { capacityLimited: boolean; ceiling: number }[] = [];
    const onBufferUpdate = vi.fn((deck: VideoDeck, capacityLimited = false) => {
      observations.push({ capacityLimited, ceiling: deck.hls!.config.maxMaxBufferLength });
    });
    const loader = new HlsDeckLoader([video], { request } as unknown as NativeBridge,
      fatal, undefined, () => false, () => 3, undefined, onBufferUpdate);
    const abort = new AbortController();
    const preparing = loader.prepare(0, { seriesId: '12345678', episode: 2, quality: '1080p', start: 0, compatible: true }, abort.signal)
      .then(deck => { deck.release(); return 'ready'; }, error => error.name);
    try {
      const engine = await vi.waitFor(() => { expect((Hls as any).instances).toHaveLength(1); return (Hls as any).instances[0]; });
      expect(observations).toEqual([{ capacityLimited: false, ceiling: 18 }]);
      onBufferUpdate.mockClear(); observations.length = 0;

      engine.emit(Hls.Events.ERROR, { fatal: false, type: Hls.ErrorTypes.MEDIA_ERROR, details: 'bufferAppendError' });
      engine.emit(Hls.Events.ERROR, { fatal: false, type: Hls.ErrorTypes.NETWORK_ERROR, details: 'fragLoadError' });
      expect(onBufferUpdate).not.toHaveBeenCalled();

      // The real stream controller runs before application error listeners and
      // has already lowered this config value when BUFFER_FULL_ERROR is observed.
      engine.config.maxMaxBufferLength = 6;
      engine.emit(Hls.Events.ERROR, { fatal: false, type: Hls.ErrorTypes.MEDIA_ERROR, details: Hls.ErrorDetails.BUFFER_FULL_ERROR });
      expect(observations).toEqual([{ capacityLimited: true, ceiling: 6 }]);
      expect(fatal).not.toHaveBeenCalled();

      abort.abort();
      expect(await preparing).toBe('AbortError');
      onBufferUpdate.mockClear();
      engine.emit(Hls.Events.ERROR, { fatal: false, type: Hls.ErrorTypes.MEDIA_ERROR, details: Hls.ErrorDetails.BUFFER_FULL_ERROR });
      expect(onBufferUpdate).not.toHaveBeenCalled();
    } finally {
      abort.abort();
      await preparing;
    }
  });
});

describe('priming callbacks after playback ownership changes', () => {
  function fixture(frameApi = true) {
    vi.useFakeTimers();
    vi.stubGlobal('HTMLMediaElement', { HAVE_METADATA: 1, HAVE_CURRENT_DATA: 2 });
    let rejectPriming!: (error: Error) => void;
    const primingPlay = new Promise<void>((_resolve, reject) => { rejectPriming = reject; });
    const frames: (() => void)[] = [];
    const paints: FrameRequestCallback[] = [];
    vi.stubGlobal('requestAnimationFrame', vi.fn((callback: FrameRequestCallback) => { paints.push(callback); return paints.length; }));
    vi.stubGlobal('cancelAnimationFrame', vi.fn());
    let plays = 0, sessions = 0;
    const element = {
      readyState: 2, videoWidth: 640, duration: 30, currentTime: 0,
      paused: true, ended: false, playbackRate: 1,
      buffered: { length: 1, start: () => 0, end: () => 30 },
      style: { visibility: '' }, muted: false, volume: 1,
      pause: vi.fn(() => { element.paused = true; }),
      play: vi.fn(() => { element.paused = false; return ++plays === 1 ? primingPlay : Promise.resolve(); }),
      load: vi.fn(), removeAttribute: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(),
      ...(frameApi ? {
        requestVideoFrameCallback: vi.fn((callback: () => void) => { frames.push(callback); return frames.length; }),
        cancelVideoFrameCallback: vi.fn(),
      } : {}),
    };
    const video = element as unknown as HTMLVideoElement;
    const request = vi.fn(async (_route: string, options?: { method?: string }) => options?.method === 'POST'
      ? { id: `callback-${++sessions}`, phase: 'complete', url: `/media/callback-${sessions}.m3u8`, duration: 30, videoCodec: 'h264' }
      : {});
    const loader = new HlsDeckLoader([video], { request } as unknown as NativeBridge, vi.fn());
    const target = (episode: number) => ({ seriesId: '12345678', episode, quality: '1080p', start: 0, compatible: true });
    const prime = async (engineIndex: number) => {
      await vi.waitFor(() => expect((Hls as any).instances).toHaveLength(engineIndex + 1));
      (Hls as any).instances[engineIndex].emit((Hls as any).Events.MANIFEST_PARSED);
    };
    return { element, video, loader, target, frames, paints, prime, rejectPriming };
  }

  it.each([true, false])('首帧前换流不能借用旧流的回调或 play 拒绝提交新槽，rVFC=%s', async frameApi => {
    const f = fixture(frameApi), abort = new AbortController();
    let deck: VideoDeck | undefined;
    const preparing = f.loader.prepare(0, f.target(1), abort.signal).then(result => { deck = result; });
    try {
      await f.prime(0);
      const engine = (Hls as any).instances[0];
      const load = vi.spyOn(engine, 'loadSource');
      engine.emit(Hls.Events.ERROR, { fatal: true, type: Hls.ErrorTypes.NETWORK_ERROR });
      await vi.advanceTimersByTimeAsync(0);
      expect(load).toHaveBeenCalledWith('/media/callback-2.m3u8');
      f.element.pause.mockClear();
      f.rejectPriming(new DOMException('Previous source was replaced', 'AbortError'));
      if (frameApi) f.frames[0](); else f.paints[0](performance.now());
      await vi.advanceTimersByTimeAsync(0);
      expect(deck).toBeUndefined();
      expect(f.element.pause).not.toHaveBeenCalled();
      await f.prime(0);
      expect(frameApi ? f.frames : f.paints).toHaveLength(2);
      if (frameApi) f.frames[1](); else f.paints[1](performance.now());
      await preparing;
      expect(deck?.sessionId).toBe('callback-2');
    } finally {
      deck?.release(); abort.abort(); await preparing.catch(() => {});
    }
  });

  it('a delayed priming play rejection cannot pause the deck after its first frame was presented', async () => {
    const f = fixture(), abort = new AbortController();
    const preparing = f.loader.prepare(0, f.target(1), abort.signal);
    let deck;
    try {
      await f.prime(0);
      f.frames[0]();
      deck = await preparing;
      // The caller presents the prepared deck and resumes the same media element.
      await deck.video.play();
      f.element.pause.mockClear();
      f.rejectPriming(new DOMException('Priming play was interrupted', 'AbortError'));
      await Promise.resolve();
      await Promise.resolve();
      expect(f.element.pause).not.toHaveBeenCalled();
      expect(f.element.paused).toBe(false);
    } finally {
      deck?.release();
      abort.abort();
      await preparing.catch(() => {});
    }
  });

  it('a cancelled preparation cannot pause the replacement reusing its video slot when old play rejects', async () => {
    const f = fixture(), firstAbort = new AbortController(), secondAbort = new AbortController();
    const first = f.loader.prepare(0, f.target(1), firstAbort.signal).then(
      () => 'ready', error => error.name,
    );
    let replacement;
    try {
      await f.prime(0);
      firstAbort.abort();
      expect(await first).toBe('AbortError');
      const next = f.loader.prepare(0, f.target(2), secondAbort.signal);
      await f.prime(1);
      f.frames[1]();
      replacement = await next;
      await replacement.video.play();
      f.element.pause.mockClear();
      f.rejectPriming(new DOMException('Released media load interrupted play', 'AbortError'));
      await Promise.resolve();
      await Promise.resolve();
      expect(f.element.pause).not.toHaveBeenCalled();
      expect(f.element.paused).toBe(false);
      expect(replacement.target.episode).toBe(2);
    } finally {
      replacement?.release();
      firstAbort.abort();
      secondAbort.abort();
      await first;
    }
  });

  it('the animation-frame fallback cannot pause playback after the play fallback already settled preparation', async () => {
    const f = fixture(false), abort = new AbortController();
    const preparing = f.loader.prepare(0, f.target(1), abort.signal);
    let deck;
    try {
      await f.prime(0);
      expect(f.paints).toHaveLength(1);
      // With decoded data already available, the rejection fallback settles first.
      f.rejectPriming(new DOMException('Priming play was interrupted', 'AbortError'));
      deck = await preparing;
      await deck.video.play();
      f.element.pause.mockClear();
      // The previously scheduled paint still belongs to the completed priming job.
      f.paints[0](performance.now());
      expect(f.element.pause).not.toHaveBeenCalled();
      expect(f.element.paused).toBe(false);
    } finally {
      deck?.release();
      abort.abort();
      await preparing.catch(() => {});
    }
  });
});

describe('播放会话异步取消', () => {
  const startupVideo=()=>{
    let frames=0;
    vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
    return {
      readyState:2,videoWidth:1920,duration:80,currentTime:23.75,paused:false,ended:false,
      buffered:{length:0},style:{visibility:''},muted:false,volume:1,
      pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),addEventListener:vi.fn(),removeEventListener:vi.fn(),play:vi.fn(async()=>{}),
      requestVideoFrameCallback:vi.fn((callback:(...args:any[])=>void)=>{if(++frames===1)queueMicrotask(()=>callback());return frames;}),cancelVideoFrameCallback:vi.fn(),
    } as unknown as HTMLVideoElement;
  };
  const startupTarget={seriesId:'12345678',episode:175,quality:'1080p',start:23.75,compatible:true};
  const busy=()=>({ok:false,error:{kind:'http',code:'MEDIA_BUSY',message:'上一任务正在结束，请稍后重试',status:429,retryable:true}});
  it('first POST throttled while a cancelled job finishes recovers without a retry click',async()=>{
    vi.useFakeTimers();vi.stubGlobal('performance',{now:()=>Date.now()});let posts=0;
    const request=vi.fn(async(_route:string,options?:{method?:string})=>{
      if(options?.method==='POST')return ++posts<=2?busy():{ok:true,data:{id:'startup-ready',phase:'complete',url:'/media/startup.m3u8',duration:80,videoCodec:'h264'}};
      return {ok:true,data:{}};
    });
    const fatal=vi.fn(),loader=new HlsDeckLoader([startupVideo()],{mediaRequestResult:request} as unknown as NativeBridge,fatal),abort=new AbortController();
    const observed=loader.prepare(0,startupTarget,abort.signal).then(deck=>({deck,error:undefined}),error=>({deck:undefined,error}));
    try{
      await vi.advanceTimersByTimeAsync(1000);expect(posts).toBe(3);expect((Hls as any).instances).toHaveLength(1);
      (Hls as any).instances[0].emit((Hls as any).Events.MANIFEST_PARSED);
      const result=await observed;expect(result.error).toBeUndefined();expect(result.deck?.sessionId).toBe('startup-ready');expect(fatal).not.toHaveBeenCalled();result.deck?.release();
    }finally{abort.abort();await observed;}
  });
  it.each([401,403,404])('first POST HTTP %s remains terminal, not a hidden retry',async status=>{
    const request=vi.fn(async()=>({ok:false,error:{kind:'http',code:'MEDIA_DENIED',message:'固定请求失败',status,retryable:false}}));
    const loader=new HlsDeckLoader([startupVideo()],{mediaRequestResult:request} as unknown as NativeBridge,vi.fn());
    await expect(loader.prepare(0,startupTarget,new AbortController().signal)).rejects.toThrow('固定请求失败');expect(request).toHaveBeenCalledOnce();expect((Hls as any).instances).toHaveLength(0);
  });
  it('malformed successful startup DTO remains terminal, not a hidden retry',async()=>{
    const request=vi.fn(async()=>({ok:true})),loader=new HlsDeckLoader([startupVideo()],{mediaRequestResult:request} as unknown as NativeBridge,vi.fn());
    await expect(loader.prepare(0,startupTarget,new AbortController().signal)).rejects.toThrow('媒体服务返回格式异常');expect(request).toHaveBeenCalledOnce();expect((Hls as any).instances).toHaveLength(0);
  });
  it('initial throttling has a bounded budget and leaves no retries running after failure',async()=>{
    vi.useFakeTimers();vi.stubGlobal('performance',{now:()=>Date.now()});let posts=0;
    const request=vi.fn(async(_route:string,options?:{method?:string})=>{if(options?.method==='POST')posts++;return busy();});
    const loader=new HlsDeckLoader([startupVideo()],{mediaRequestResult:request} as unknown as NativeBridge,vi.fn()),abort=new AbortController(),timers=vi.getTimerCount();
    const observed=loader.prepare(0,startupTarget,abort.signal).then(()=>undefined,error=>error);
    try{
      await vi.advanceTimersByTimeAsync(65000);expect((await observed).message).toBe('播放连接暂时不可用，请重试当前集');
      expect(posts).toBeGreaterThan(2);expect(posts).toBeLessThanOrEqual(13);const finished=posts;
      await vi.advanceTimersByTimeAsync(120000);expect(posts).toBe(finished);expect(vi.getTimerCount()).toBe(timers);
    }finally{abort.abort();await observed;}
  });
  it('leaving during initial throttling cancels its retry budget',async()=>{
    vi.useFakeTimers();let posts=0;
    const request=vi.fn(async(_route:string,options?:{method?:string})=>{if(options?.method==='POST')posts++;return busy();});
    const loader=new HlsDeckLoader([startupVideo()],{mediaRequestResult:request} as unknown as NativeBridge,vi.fn()),abort=new AbortController();
    const observed=loader.prepare(0,startupTarget,abort.signal).then(()=>undefined,error=>error);
    await vi.advanceTimersByTimeAsync(0);expect(posts).toBe(2);abort.abort();expect((await observed).name).toBe('AbortError');
    const cancelled=posts;await vi.advanceTimersByTimeAsync(120000);expect(posts).toBe(cancelled);
  });
  it.each(['fatal-network','silent-empty-buffer'])('ready replacement without decoded health remains recoverable: %s',async(kind)=>{
    vi.useFakeTimers();
    let frameRequests=0,posts=0;
    const video={
      readyState:2,videoWidth:1920,duration:80,currentTime:23.75,paused:false,ended:false,
      buffered:{length:0},style:{visibility:''},muted:false,volume:1,
      pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),addEventListener:vi.fn(),removeEventListener:vi.fn(),
      play:vi.fn(async()=>{}),requestVideoFrameCallback:vi.fn((callback:(...args:any[])=>void)=>{
        if(++frameRequests===1)queueMicrotask(()=>callback());return frameRequests;
      }),cancelVideoFrameCallback:vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
    const request=vi.fn(async(_route:string,options?:{method?:string})=>options?.method==='POST'
      ?{id:'unhealthy-'+(++posts),phase:'complete',url:'/media/unhealthy-'+posts+'.m3u8',duration:80,videoCodec:'h264'}:{});
    const fatal=vi.fn(),loader=new HlsDeckLoader([video],{request} as unknown as NativeBridge,fatal,undefined,()=>true);
    const preparing=loader.prepare(0,{seriesId:'12345678',episode:126,quality:'1080p',start:23.75,compatible:true},new AbortController().signal);
    const engine=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(1);return (Hls as any).instances[0];});
    engine.emit((Hls as any).Events.MANIFEST_PARSED);const deck=await preparing;
    try{
      engine.emit((Hls as any).Events.ERROR,{fatal:true,type:(Hls as any).ErrorTypes.NETWORK_ERROR});
      await vi.advanceTimersByTimeAsync(0);expect(posts).toBe(2);expect(deck.sessionId).toBe('unhealthy-2');
      if(kind==='fatal-network'){
        engine.emit((Hls as any).Events.ERROR,{fatal:true,type:(Hls as any).ErrorTypes.NETWORK_ERROR});
        await vi.advanceTimersByTimeAsync(999);expect(posts).toBe(2);
        await vi.advanceTimersByTimeAsync(1);
      }else await vi.advanceTimersByTimeAsync(11500);
      expect(posts).toBe(3);expect(deck.sessionId).toBe('unhealthy-3');expect(fatal).not.toHaveBeenCalled();
    }finally{deck.release();}
  });
  it('窗口隐藏恢复会清空旧的停滞预算并重新启动 HLS',async()=>{
    vi.useFakeTimers();
    const listeners=new Map<string,Set<(...args:any[])=>void>>();
    const video={
      readyState:2,videoWidth:1920,duration:80,currentTime:23.75,paused:false,ended:false,
      buffered:{length:0},style:{visibility:''},muted:false,volume:1,
      pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),
      addEventListener:vi.fn((name:string,callback:(...args:any[])=>void)=>{const set=listeners.get(name)||new Set();set.add(callback);listeners.set(name,set);}),
      removeEventListener:vi.fn((name:string,callback:(...args:any[])=>void)=>listeners.get(name)?.delete(callback)),
      play:vi.fn(async()=>{}),requestVideoFrameCallback:vi.fn((callback:(...args:any[])=>void)=>{queueMicrotask(()=>callback());return 1;}),
      cancelVideoFrameCallback:vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
    const request=vi.fn(async(path:string)=>path==='/media/session'
      ?{id:'visibility-session',phase:'complete',url:'/media/visibility.m3u8',duration:80,videoCodec:'h264'}
      :{});
    const loader=new HlsDeckLoader([video],{request} as unknown as NativeBridge,vi.fn(),undefined,()=>true);
    const preparing=loader.prepare(0,{seriesId:'12345678',episode:54,quality:'1080p',start:23.75,compatible:true},new AbortController().signal);
    const engine=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(1);return (Hls as any).instances[0];});
    engine.emit((Hls as any).Events.MANIFEST_PARSED);
    const deck=await preparing;
    try{
      await vi.advanceTimersByTimeAsync(5500);
      expect(engine.startLoad).toHaveBeenCalledOnce();
      deck.suspendPlayback();expect(engine.stopLoad).toHaveBeenCalledOnce();
      deck.resumePlayback(23.75);expect(engine.startLoad).toHaveBeenCalledTimes(2);
      await vi.advanceTimersByTimeAsync(5500);
      expect(engine.startLoad).toHaveBeenCalledTimes(3);
    }finally{deck.release();}
  });
  it('自动切集预热必须缓存整集才交付解码槽',async()=>{
    vi.useFakeTimers();
    const listeners=new Map<string,Set<(...args:any[])=>void>>();let bufferedEnd=0;
    const video={
      readyState:2,videoWidth:1920,duration:80,currentTime:0,paused:false,ended:false,
      buffered:{get length(){return bufferedEnd>0?1:0;},start:()=>0,end:()=>bufferedEnd},style:{visibility:''},muted:false,volume:1,
      pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),
      addEventListener:vi.fn((name:string,callback:(...args:any[])=>void)=>{const set=listeners.get(name)||new Set();set.add(callback);listeners.set(name,set);}),
      removeEventListener:vi.fn((name:string,callback:(...args:any[])=>void)=>listeners.get(name)?.delete(callback)),
      play:vi.fn(async()=>{}),requestVideoFrameCallback:vi.fn((callback:(...args:any[])=>void)=>{queueMicrotask(()=>callback());return 1;}),
      cancelVideoFrameCallback:vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
    const request=vi.fn(async(path:string)=>path==='/media/session'
      ?{id:'prewarm-session',phase:'complete',url:'/media/prewarm.m3u8',duration:80,videoCodec:'h264'}
      :{});
    const loader=new HlsDeckLoader([video],{request} as unknown as NativeBridge,vi.fn(),undefined,()=>true,()=>3);
    let settled=false;
    const preparing=loader.prepare(0,{seriesId:'12345678',episode:55,quality:'1080p',start:0,compatible:true},new AbortController().signal,true)
      .then(deck=>{settled=true;return deck;});
    const engine=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(1);return (Hls as any).instances[0];});
    engine.emit((Hls as any).Events.MANIFEST_PARSED);
    await vi.waitFor(()=>expect(video.pause).toHaveBeenCalledTimes(2));
    expect(settled).toBe(false);
    bufferedEnd=2;engine.emit((Hls as any).Events.FRAG_BUFFERED,{frag:{type:'main',sn:0}});
    await Promise.resolve();expect(settled).toBe(false);
    bufferedEnd=8.5;engine.emit((Hls as any).Events.FRAG_BUFFERED,{frag:{type:'main',sn:1}});
    await Promise.resolve();expect(settled).toBe(false);
    bufferedEnd=9.5;engine.emit((Hls as any).Events.FRAG_BUFFERED,{frag:{type:'main',sn:2}});
    await Promise.resolve();expect(settled).toBe(false);
    bufferedEnd=80;engine.emit((Hls as any).Events.FRAG_BUFFERED,{frag:{type:'main',sn:39}});
    const deck=await preparing;expect(settled).toBe(true);deck.release();
  });
  it('三倍速短集只有最终 VOD 尾段完整缓存后才能按整集交付预热槽',async()=>{
    vi.useFakeTimers();
    let bufferedEnd=2;
    const video={
      readyState:2,videoWidth:1920,duration:6,currentTime:0,paused:true,ended:false,
      buffered:{length:1,start:()=>0,end:()=>bufferedEnd},style:{visibility:''},muted:false,volume:1,
      pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),addEventListener:vi.fn(),removeEventListener:vi.fn(),
      play:vi.fn(async()=>{}),requestVideoFrameCallback:vi.fn((callback:(...args:any[])=>void)=>{queueMicrotask(()=>callback());return 1;}),
      cancelVideoFrameCallback:vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
    const request=vi.fn(async(path:string)=>path==='/media/session'
      ?{id:'short-prewarm-session',phase:'complete',url:'/media/short.m3u8',duration:6,videoCodec:'h264'}
      :{});
    const loader=new HlsDeckLoader([video],{request} as unknown as NativeBridge,vi.fn(),undefined,()=>true,()=>3);
    const abort=new AbortController();let settled=false;
    const preparing=loader.prepare(0,{seriesId:'12345678',episode:56,quality:'1080p',start:0,compatible:true},abort.signal,true);
    const observed=preparing.then(()=>{settled=true;},()=>{});
    try{
      const engine=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(1);return (Hls as any).instances[0];});
      engine.levels=[{details:{live:true,fragments:[{sn:0},{sn:1},{sn:2}]}}];
      engine.emit((Hls as any).Events.MANIFEST_PARSED);
      await vi.waitFor(()=>expect(video.pause).toHaveBeenCalledTimes(2));
      engine.emit((Hls as any).Events.FRAG_BUFFERED,{frag:{type:'main',sn:0}});
      await Promise.resolve();expect(settled).toBe(false);
      bufferedEnd=6;engine.emit((Hls as any).Events.FRAG_BUFFERED,{frag:{type:'main',sn:2}});
      await Promise.resolve();expect(settled).toBe(false);
      engine.levels[0].details.live=false;engine.emit((Hls as any).Events.LEVEL_UPDATED);
      await Promise.resolve();await Promise.resolve();
      expect(settled).toBe(true);
      const deck=await preparing;expect(deck.sealed).toBe(true);deck.release();
    }finally{abort.abort();await observed;}
  });
  it('预热遇到 HEVC 解码失败切兼容后仍等待三倍速缓冲门槛',async()=>{
    vi.useFakeTimers();vi.mocked(hardwareHevc).mockResolvedValue(true);
    let bufferedEnd=2;
    const video={
      readyState:2,videoWidth:1920,duration:80,currentTime:0,paused:true,ended:false,
      buffered:{length:1,start:()=>0,end:()=>bufferedEnd},style:{visibility:''},muted:false,volume:1,
      pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),addEventListener:vi.fn(),removeEventListener:vi.fn(),
      play:vi.fn(async()=>{}),requestVideoFrameCallback:vi.fn((callback:(...args:any[])=>void)=>{queueMicrotask(()=>callback());return 1;}),
      cancelVideoFrameCallback:vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
    let posts=0;
    const request=vi.fn(async(path:string,options?:{method?:string;body?:{acceptHevc?:boolean}})=>path==='/media/session'
      ?{id:'fallback-prewarm-'+(++posts),phase:'complete',url:'/media/fallback.m3u8',duration:80,videoCodec:options?.body?.acceptHevc?'hevc':'h264'}
      :{});
    const loader=new HlsDeckLoader([video],{request} as unknown as NativeBridge,vi.fn(),undefined,()=>true,()=>3);
    const abort=new AbortController();let settled=false;
    const preparing=loader.prepare(0,{seriesId:'12345678',episode:57,quality:'1080p',start:0},abort.signal,true);
    const observed=preparing.then(()=>{settled=true;},()=>{});
    try{
      const first=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(1);return (Hls as any).instances[0];});
      first.emit((Hls as any).Events.ERROR,{fatal:true,type:(Hls as any).ErrorTypes.MEDIA_ERROR});
      const replacement=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(2);return (Hls as any).instances[1];});
      replacement.emit((Hls as any).Events.MANIFEST_PARSED);
      await vi.waitFor(()=>expect(video.requestVideoFrameCallback).toHaveBeenCalledOnce());
      await vi.advanceTimersByTimeAsync(0);expect(settled).toBe(false);
      bufferedEnd=9.5;replacement.emit((Hls as any).Events.FRAG_BUFFERED,{frag:{type:'main',sn:4}});
      await Promise.resolve();expect(settled).toBe(false);
      bufferedEnd=80;replacement.emit((Hls as any).Events.FRAG_BUFFERED,{frag:{type:'main',sn:39}});
      const deck=await preparing;expect(deck.target.compatible).toBe(true);deck.release();
    }finally{abort.abort();await observed;}
  });
  it('已接管的 HEVC 预热回退兼容时继续提前交接而不恢复整集门槛',async()=>{
    vi.useFakeTimers();vi.mocked(hardwareHevc).mockResolvedValue(true);
    const video={
      readyState:2,videoWidth:1920,duration:80,currentTime:0,paused:true,ended:false,
      buffered:{length:1,start:()=>0,end:()=>2},style:{visibility:''},muted:false,volume:1,
      pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),addEventListener:vi.fn(),removeEventListener:vi.fn(),
      play:vi.fn(async()=>{}),requestVideoFrameCallback:vi.fn((callback:(...args:any[])=>void)=>{queueMicrotask(()=>callback());return 1;}),
      cancelVideoFrameCallback:vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
    let posts=0;
    const request=vi.fn(async(path:string,options?:{method?:string;body?:{acceptHevc?:boolean}})=>path==='/media/session'
      ?{id:'takeover-prewarm-'+(++posts),phase:'complete',url:'/media/takeover.m3u8',duration:80,videoCodec:options?.body?.acceptHevc?'hevc':'h264'}
      :{});
    const loader=new HlsDeckLoader([video],{request} as unknown as NativeBridge,vi.fn(),undefined,()=>true,()=>3);
    const abort=new AbortController(),handoff={promoted:false};
    const target={seriesId:'12345678',episode:58,quality:'1080p',start:0};
    const preparing=loader.prepare(0,target,abort.signal,true,handoff);
    const observed=preparing.then(deck=>deck,()=>undefined);
    try{
      const first=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(1);return (Hls as any).instances[0];});
      handoff.promoted=true;loader.promote(0,target);
      first.emit((Hls as any).Events.ERROR,{fatal:true,type:(Hls as any).ErrorTypes.MEDIA_ERROR});
      const replacement=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(2);return (Hls as any).instances[1];});
      replacement.emit((Hls as any).Events.MANIFEST_PARSED);
      await vi.advanceTimersByTimeAsync(0);
      replacement.emit((Hls as any).Events.ERROR,{fatal:true,type:(Hls as any).ErrorTypes.NETWORK_ERROR,details:'fragLoadError'});
      await vi.advanceTimersByTimeAsync(0);
      const deck=await preparing;expect(deck.target.compatible).toBe(true);deck.release();
    }finally{abort.abort();await observed;}
  });
  it('后台心跳发现新取流任务失败时把线路原因显示给播放器',async()=>{
    vi.useFakeTimers();
    const listeners=new Map<string,Set<(...args:any[])=>void>>();
    const video={
      readyState:2,videoWidth:1920,duration:80,currentTime:23.75,paused:true,ended:false,
      buffered:{length:0},style:{visibility:''},muted:false,volume:1,
      pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),
      addEventListener:vi.fn((name:string,callback:(...args:any[])=>void)=>{const set=listeners.get(name)||new Set();set.add(callback);listeners.set(name,set);}),
      removeEventListener:vi.fn((name:string,callback:(...args:any[])=>void)=>listeners.get(name)?.delete(callback)),
      play:vi.fn(async()=>{}),requestVideoFrameCallback:vi.fn((callback:(...args:any[])=>void)=>{queueMicrotask(()=>callback());return 1;}),
      cancelVideoFrameCallback:vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
    const sourceFailure='各播放线路暂时连接失败，请重试当前集';let posts=0;
    const request=vi.fn(async(path:string,options?:{method?:string})=>{
      if(path==='/media/session'&&options?.method==='POST'){
        posts++;
        return posts===1
          ? {id:'first',phase:'complete',url:'/media/first.m3u8',duration:80,videoCodec:'h264'}
          : {id:'replacement',phase:'error',error:sourceFailure,url:'/media/replacement.m3u8'};
      }
      if(path==='/media/session/first'&&!options)return {id:'first',phase:'error',error:'旧任务已结束',url:'/media/first.m3u8'};
      return {};
    });
    const fatal=vi.fn();
    const loader=new HlsDeckLoader([video],{request} as unknown as NativeBridge,fatal);
    const preparing=loader.prepare(0,{seriesId:'12345678',episode:54,quality:'1080p',start:23.75,compatible:true},new AbortController().signal);
    let deck;
    try{
      await vi.waitFor(()=>expect((Hls as any).instances).toHaveLength(1));
      (Hls as any).instances[0].emit((Hls as any).Events.MANIFEST_PARSED);
      deck=await preparing;
      await vi.advanceTimersByTimeAsync(60000);
      expect(fatal).toHaveBeenCalledWith(deck,sourceFailure);
    }finally{deck?.release();}
  });
  it('续租网络故障用尽重试预算后停止续租和恢复计时器',async()=>{
    vi.useFakeTimers();
    vi.stubGlobal('performance',{now:()=>Date.now()});
    const listeners=new Map<string,Set<(...args:any[])=>void>>();
    const video={
      readyState:2,videoWidth:1920,duration:80,currentTime:23.75,paused:true,ended:false,
      buffered:{length:0},style:{visibility:''},muted:false,volume:1,
      pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),
      addEventListener:vi.fn((name:string,callback:(...args:any[])=>void)=>{const set=listeners.get(name)||new Set();set.add(callback);listeners.set(name,set);}),
      removeEventListener:vi.fn((name:string,callback:(...args:any[])=>void)=>listeners.get(name)?.delete(callback)),
      play:vi.fn(async()=>{}),requestVideoFrameCallback:vi.fn((callback:(...args:any[])=>void)=>{queueMicrotask(()=>callback());return 1;}),
      cancelVideoFrameCallback:vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement',{HAVE_METADATA:1,HAVE_CURRENT_DATA:2});
    let posts=0;
    const request=vi.fn(async(path:string,options?:{method?:string})=>{
      if(path==='/media/session'&&options?.method==='POST'){
        posts++;if(posts===1)return {id:'first',phase:'complete',url:'/media/first.m3u8',duration:80,videoCodec:'h264'};
        throw new TypeError('fetch failed');
      }
      if(path==='/media/session/first'&&!options)throw new Error('播放会话已过期，请重新连接');
      return {};
    });
    const fatal=vi.fn();
    const loader=new HlsDeckLoader([video],{request} as unknown as NativeBridge,fatal);
    const preparing=loader.prepare(0,{seriesId:'12345678',episode:54,quality:'1080p',start:23.75,compatible:true},new AbortController().signal);
    const engine=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(1);return (Hls as any).instances[0];});
    engine.emit((Hls as any).Events.MANIFEST_PARSED);
    const deck=await preparing;
    await vi.advanceTimersByTimeAsync(60000);
    await vi.advanceTimersByTimeAsync(1000);
    expect(posts).toBe(3);
    expect(fatal).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(60000);
    expect(fatal).toHaveBeenCalledWith(deck,'播放连接暂时不可用，请重试当前集');
    const exhausted=posts;expect(exhausted).toBeGreaterThan(4);expect(exhausted).toBeLessThanOrEqual(13);
    await vi.advanceTimersByTimeAsync(120000);
    expect(posts).toBe(exhausted);
    deck.release();
  });
  it('取流接口业务失败只交付可读错误，不把内部IPC前缀显示给播放器',async()=>{
    const request=vi.fn(async()=>{throw new Error("Error invoking remote method 'api:request': Error: 当前账号暂时不能播放这集");});
    const video={pause:vi.fn(),load:vi.fn(),removeAttribute:vi.fn(),addEventListener:vi.fn(),removeEventListener:vi.fn(),style:{visibility:''},muted:false,volume:1} as unknown as HTMLVideoElement;
    const loader=new HlsDeckLoader([video],{request} as unknown as NativeBridge,vi.fn());
    await expect(loader.prepare(0,{seriesId:'12345678',episode:54,quality:'1080p',start:0,compatible:true},new AbortController().signal))
      .rejects.toThrow(/^当前账号暂时不能播放这集$/);
  });
  it('POST 返回前取消时只删除一次会话，不挂载解码器或遗留续租计时器', async () => {
    vi.useFakeTimers();
    let completePost!: (session: MediaSession) => void;
    const pendingPost = new Promise<MediaSession>(resolve => { completePost = resolve; });
    const request = vi.fn((path: string) => path === '/media/session' ? pendingPost : Promise.resolve({}));
    const video = {
      pause: vi.fn(), load: vi.fn(), removeAttribute: vi.fn(), addEventListener:vi.fn(),removeEventListener:vi.fn(),
      style: { visibility: '' }, muted: false, volume: 1,
    } as unknown as HTMLVideoElement;
    const supported = vi.spyOn(Hls, 'isSupported');
    const fatal = vi.fn();
    const loader = new HlsDeckLoader([video], { request } as unknown as NativeBridge, fatal);
    const abort = new AbortController();
    const timersBefore = vi.getTimerCount();
    const preparing = loader.prepare(0, {
      seriesId: '12345678', episode: 2, quality: '1080p', start: 143.5,
    }, abort.signal);
    const cancelled = expect(preparing).rejects.toMatchObject({ name: 'AbortError' });

    await Promise.resolve();
    expect(request).toHaveBeenCalledOnce();
    abort.abort();
    expect(video.removeAttribute).toHaveBeenCalledWith('src');
    expect(video.load).toHaveBeenCalledOnce();
    completePost({ id: 'cancelled-session', phase: 'ready', url: '/media/cancelled.m3u8' });
    await cancelled;

    expect(request.mock.calls).toEqual([
      ['/media/session', { method: 'POST', body: {
        seriesId: '12345678', episode: 2, quality: '1080p', start: 143.5,
      } }],
      ['/media/session/cancelled-session', { method: 'DELETE' }],
    ]);
    expect(supported).not.toHaveBeenCalled();
    expect(fatal).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(timersBefore);
    await vi.advanceTimersByTimeAsync(180000);
    expect(request).toHaveBeenCalledTimes(2);
    expect(vi.getTimerCount()).toBe(timersBefore);
  });

  it('HEVC 已缓冲但没有解出首帧时自动重试兼容片源', async () => {
    vi.useFakeTimers();
    vi.mocked(hardwareHevc).mockResolvedValue(true);
    const listeners = new Map<string, Set<(...args: any[]) => void>>();
    let frameRequests = 0;
    const video = {
      readyState: 2, videoWidth: 1920, duration: 36, currentTime: 0, paused: true, ended: false,
      buffered: { length: 0 }, style: { visibility: '' }, muted: false, volume: 1,
      pause: vi.fn(), load: vi.fn(), removeAttribute: vi.fn(),
      addEventListener: vi.fn((name: string, callback: (...args: any[]) => void) => { const set = listeners.get(name) ?? new Set(); set.add(callback); listeners.set(name, set); }),
      removeEventListener: vi.fn((name: string, callback: (...args: any[]) => void) => listeners.get(name)?.delete(callback)),
      play: vi.fn(async () => {}),
      requestVideoFrameCallback: vi.fn((callback: (...args: any[]) => void) => { frameRequests++; if (frameRequests > 1) queueMicrotask(() => callback()); return frameRequests; }),
      cancelVideoFrameCallback: vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement', { HAVE_METADATA: 1, HAVE_CURRENT_DATA: 2 });
    const request = vi.fn(async (path: string, options?: { method?: string; body?: { acceptHevc?: boolean } }) => {
      if (path === '/media/session' && options?.method === 'POST') {
        const id = `session-${request.mock.calls.filter(([route, opts]) => route === '/media/session' && opts?.method === 'POST').length}`;
        return { id, phase: 'complete', url: '/media/' + id + '.m3u8', duration: 36, videoCodec: options.body?.acceptHevc ? 'hevc' : 'h264' };
      }
      return {};
    });
    const abort = new AbortController();
    const loader = new HlsDeckLoader([video], { request } as unknown as NativeBridge, vi.fn());
    const preparing = loader.prepare(0, { seriesId: '12345678', episode: 114, quality: '1080p', start: 0 }, abort.signal);
    const settled = preparing.then(deck => { deck.release(); return 'resolved'; }, () => 'rejected');
    try {
      await vi.waitFor(() => expect((Hls as any).instances).toHaveLength(1));
      (Hls as any).instances[0].emit((Hls as any).Events.MANIFEST_PARSED);
      (Hls as any).instances[0].emit((Hls as any).Events.FRAG_BUFFERED, { frag: { type: 'main', sn: 0 } });
      await vi.advanceTimersByTimeAsync(12000);
      await vi.waitFor(() => expect((Hls as any).instances).toHaveLength(2));
      (Hls as any).instances[1].emit((Hls as any).Events.MANIFEST_PARSED);
      const deck = await preparing;
      expect(deck.target.compatible).toBe(true);
      expect(request.mock.calls.filter(([route, options]) => route === '/media/session' && options?.method === 'POST').map(([, options]) => options?.body?.acceptHevc ?? false)).toEqual([true, false]);
      deck.release();
    } finally {
      abort.abort();
      await settled;
    }
  });

  it('三倍速预热槽保留至少12秒媒体缓冲且首帧后继续加载', async () => {
    const video = {
      readyState: 2, videoWidth: 1920, duration: 36, currentTime: 0, paused: true, ended: false,
      buffered: { length: 0 }, style: { visibility: '' }, muted: false, volume: 1,
      pause: vi.fn(), load: vi.fn(), removeAttribute: vi.fn(), addEventListener: vi.fn(), removeEventListener: vi.fn(),
      play: vi.fn(async () => {}), requestVideoFrameCallback: vi.fn((callback: (...args: any[]) => void) => { queueMicrotask(() => callback()); return 1; }),
      cancelVideoFrameCallback: vi.fn(),
    } as unknown as HTMLVideoElement;
    vi.stubGlobal('HTMLMediaElement', { HAVE_METADATA: 1, HAVE_CURRENT_DATA: 2 });
    const request = vi.fn(async (path: string) => path === '/media/session'
      ? { id: 'buffer-session', phase: 'complete', url: '/media/buffer.m3u8', duration: 36, videoCodec: 'h264' } as MediaSession
      : {});
    const loader = new HlsDeckLoader([video], { request } as unknown as NativeBridge, vi.fn(), undefined, undefined, () => 3);
    const preparing = loader.prepare(0, { seriesId: '12345678', episode: 115, quality: '1080p', start: 0, compatible: true }, new AbortController().signal);
    let deck;
    try {
      await vi.waitFor(() => expect((Hls as any).instances).toHaveLength(1));
      const engine = (Hls as any).instances[0];
      engine.emit((Hls as any).Events.MANIFEST_PARSED);
      deck = await preparing;
      expect(engine.config).toMatchObject({ maxBufferLength: 12, maxMaxBufferLength: 18 });
      expect(engine.stopLoad).not.toHaveBeenCalled();
    } finally {
      deck?.release();
    }
  });
});

describe('长播音画同步自愈', () => {
  function syncFixture() {
    vi.useFakeTimers();
    vi.stubGlobal('performance', { now: () => Date.now() });
    vi.stubGlobal('HTMLMediaElement', { HAVE_METADATA: 1, HAVE_CURRENT_DATA: 2 });
    const frames: ((now: number, metadata?: { mediaTime: number }) => void)[] = [];
    const listeners = new Map<string, Set<(...args: any[]) => void>>();
    const video = {
      readyState: 4, videoWidth: 1920, duration: 80, currentTime: 0, paused: true, ended: false, playbackRate: 1,
      buffered: { length: 1, start: () => 0, end: () => 80 }, style: { visibility: '' }, muted: false, volume: 1,
      pause: vi.fn(() => { video.paused = true; }),
      play: vi.fn(async () => { video.paused = false; }),
      load: vi.fn(), removeAttribute: vi.fn(),
      addEventListener: vi.fn((name: string, callback: (...args: any[]) => void) => {
        const set = listeners.get(name) ?? new Set(); set.add(callback); listeners.set(name, set);
      }),
      removeEventListener: vi.fn((name: string, callback: (...args: any[]) => void) => listeners.get(name)?.delete(callback)),
      requestVideoFrameCallback: vi.fn((callback: (now: number, metadata?: { mediaTime: number }) => void) => {
        frames.push(callback); return frames.length;
      }),
      cancelVideoFrameCallback: vi.fn(),
    } as unknown as HTMLVideoElement & { paused: boolean; currentTime: number };
    let posts = 0;
    const request = vi.fn(async (path: string, options?: { method?: string }) => {
      if (path === '/media/session' && options?.method === 'POST') {
        posts++;
        return { id: `sync-${posts}`, phase: 'complete', url: `/media/sync-${posts}.m3u8`, duration: 80, videoCodec: 'h264' };
      }
      if (path.startsWith('/media/session/') && !options) {
        return { id: `sync-${posts}`, phase: 'complete', url: `/media/sync-${posts}.m3u8`, duration: 80, videoCodec: 'h264' };
      }
      return {};
    });
    const fatal = vi.fn(), preparingMessage = vi.fn(), sink = vi.fn();
    const trace = new PlaybackTrace({ sink });
    const loader = new HlsDeckLoader([video], { request } as unknown as NativeBridge, fatal,
      preparingMessage, () => true, () => 1, trace);
    const fire = (name: string) => listeners.get(name)?.forEach(listener => listener());
    return { video, frames, request, fatal, preparingMessage, loader, trace, sink, fire, posts: () => posts };
  }

  async function startDeck(f: ReturnType<typeof syncFixture>, abort: AbortController) {
    const preparing = f.loader.prepare(0, { seriesId: '12345678', episode: 180, quality: '1080p', start: 0, compatible: true }, abort.signal);
    const engine = await vi.waitFor(() => { expect((Hls as any).instances).toHaveLength(1); return (Hls as any).instances[0]; });
    engine.emit((Hls as any).Events.MANIFEST_PARSED);
    await vi.waitFor(() => expect(f.frames.length).toBeGreaterThan(0));
    f.frames.shift()!(0, { mediaTime: 0 });
    const deck = await preparing;
    await deck.video.play();
    f.video.currentTime = 10;
    return { deck, engine };
  }

  it.each([0,9])('同集准备中改定位到 %s 秒，旧帧不得提交，且不重开媒体会话',async position=>{
    const f=syncFixture(),abort=new AbortController();
    const target={seriesId:'12345678',episode:1,quality:'1080p',start:4,compatible:true};
    const handoff:{promoted:boolean;onSeek?:()=>void}={promoted:true};
    const preparing=f.loader.prepare(0,target,abort.signal,false,handoff);
    let settled=false;
    const result=preparing.then(deck=>{settled=true;return deck;},()=>undefined);
    try{
      const engine=await vi.waitFor(()=>{expect((Hls as any).instances).toHaveLength(1);return (Hls as any).instances[0];});
      engine.emit(Hls.Events.MANIFEST_PARSED);f.fire('seeked');
      expect(f.video.currentTime).toBe(4);
      const stale=f.frames.shift()!;
      expect(handoff.onSeek).toBeTypeOf('function');
      target.start=position;handoff.onSeek!();
      expect(f.video.currentTime).toBe(position);
      f.fire('seeked');stale(0,{mediaTime:4});
      await vi.advanceTimersByTimeAsync(0);
      expect(settled).toBe(false);expect(f.video.paused).toBe(false);
      f.frames.shift()!(0,{mediaTime:position});
      const deck=await preparing;
      expect(deck.readPosition()).toBe(position);expect(f.posts()).toBe(1);
      expect(handoff.onSeek).toBeUndefined();
    }finally{abort.abort();(await result)?.release();}
  });

  it('HLS 非致命缓冲、分片或其他事件不记成播放失败，致命事件仍上报', async () => {
    const f = syncFixture(), abort = new AbortController();
    const { deck, engine } = await startDeck(f, abort);
    try {
      f.sink.mockClear();
      f.video.currentTime = 48.603;
      engine.emit(Hls.Events.ERROR, { fatal: false, type: Hls.ErrorTypes.MEDIA_ERROR, details: 'bufferStalledError' });
      engine.emit(Hls.Events.ERROR, { fatal: false, type: Hls.ErrorTypes.NETWORK_ERROR, details: 'fragLoadError', response: { code: 503 } });
      engine.emit(Hls.Events.ERROR, { fatal: false, type: 'otherError', details: 'unrecognized' });
      expect(f.fatal).not.toHaveBeenCalled();
      expect(f.sink).not.toHaveBeenCalled();
      expect(f.trace.snapshot().events.filter(event => event.stage === 'hls')).toMatchObject([
        { action: 'warning', fatal: false, reason: 'no-progress', currentTime: 48.603, readyState: 4 },
        { action: 'warning', fatal: false, reason: 'frag-load', httpStatus: 503 },
        { action: 'warning', fatal: false, reason: 'unknown' },
      ]);
      engine.emit(Hls.Events.ERROR, { fatal: true, type: Hls.ErrorTypes.NETWORK_ERROR, details: 'manifestLoadError', response: { code: 503 } });
      expect(f.sink).toHaveBeenCalledOnce();
      expect(f.trace.snapshot().events.filter(event => event.stage === 'hls').at(-1))
        .toMatchObject({ action: 'error', fatal: true, reason: 'manifest-load', httpStatus: 503 });
    } finally { deck.release(); abort.abort(); }
  });

  it('连续致命媒体错误不会无限重置解码器，等画面持续恢复后才重置预算', async () => {
    const f = syncFixture(), abort = new AbortController();
    const { deck, engine } = await startDeck(f, abort);
    const failure = () => engine.emit(Hls.Events.ERROR, { fatal: true, type: Hls.ErrorTypes.MEDIA_ERROR });
    engine.recoverMediaError = vi.fn();
    try {
      failure();
      expect(engine.recoverMediaError).toHaveBeenCalledOnce();
      expect(f.fatal).not.toHaveBeenCalled();
      for (let n=1;n<=8;n++) {
        f.video.currentTime += .25;
        await vi.advanceTimersByTimeAsync(250);
        f.frames.shift()?.(0,{mediaTime:f.video.currentTime});
      }
      failure();
      expect(engine.recoverMediaError).toHaveBeenCalledTimes(2);
      for(let n=0;n<24;n++)failure();
      expect(engine.recoverMediaError).toHaveBeenCalledTimes(2);
      expect(f.fatal).toHaveBeenCalledOnce();
      expect(f.posts()).toBe(1);
    } finally {deck.release();abort.abort();}
  });

  it('重置同步触发下一次错误后再抛错，也只交付一次终止事件', async () => {
    const f = syncFixture(), abort = new AbortController();
    const { deck, engine } = await startDeck(f, abort);
    const failure=()=>engine.emit(Hls.Events.ERROR, {fatal:true,type:Hls.ErrorTypes.MEDIA_ERROR});
    engine.recoverMediaError=vi.fn(()=>{failure();throw new Error('fixture decoder');});
    try {
      expect(failure).not.toThrow();
      await vi.advanceTimersByTimeAsync(90_000);
      expect(engine.recoverMediaError).toHaveBeenCalledOnce();
      expect(f.fatal).toHaveBeenCalledOnce();
      expect(f.posts()).toBe(1);
    } finally {deck.release();abort.abort();}
  });

  it('解码器同步恢复抛错时只报告一次可手动重试的故障，不向事件循环抛异常', async () => {
    const f = syncFixture(), abort = new AbortController();
    const { deck, engine } = await startDeck(f, abort);
    engine.recoverMediaError = vi.fn(() => { throw new Error('local decoder unavailable'); });
    try {
      expect(() => engine.emit(Hls.Events.ERROR, {fatal:true,type:Hls.ErrorTypes.MEDIA_ERROR})).not.toThrow();
      expect(f.fatal).toHaveBeenCalledOnce();
      expect(f.fatal.mock.calls[0][1]).not.toContain('local decoder');
    } finally {deck.release();abort.abort();}
  });

  it('首帧与真正推进分开留证，重复帧不算起播，不为后续每一帧写快照', async () => {
    const f = syncFixture(), abort = new AbortController();
    const { deck } = await startDeck(f, abort);
    const milestones = () => f.trace.snapshot().events.filter(event =>
      event.stage === 'decoder' && (event.action === 'ready' || event.action === 'progress'));
    try {
      expect(milestones()).toMatchObject([{ action: 'ready', decodedTime: 0, episode: 180 }]);
      expect(f.sink).toHaveBeenCalled();
      f.video.currentTime = 0;
      for (const time of [0, 0]) {
        await vi.advanceTimersByTimeAsync(250);
        f.frames.shift()!(0, { mediaTime: time });
      }
      expect(milestones()).toHaveLength(1);
      f.sink.mockClear();
      for (const time of [0.25, 0.5, 0.75]) {
        f.video.currentTime = time;
        await vi.advanceTimersByTimeAsync(250);
        f.frames.shift()!(0, { mediaTime: time });
      }
      expect(milestones()).toMatchObject([
        { action: 'ready', decodedTime: 0 }, { action: 'progress', decodedTime: 0.25 },
      ]);
      expect(f.sink).toHaveBeenCalledOnce();
    } finally { deck.release(); abort.abort(); }
  });

  it('离线重连中切走已提交的播放槽，释放时不能留下永久轮询', async () => {
    const f = syncFixture(), abort = new AbortController();
    const initial = vi.getTimerCount();
    const { deck, engine } = await startDeck(f, abort);
    try {
      vi.stubGlobal('navigator', { onLine: false });
      engine.emit(Hls.Events.ERROR, { fatal: true, type: Hls.ErrorTypes.NETWORK_ERROR });
      await vi.advanceTimersByTimeAsync(500);
      expect(f.posts()).toBe(1);
      // SeamlessSwitcher 只 release 已提交的旧槽，不会中止其 prepare signal。
      await deck.release();
      await vi.advanceTimersByTimeAsync(120_000);
      expect(vi.getTimerCount()).toBe(initial);
      expect(f.fatal).not.toHaveBeenCalled();
      expect(f.posts()).toBe(1);
    } finally { deck.release(); abort.abort(); }
  });

  it.each([3.5, 48.55])('重连时完成跳转到 %s 秒，新流就绪不能退回断线位置', async destination => {
    const f = syncFixture(), abort = new AbortController();
    const { deck, engine } = await startDeck(f, abort);
    let complete!: () => void;
    f.request.mockImplementationOnce(() => new Promise(resolve => {
      complete = () => resolve({ id: 'seek-replacement', phase: 'complete', url: '/media/replacement.m3u8', duration: 80, videoCodec: 'h264' });
    }));
    try {
      engine.emit(Hls.Events.ERROR, { fatal: true, type: Hls.ErrorTypes.NETWORK_ERROR });
      await vi.advanceTimersByTimeAsync(0);
      f.video.currentTime = destination;
      f.fire('seeked');
      complete();
      await vi.advanceTimersByTimeAsync(0);
      expect(deck.sessionId).toBe('seek-replacement');
      expect(engine.startLoad).toHaveBeenCalledWith(destination);
      f.video.currentTime = 0;
      f.fire('canplay');
      expect(f.video.currentTime).toBe(destination);
    } finally { deck.release(); abort.abort(); }
  });

  it('重试断点保留最后可显示位置，允许主动退回开头，不修改原始选集目标', async () => {
    const f = syncFixture(), abort = new AbortController();
    const { deck } = await startDeck(f, abort);
    try {
      f.video.pause();f.fire('pause');
      Object.assign(f.video, {readyState:0, currentTime:0});
      expect(deck.readPosition()).toBe(10);
      Object.assign(f.video, {readyState:4, currentTime:3});
      f.fire('seeked');expect(deck.readPosition()).toBe(3);
      f.video.currentTime=0;f.fire('seeked');expect(deck.readPosition()).toBe(0);
      expect(deck.target.start).toBe(0);
    } finally {deck.release();abort.abort();}
  });

  it('视频帧持续落后时只做一次轻微跳转，不中断当前会话', async () => {
    const f = syncFixture(), abort = new AbortController();
    const { deck } = await startDeck(f, abort);
    let nudged = false;
    try {
      for (let index = 0; index < 14 && !nudged; index++) {
        const before = f.video.currentTime;
        await vi.advanceTimersByTimeAsync(250);
        if (f.video.currentTime > before + 0.02) nudged = true;
        f.video.currentTime += 0.25;
        const callback = f.frames.shift();
        callback?.(0, { mediaTime: f.video.currentTime - 0.8 });
      }
      expect(nudged).toBe(true);
      expect(f.fatal).not.toHaveBeenCalled();
      expect(f.posts()).toBe(1);
    } finally {
      deck.release(); abort.abort(); await Promise.resolve();
    }
  });

  it('轻微跳转后漂移仍持续时重建当前片源并显示同步提示', async () => {
    const f = syncFixture(), abort = new AbortController();
    const { deck, engine } = await startDeck(f, abort);
    const loadSource = vi.spyOn(engine, 'loadSource');
    let nudgedAt: number | null = null, reloaded = false;
    try {
      for (let index = 0; index < 36 && !reloaded; index++) {
        const before = f.video.currentTime;
        await vi.advanceTimersByTimeAsync(250);
        if (nudgedAt === null && f.video.currentTime > before + 0.02) nudgedAt = index;
        reloaded = f.preparingMessage.mock.calls.some(([, message]) => message === '正在恢复音画同步') || f.posts() > 1;
        f.video.currentTime += 0.25;
        const callback = f.frames.shift();
        callback?.(0, { mediaTime: f.video.currentTime - 0.8 });
        await Promise.resolve();
        await Promise.resolve();
      }
      expect(nudgedAt).not.toBeNull();
      expect(reloaded).toBe(true);
      expect(f.posts()).toBe(2);
      expect(f.preparingMessage).toHaveBeenCalledWith(expect.objectContaining({ episode: 180 }), '正在恢复音画同步');
      expect(loadSource).toHaveBeenCalledWith('/media/sync-2.m3u8');
      expect(f.fatal).not.toHaveBeenCalled();
    } finally {
      deck.release(); abort.abort(); await Promise.resolve();
    }
  });

  it('重建优先交给完整解码槽切换，不重复打开同槽会话', async () => {
    const f = syncFixture(), abort = new AbortController();
    const rebuild = vi.fn(() => true);
    const loader = new HlsDeckLoader([f.video], { request: f.request } as unknown as NativeBridge,
      f.fatal, f.preparingMessage, () => true, () => 1, undefined, undefined, rebuild);
    const preparing = loader.prepare(0, { seriesId: '12345678', episode: 181, quality: '1080p', start: 0, compatible: true }, abort.signal);
    const engine = await vi.waitFor(() => { expect((Hls as any).instances).toHaveLength(1); return (Hls as any).instances[0]; });
    engine.emit((Hls as any).Events.MANIFEST_PARSED);
    await vi.waitFor(() => expect(f.frames.length).toBeGreaterThan(0));
    f.frames.shift()!(0, { mediaTime: 0 });
    const deck = await preparing;
    await deck.video.play();
    f.video.currentTime = 10;
    try {
      for (let index = 0; index < 30 && !rebuild.mock.calls.length; index++) {
        await vi.advanceTimersByTimeAsync(250);
        f.video.currentTime += 0.25;
        f.frames.shift()?.(0, { mediaTime: f.video.currentTime - 0.8 });
      }
      expect(rebuild).toHaveBeenCalledWith(deck);
      expect(f.posts()).toBe(1);
      expect(f.preparingMessage).toHaveBeenCalledWith(expect.objectContaining({ episode: 181 }), '正在恢复音画同步');
    } finally {
      deck.release(); abort.abort(); await Promise.resolve();
    }
  });
});
