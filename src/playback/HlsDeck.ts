/**
 * 红果桌面 HLS 解码槽：首帧、整集预热、进度恢复与故障分级。
 * 参考 hls.js 的 FRAG_BUFFERED / BUFFERED_TO_END 契约、SeamlessSwitcher 与 PlaybackTrace。
 * 流程：申请媒体会话 → 按最新定位预解码 → VOD 封尾及迟到补片复核 → 检查可播区间、按预算换槽或重连 → 回收。
 * 由 Player 注入 video、NativeBridge、可选诊断与播放意图回调；依赖 hls.js 和浏览器媒体 API。
 */
import Hls, { type ErrorData } from 'hls.js';
import type { MediaSession, NativeBridge } from '../../shared/contracts';
import type { PlaybackTarget, PreparationHandoff, PreparedDeck } from './SeamlessSwitcher';
import {episodeDuration} from './timeline';
import {hardwareHevc} from './capabilities';
import {mediaPreload} from './MediaPreload';
import {MediaSessionLease,MediaSessionRecoveryError,MediaSessionTaskError,MediaSessionNeedsRecoveryError} from './MediaSessionLease';
import {PlaybackCheckpoint} from './PlaybackCheckpoint';
import {playbackBufferConfig} from './BufferBudget';
import {PlaybackRecovery} from './PlaybackRecovery';
import {MediaReconnectCoordinator} from './MediaReconnectCoordinator';
import {PlaybackTrace} from './PlaybackTrace';
import {MediaSyncGuard} from './MediaSyncGuard';
import {isRetryableMediaRequestError} from '../../shared/media-request';
import type {PlaybackTraceAction,PlaybackTraceReason} from '../../shared/playback-diagnostics';

export interface VideoDeck extends PreparedDeck {
  video: HTMLVideoElement; hls: Hls | null; sessionId: string; duration: number; sealed: boolean;
  readPosition():number;
  watchStart():void;
  suspendPlayback():void;
  resumePlayback(position:number):void;
}
const aborted = () => new DOMException('Cancelled', 'AbortError');
// Buffered HEVC with no compositor frame is a decode stall; try H.264 before the general timeout.
const HEVC_FRAME_TIMEOUT_MS = 12000;
const HEVC_FRAME_TIMEOUT_CODE = 'hevc-first-frame-timeout';

// HLS also reports recoverable buffer adjustments via ERROR. Keep original
// messages, URLs and request objects out of the closed diagnostic schema.
function hlsReason(data: ErrorData, mediaError?: number): PlaybackTraceReason {
  switch (data.details) {
    case 'manifestLoadError': case 'manifestLoadTimeOut':
    case 'levelLoadError': case 'levelLoadTimeOut': return 'manifest-load';
    case 'fragLoadError': case 'fragLoadTimeOut': return 'frag-load';
    case 'bufferStalledError': case 'bufferNudgeOnStall':
    case 'bufferAppendNoProgress': return 'no-progress';
  }
  if (data.type === Hls.ErrorTypes.NETWORK_ERROR) return data.response?.code ? 'http-error' : 'network-failed';
  if (data.type === Hls.ErrorTypes.MEDIA_ERROR) return mediaError === 3 ? 'decode-error' : 'pipeline-failed';
  return 'unknown';
}

/** A detached decoder slot. No account writes and no audible background playback. */
export class HlsDeckLoader {
  private decks = new Map<number, VideoDeck>();
  private handoffs = new Map<number,{target:PlaybackTarget;promote:()=>void}>();
  private generation=0;
  private lastFlushed=0;
  private rebuilds:number[]=[];
  constructor(private videos: HTMLVideoElement[], private bridge: NativeBridge,
              private onFatal: (deck: VideoDeck, message: string) => void,
              private onPreparing:(target:PlaybackTarget,message:string)=>void=()=>{},
              private playbackIntent:(deck:VideoDeck)=>boolean|undefined=()=>undefined,
              private playbackRate:()=>number=()=>1,private trace?:PlaybackTrace,
              private onBufferUpdate:(deck:VideoDeck,capacityLimited?:boolean)=>void=()=>{},
              private onDeckRebuild:(deck:VideoDeck)=>boolean=()=>false) {}
  private flushTrace() {
    if (!this.trace) return;
    this.lastFlushed = performance.now();
    void this.trace.flush().catch(() => {});
  }
  private claimRebuild() {
    const now=performance.now();
    this.rebuilds=this.rebuilds.filter(at=>now-at<300000);
    if(this.rebuilds.length>=2)return false;
    this.rebuilds.push(now);return true;
  }
  private sameTarget(a:PlaybackTarget,b:PlaybackTarget){
    return a.seriesId===b.seriesId&&a.episode===b.episode&&a.quality===b.quality
      &&!!a.compatible===!!b.compatible&&Math.abs(a.start-b.start)<.1;
  }
  promote(index:number,target:PlaybackTarget){
    const handoff=this.handoffs.get(index);
    if(handoff&&this.sameTarget(handoff.target,target))handoff.promote();
  }
  async prepare(index: number, target: PlaybackTarget, signal: AbortSignal, prewarm=false, preparation?:PreparationHandoff): Promise<VideoDeck> {
    if (signal.aborted) throw aborted();
    const video = this.videos[index];
    const jobGeneration=++this.generation;let leaseGeneration=0;
    const record=(action:PlaybackTraceAction,reason:PlaybackTraceReason='none')=>this.trace?.record({
      stage:'deck',action,reason,deckSlot:index,episode:target.episode,jobGeneration,leaseGeneration,prewarm,
      currentTime:video.currentTime,duration:video.duration,paused:video.paused,ended:video.ended,readyState:video.readyState,playbackRate:video.playbackRate,
    });
    record('prepare','initial');
    const previous = this.decks.get(index); if (previous) await previous.release();
    let handoffPromoted=false;
    const handoffController=prewarm?{target,promote:()=>{handoffPromoted=true;}}:undefined;
    if(handoffController)this.handoffs.set(index,handoffController);
    const handoffRequested=()=>prewarm&&(handoffPromoted||!!preparation?.promoted);
    let sessionId = '', engine: Hls | null = null, released = false, settled = false,acceptHevc=false,usingHevc=false,leaseTimer:ReturnType<typeof setInterval>|undefined,recoveryTimer:ReturnType<typeof setInterval>|undefined;
    let lease:MediaSessionLease|null=null,reconnectPlayback:(session:MediaSession,position:number)=>void=()=>{},applyReplacement:(session:MediaSession,position:number)=>void=()=>{},requestReconnect:(position:number,message?:string,reason?:PlaybackTraceReason,trace?:boolean)=>void=()=>{};
    let restoreListener:(()=>void)|undefined,reconnecting=false,reconnectPosition=0,reconnectHealthySince:number|null=null;
    const recovery=new PlaybackRecovery();
    // A committed deck is retired by release(), not by aborting its original prepare signal.
    const retired = new AbortController();
    let recoveryCoordinator:MediaReconnectCoordinator<MediaSession>;
    const syncGuard=new MediaSyncGuard();
    let healthFrame=0,healthyFrameSince:number|null=null,healthyFrameStart=0,lastDecodedTime:number|null=null,lastDecodedAt:number|null=null;
    let tracedFrameTime: number | null = null, tracedProgress = false;
    let decoderRecovery: 'idle' | 'recovering' | 'failed' = 'idle';
    let decoderGeneration = 0;
    const traceFrame = (time?: number) => {
      if (!this.trace || tracedProgress || typeof time !== 'number' || !Number.isFinite(time)) return;
      const previous = tracedFrameTime;
      tracedFrameTime = time;
      if (previous !== null) {
        if (video.paused || video.seeking || video.ended || time <= previous) return;
        tracedProgress = true;
      }
      this.trace.record({stage:'decoder',action:tracedProgress?'progress':'ready',deckSlot:index,
        episode:target.episode,jobGeneration,leaseGeneration,prewarm,decodedTime:time,currentTime:video.currentTime,
        readyState:video.readyState,paused:video.paused,seeking:video.seeking,playbackRate:video.playbackRate});
      this.flushTrace();
    };
    const resetDecodedHealth=()=>{
      decoderGeneration++;
      if(healthFrame&&video.cancelVideoFrameCallback)video.cancelVideoFrameCallback(healthFrame);
      tracedFrameTime = null; tracedProgress = false;
      healthFrame=0;healthyFrameSince=null;lastDecodedTime=null;lastDecodedAt=null;
      syncGuard.reset();
    };
    const checkpoint=new PlaybackCheckpoint(video,target.start);
    const suspendPlayback=()=>{record('suspend','window-hidden');recovery.reset();engine?.stopLoad();video.pause();};
    const resumePlayback=(position:number)=>{
      if(released||!Number.isFinite(position))return;
      record('resume','window-restored');
      recovery.reset();recovery.rebase(performance.now(),Math.max(0,position));
      engine?.startLoad(Math.max(0,position));
    };
    const rememberPosition=()=>{checkpoint.capture();recoveryCoordinator?.observeIntent();};
    const positionEvents=['timeupdate','seeking','seeked','playing','pause'];
    for(const event of positionEvents)video.addEventListener(event,rememberPosition);
    video.pause(); video.muted = true; video.volume = 0; video.style.visibility = 'visible';
    const deck: VideoDeck = { index, target, video, hls: null, sessionId: '', duration:episodeDuration(0,target.duration),sealed:false,
      readPosition:()=>checkpoint.read(),watchStart:()=>recovery.watchStart(),suspendPlayback,resumePlayback,release: () => {
      if (released) return; released = true; retired.abort();clearInterval(leaseTimer);clearInterval(recoveryTimer);engine?.destroy();
      record('release','released');
      resetDecodedHealth();
      if(handoffController&&this.handoffs.get(index)===handoffController)this.handoffs.delete(index);
      if(restoreListener)video.removeEventListener('canplay',restoreListener);
      for(const event of positionEvents)video.removeEventListener(event,rememberPosition);
      if (this.decks.get(index) === deck) { this.decks.delete(index); video.pause(); video.removeAttribute('src'); video.load(); }
      lease?.release();
    } };
    this.decks.set(index, deck);
    recoveryCoordinator=new MediaReconnectCoordinator(AbortSignal.any([signal, retired.signal]),
      ()=>!released&&(typeof navigator==='undefined'||navigator.onLine!==false)&&(!settled||this.playbackIntent(deck)!==false),
      (attempt)=>{this.trace?.record({stage:'recovery',action:'retry',reason:'network-failed',deckSlot:index,episode:target.episode,jobGeneration,leaseGeneration,attempt});this.onPreparing(target,'播放连接暂时中断，等待网络恢复后自动重连');},undefined,60000,()=>lease?.cancelReconnect());
    const notifyFatal=(message:string,reason:PlaybackTraceReason='terminal')=>{record('fatal',reason);if(!released)this.onFatal(deck,message);};
    const fatalLease=(message:string,reason:PlaybackTraceReason='terminal')=>{clearInterval(leaseTimer);leaseTimer=undefined;clearInterval(recoveryTimer);recoveryTimer=undefined;notifyFatal(message,reason);};
    // HLS can report another fatal error synchronously from recoverMediaError.
    // The watchdog and the HLS callback share the same attempt, not two loops.
    const failDecoder=(fail:()=>void)=>{
      if(released||signal.aborted||decoderRecovery==='failed')return;
      decoderRecovery='failed';
      fail();
    };
    const recoverDecoder=(fail:()=>void)=>{
      if(released||signal.aborted||decoderRecovery==='failed')return;
      if(decoderRecovery==='idle'&&engine){
        decoderRecovery='recovering';
        resetDecodedHealth();
        record('recover','pipeline-failed');
        try {engine.recoverMediaError();return;} catch { /* same terminal path as a repeated fatal */ }
      }
      failDecoder(fail);
    };
    const abort = () => { void deck.release(); }; signal.addEventListener('abort', abort, { once: true });
    try {
      this.onPreparing(target,'正在连接片源');
      acceptHevc = !target.compatible && await hardwareHevc();
      if (signal.aborted || released) throw aborted();
      lease=new MediaSessionLease(this.bridge,{seriesId:target.seriesId,episode:target.episode,quality:target.quality,start:target.start,...(acceptHevc?{acceptHevc:true}:{})},signal);
      let session:MediaSession;
      try{session=await lease.open(mediaPreload(this.bridge).claim(target)??undefined);}
      catch(error){
        if(signal.aborted||released)throw aborted();
        if(!(error instanceof MediaSessionRecoveryError)&&!isRetryableMediaRequestError(error))throw error;
        this.onPreparing(target,'正在等待片源连接恢复，稍后自动重试');
        // Startup shares the existing cancellable, foreground-bounded recovery policy.
        session=await recoveryCoordinator.run(()=>lease!.reconnect(target.start));
      }
      usingHevc=acceptHevc&&session.videoCodec?.toLowerCase()==='hevc';
      sessionId = session.id; deck.sessionId = session.id;
      leaseGeneration++;record('ready');
      if (signal.aborted || released) throw aborted();
      leaseTimer=setInterval(()=>{
        if(released||!lease)return;
        const position=checkpoint.read();
        void lease.read(position).then(current=>{
          if(!released)applyReplacement(current,position);
        }).catch(error=>{
          if(released||!(error instanceof Error))return;
          if(error instanceof MediaSessionRecoveryError||error instanceof MediaSessionNeedsRecoveryError)requestReconnect(position);
          else if(error instanceof MediaSessionTaskError||error.message==='播放连接已失效，请重试当前集')fatalLease(error.message);
        });
      },60000);
      if (signal.aborted) throw aborted();
      if (session.phase === 'error' || session.phase === 'cancelled') throw new Error(session.error || '视频准备失败');
      deck.duration=episodeDuration(session.duration,target.duration);
      this.onPreparing(target,'正在打开画面');
      await new Promise<void>((resolve, reject) => {
        let priming = false, frameDecoded=false, frameId = 0,lastBufferedFragment=-1,mainFragmentBuffered=false;
        let sealedFragment=-1, eosPending=false;
        let hevcFrameTimeout:ReturnType<typeof setTimeout>|undefined;
        const resetPriming = () => {
          if (frameId && video.cancelVideoFrameCallback) video.cancelVideoFrameCallback(frameId);
          if (hevcFrameTimeout) clearTimeout(hevcFrameTimeout);
          frameId = 0; hevcFrameTimeout = undefined;
          priming = frameDecoded = mainFragmentBuffered = false;
        };
        const restorePosition=(position:number)=>{
          const resume=this.playbackIntent(deck)??!video.paused;
          if(restoreListener)video.removeEventListener('canplay',restoreListener);
          restoreListener=()=>{
            restoreListener=undefined;
            if(released||signal.aborted)return;
            const rate=this.playbackRate();
            if(Number.isFinite(rate)&&rate>0){video.defaultPlaybackRate=rate;video.playbackRate=rate;}
            if(Number.isFinite(video.duration)&&video.duration>=position&&Math.abs(video.currentTime-position)>.1)video.currentTime=position;
            if(this.playbackIntent(deck)??resume)void video.play().catch(()=>{});else video.pause();
          };
          video.addEventListener('canplay',restoreListener,{once:true});
        };
        reconnectPlayback=(replacement,position)=>{
          if(released||signal.aborted)return;
          // Before presentation, ready() owns positioning and muted priming.
          // A replacement must prove its own first frame, even in a warm slot.
          if (settled) restorePosition(position); else resetPriming();
          usingHevc=acceptHevc&&replacement.videoCodec?.toLowerCase()==='hevc';
          lastBufferedFragment=sealedFragment=-1;eosPending=false;deck.sealed=false;
          if(engine){engine.config.startPosition=position;engine.loadSource(replacement.url);engine.startLoad(position);}
          else video.src=replacement.url;
        };
        applyReplacement=(replacement,position)=>{
          if(released||signal.aborted||replacement.id===deck.sessionId)return;
          // A seek or buffered playback may have advanced (or rewound) the old
          // element while reconnect was pending. Read it before loadSource resets it.
          const latest = checkpoint.read();
          if (settled && Number.isFinite(latest)) position = latest;
          sessionId=replacement.id;deck.sessionId=replacement.id;
          leaseGeneration++;record('replace','session-replaced');
          resetDecodedHealth();
          reconnecting=true;reconnectPosition=position;reconnectHealthySince=null;
          recovery.reset();
          recovery.rebase(performance.now(),position);
          reconnectPlayback(replacement,position);
        };
        requestReconnect=(position,message='播放连接暂时中断，正在重新连接',reason='network-failed',trace=true)=>{
          if(released||signal.aborted||recoveryCoordinator.recovering||!lease)return;
          reconnecting=true;reconnectPosition=position;reconnectHealthySince=null;
          recovery.rebase(performance.now(),position);
          this.onPreparing(target,message);
          if(trace)record('reconnect',reason);
          void recoveryCoordinator.run(()=>lease!.reconnect(checkpoint.read())).then(replacement=>{
            if(released||signal.aborted)return;
            if(replacement.id===deck.sessionId){reconnecting=false;return;}
            applyReplacement(replacement,position);
          }).catch(error=>{
            reconnecting=false;
            if(released||signal.aborted)return;
            const message=error instanceof Error?error.message:'播放连接暂时不可用，请重试当前集';
            if(!settled)finish(new Error(message));else fatalLease(message);
          });
        };
        const finishStream=(appended=false)=>{
          if(!engine||released||signal.aborted||eosPending)return;
          const details=engine.levels[engine.currentLevel]?.details;
          if(details?.live!==false)return;
          const finalSn=details.fragments.at(-1)?.sn;
          if(typeof finalSn!=='number'||lastBufferedFragment<0)return;
          if(deck.sealed){
            // A late retry (even of the penultimate fragment) can reopen MSE
            // after endOfStream. Only restore a confirmed, still complete VOD.
            const ranges=video.buffered,tail=ranges.length-1;
            if(!appended||engine.bufferedToEnd||sealedFragment!==finalSn||tail<0||
              !Number.isFinite(video.duration)||video.duration<=video.currentTime||
              ranges.start(tail)>video.currentTime+.05||ranges.end(tail)<video.duration-.4)return;
          }else if(lastBufferedFragment!==finalSn)return;
          sealedFragment=finalSn;eosPending=true;deck.sealed=true;
          engine.trigger(Hls.Events.BUFFER_EOS,{type:null});
          record('seal');
        };
        const timeout = setTimeout(() => finish(new Error(frameDecoded?'视频缓冲未完成，请重试':'视频解码超时，请重试')), 120000);
        const cleanup = () => {
          clearTimeout(timeout); signal.removeEventListener('abort', stop);
          if(preparation?.onSeek===retarget)delete preparation.onSeek;
          resetPriming();
          for (const name of ['loadeddata', 'loadedmetadata', 'durationchange', 'canplay', 'seeked', 'progress']) video.removeEventListener(name, ready);
        };
        const finish = (error?: Error) => { if (settled) return; settled = true; cleanup(); video.pause(); error ? reject(error) : resolve(); };
        // A warm decoder is the next episode, not a thumbnail probe. Do not
        // hand it to the switcher until the VOD tail is buffered in full.
        const prewarmBufferSeconds=prewarm&&Number.isFinite(deck.duration)&&deck.duration>0
          ?Math.max(0,deck.duration-target.start):0;
        const hasPrewarmBuffer=()=>{
          if(!prewarm)return true;
          const position=Math.max(0,video.currentTime);
          for(let i=0;i<video.buffered.length;i++){
            const end=video.buffered.end(i);
            // A complete VOD range is the only acceptable hand-off. This also
            // covers a short episode whose final playlist event arrives after
            // the browser reports the complete buffered range.
            // Priming advances currentTime slightly. The requested end stays
            // anchored to target.start, otherwise every decoded frame moves the
            // full-episode threshold past the actual tail. A sealed final VOD
            // fragment also tolerates the same A/V sample skew as PlaybackEnd.
            const fullTail=Number.isFinite(video.duration)&&video.duration>position
              &&end>=video.duration-(deck.sealed ? .4 : .05);
            if(video.buffered.start(i)<=position+.05&&(end-target.start>=prewarmBufferSeconds||fullTail))return true;
          }
          return false;
        };
        const finishWhenReady=()=>{if(frameDecoded&&hasPrewarmBuffer())finish();};
        const watchHevcFrame=()=>{
          if(!usingHevc||!mainFragmentBuffered||frameDecoded||settled||hevcFrameTimeout)return;
          hevcFrameTimeout=setTimeout(()=>finish(Object.assign(new Error('视频解码超时，请重试'),{code:HEVC_FRAME_TIMEOUT_CODE})),HEVC_FRAME_TIMEOUT_MS);
        };
        const stop = () => finish(aborted());
        signal.addEventListener('abort', stop, { once: true });
        // A priming play rejection/frame can arrive after presentation or slot
        // reuse. Only the unfinished preparation still owns permission to pause.
        const ownsPriming=()=>!settled&&!released&&!signal.aborted&&this.decks.get(index)===deck;
        const decoded=()=>{if(!ownsPriming())return;frameDecoded=true;if(hevcFrameTimeout){clearTimeout(hevcFrameTimeout);hevcFrameTimeout=undefined;}video.pause();finishWhenReady();};
        const ready = () => {
          const complete=engine?.levels[engine.currentLevel]?.details?.live===false;
          deck.duration=episodeDuration(deck.duration,target.duration,video.duration,complete);
          // endOfStream can shorten duration to the final appended samples after
          // FRAG_BUFFERED. Recheck without requesting or pausing another frame.
          if(ownsPriming()&&frameDecoded){finishWhenReady();return;}
          if (!ownsPriming() || priming || video.seeking || video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA || !video.videoWidth) return;
          if (target.start > .1) {
            if (!Number.isFinite(video.duration) || !complete && video.duration < target.start + .1) return;
            const start = Math.min(target.start, Math.max(0, video.duration - .2));
            if (Math.abs(video.currentTime - start) > .1) { video.currentTime = start; return; }
          }
          priming = true;
          const generation = decoderGeneration;
          const fallback = () => {
            if (generation !== decoderGeneration || !ownsPriming()) return;
            if (video.readyState >= HTMLMediaElement.HAVE_CURRENT_DATA) decoded(); else priming = false;
          };
          if (video.requestVideoFrameCallback) frameId = video.requestVideoFrameCallback((_now, metadata) => {
            if (generation !== decoderGeneration || !ownsPriming()) return;
            traceFrame(metadata?.mediaTime);
            decoded();
          });
          else requestAnimationFrame(fallback);
          void video.play().catch(fallback);
        };
        const retarget=()=>{
          if(!ownsPriming())return;
          // Invalidate late frame callbacks and rejected play() promises before
          // pausing. An old seek may itself be blocked waiting for a segment.
          resetDecodedHealth();
          if(frameId)video.cancelVideoFrameCallback?.(frameId);
          frameId=0;priming=frameDecoded=false;
          video.pause();
          if(video.readyState>=HTMLMediaElement.HAVE_METADATA&&Number.isFinite(video.duration)){
            const start=Math.min(target.start,Math.max(0,video.duration-.2));
            if(Math.abs(video.currentTime-start)>.01){video.currentTime=start;return;}
          }
          ready();
        };
        if(preparation&&!prewarm)preparation.onSeek=retarget;
        for (const name of ['loadeddata', 'loadedmetadata', 'durationchange', 'canplay', 'seeked', 'progress']) video.addEventListener(name, ready);
        if (Hls.isSupported()) {
          engine = new Hls({ enableWorker: true, ...playbackBufferConfig(this.playbackRate(),true,false,{duration:deck.duration,position:target.start,wholeEpisode:prewarm}),
            startPosition:0,lowLatencyMode:false,liveSyncDuration:86400,liveMaxLatencyDuration:Infinity,maxLiveSyncPlaybackRate:1,
            manifestLoadingMaxRetry: 8, fragLoadingMaxRetry: 8, manifestLoadingRetryDelay: 800, fragLoadingRetryDelay: 800 });
          deck.hls = engine;
          this.onBufferUpdate(deck);
          engine.on(Hls.Events.MANIFEST_PARSED, ready); engine.on(Hls.Events.LEVEL_UPDATED,()=>{ready();if(!released)this.onBufferUpdate(deck);finishStream();finishWhenReady();});
          engine.on(Hls.Events.BUFFERED_TO_END,()=>{if(!released){eosPending=false;ready();}});
          engine.on(Hls.Events.FRAG_BUFFERED,(_event,data)=>{
            if(released||data.frag.type!=='main')return;
            mainFragmentBuffered=true;
            lastBufferedFragment=typeof data.frag.sn==='number'?data.frag.sn:-1;
            watchHevcFrame();finishStream(true);finishWhenReady();
          });
          engine.on(Hls.Events.ERROR, (_event, data) => {
            if(released||signal.aborted||decoderRecovery==='failed')return;
            if(data.details===Hls.ErrorDetails.BUFFER_FULL_ERROR)this.onBufferUpdate(deck,true);
            this.trace?.record({stage:'hls',action:data.fatal?'error':'warning',fatal:!!data.fatal,reason:hlsReason(data,video.error?.code),
              deckSlot:index,episode:target.episode,jobGeneration,leaseGeneration,httpStatus:data.response?.code,
              currentTime:video.currentTime,duration:video.duration,sealed:deck.sealed,readyState:video.readyState,
              prewarm,mediaErrorCode:video.error?.code,networkState:video.networkState,paused:video.paused,seeking:video.seeking});
            if (!data.fatal) return;
            if(data.type===Hls.ErrorTypes.NETWORK_ERROR&&lease){
              // Keep the previous picture while a healthy warm slot is still
              // filling. If its tail fails after it became the requested
              // episode, hand over the decoded prefix now and let the normal
              // playback recovery path replace the source in the background.
              if(!settled&&frameDecoded&&handoffRequested()){
                recoveryCoordinator.markHealthy();
                finish();
                return;
              }
              const position=checkpoint.read();
              requestReconnect(position);return;
            }
            if (data.type === Hls.ErrorTypes.MEDIA_ERROR && usingHevc) {
              target.compatible = true;
              if (!settled) finish(new Error('显卡解码暂不可用，正在切换兼容播放'));
              else notifyFatal('显卡解码暂不可用，正在切换兼容播放','decode-error');
            }
            else if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
              if(!settled)resetPriming();
              recoverDecoder(()=>{
                const message='视频解码未能恢复，请重试当前集';
                if(!settled)finish(new Error(message));else fatalLease(message,'pipeline-failed');
              });
            }
            else if (!settled) finish(new Error('网络或片源中断，请重试'));
            else notifyFatal('网络或片源中断，重试可从当前进度继续','network-failed');
          });
          engine.attachMedia(video); engine.loadSource(session.url);
        } else if (video.canPlayType('application/vnd.apple.mpegurl')) video.src = session.url;
        else finish(new Error('当前设备不支持视频播放'));
      });
      if (signal.aborted) throw aborted();
      recoveryTimer=setInterval(()=>{
        if(released||signal.aborted)return;
        const enabled=this.playbackIntent(deck)===true;
        const bufferedAheadAt=(position:number)=>{
          for(let i=0;i<video.buffered.length;i++){
            if(video.buffered.start(i)<=position+.05&&video.buffered.end(i)>position)return video.buffered.end(i)-position;
          }
          return 0;
        };
        if(enabled&&!healthFrame&&video.requestVideoFrameCallback){
          const observedDecoder=decoderGeneration;
          healthFrame=video.requestVideoFrameCallback((_now,metadata)=>{
            if(observedDecoder!==decoderGeneration)return;
            healthFrame=0;
            if(released||!this.playbackIntent(deck)||recoveryCoordinator.recovering)return;
            traceFrame(metadata?.mediaTime);
            const time=metadata?.mediaTime??video.currentTime,now=performance.now();
            syncGuard.observeFrame({now,currentTime:video.currentTime,mediaTime:time,enabled:true,paused:video.paused,
              ended:video.ended,seeking:video.seeking,readyState:video.readyState,
              bufferedAhead:bufferedAheadAt(video.currentTime),rate:video.playbackRate});
            const continuous=lastDecodedAt!==null&&now-lastDecodedAt<=750;
            lastDecodedAt=now;
            if(continuous&&!video.paused&&!video.ended&&!video.seeking&&lastDecodedTime!==null&&time>lastDecodedTime+.000001){
              if(healthyFrameSince===null){healthyFrameSince=now;healthyFrameStart=time;}
              if(now-healthyFrameSince>=1000&&time-healthyFrameStart>=.5){
                if(decoderRecovery==='recovering'){decoderRecovery='idle';record('recovered','healthy');}
                recoveryCoordinator.markHealthy();
              }
            }else healthyFrameSince=null;
            lastDecodedTime=time;
          });
        }
        const position=checkpoint.read();
        const bufferedAhead=bufferedAheadAt(position);
        // The sealed final samples belong to PlaybackEnd's short completion check.
        this.trace?.sample({stage:'decoder',action:'sample',deckSlot:index,episode:target.episode,jobGeneration,leaseGeneration,
          currentTime:position,duration:video.duration,bufferedAhead,readyState:video.readyState,paused:video.paused,ended:video.ended,
          seeking:video.seeking,sealed:deck.sealed,active:enabled,playbackRate:video.playbackRate,sourceDuration:deck.duration,
          bufferedEnd:video.buffered.length?video.buffered.end(video.buffered.length-1):0,decodedTime:lastDecodedTime??undefined,
          decodedFrameAgeMs:lastDecodedAt===null?undefined:performance.now()-lastDecodedAt,volume:video.volume,muted:video.muted,
          transportPending:recoveryCoordinator.recovering,reconnecting});
        if(this.trace&&performance.now()-this.lastFlushed>=15000)this.flushTrace();
        const atTail=deck.sealed&&Number.isFinite(video.duration)&&video.duration-position<=.35;
        // Transport/preparation recovery has its own bounded budget. The 18s decoder
        // watchdog must not terminate an in-flight source preparation or its backoff.
        if(recoveryCoordinator.recovering){syncGuard.reset();return;}
        const action=recovery.inspect({time:position,now:performance.now(),enabled:enabled&&(!atTail||video.paused),
          paused:video.paused,ended:video.ended,seeking:video.seeking,bufferedAhead:video.readyState>=2?bufferedAhead:0});
        if(action==='failed'){notifyFatal('播放停滞，自动恢复未成功，请重试当前集','no-progress');return;}
        if(action==='rebuild'){
          // A play() promise can stay pending even when seeking shows frames.
          // Share the drift guard's cross-deck limit; normal recovery remains
          // available when the owner cannot replace this decoder.
          if(!atTail&&!reconnecting&&decoderRecovery==='idle'&&video.readyState>=2&&this.claimRebuild()){
            record('recover','no-progress');
            this.onDeckRebuild(deck);
          }
          return;
        }
        if(!action&&enabled&&!atTail&&!reconnecting){
          const sync=syncGuard.inspect({now:performance.now(),currentTime:position,enabled,paused:video.paused,
            ended:video.ended,seeking:video.seeking,readyState:video.readyState,bufferedAhead,rate:video.playbackRate});
          if(sync==='soft-seek'){
            const end=Number.isFinite(video.duration)?video.duration:deck.duration;
            const destination=Math.min(position+.03,Math.max(0,end-.1));
            if(Math.abs(destination-position)>.001)video.currentTime=destination;
            this.trace?.record({stage:'decoder',action:'seek',reason:'none',deckSlot:index,episode:target.episode,
              jobGeneration,leaseGeneration,currentTime:position,playbackRate:video.playbackRate});
            return;
          }
          if(sync==='reload'&&lease){
            if(!this.claimRebuild())return;
            // A decoder-slot swap gives the element a fresh media pipeline, like
            // leaving and reopening the player, without losing the position.
            record('reconnect','pipeline-failed');
            this.onPreparing(target,'正在恢复音画同步');
            if(this.onDeckRebuild(deck))return;
            requestReconnect(position,'正在恢复音画同步','pipeline-failed',false);return;
          }
        }
        if(reconnecting){
          if(action==='resume')void video.play().catch(()=>{});
          if(!video.paused&&position>=reconnectPosition+.5){
            reconnectHealthySince??=performance.now();
            if(performance.now()-reconnectHealthySince>=1000)reconnecting=false;
          }else reconnectHealthySince=null;
          if(action==='reconnect'&&bufferedAhead<=.5)requestReconnect(position);
          return;
        }
        if(!action)return;
        if(action==='resume'){void video.play().catch(()=>{});return;}
        this.onPreparing(target,'播放暂时中断，正在恢复');
        if(action==='recover'){
          if(usingHevc&&bufferedAhead>.5){target.compatible=true;notifyFatal('显卡解码暂不可用，正在切换兼容播放','decode-error');return;}
          if(engine){
            if(bufferedAhead>.5){
              if(restoreListener)video.removeEventListener('canplay',restoreListener);
              restoreListener=()=>{restoreListener=undefined;if(!released&&!signal.aborted&&(this.playbackIntent(deck)??false))void video.play().catch(()=>{});};
              video.addEventListener('canplay',restoreListener,{once:true});
              recoverDecoder(()=>fatalLease('视频解码未能恢复，请重试当前集','pipeline-failed'));
              if(decoderRecovery==='failed')return;
            }else engine.startLoad(position);
          }
          if(!video.error)void video.play().catch(()=>{});
          return;
        }
        if(action==='reconnect'&&lease){
          requestReconnect(position);
        }
      },250);
      signal.removeEventListener('abort', abort);
      return deck;
    } catch (error) {
      record(error instanceof Error&&error.name==='AbortError'?'cancel':'failed-before-ready',error instanceof Error&&error.name==='AbortError'?'aborted':'source-failed');
      signal.removeEventListener('abort', abort); void deck.release();
      if(handoffController&&this.handoffs.get(index)===handoffController)this.handoffs.delete(index);
      const hevcFrameStalled=usingHevc&&error instanceof Error&&(error as Error&{code?:string}).code===HEVC_FRAME_TIMEOUT_CODE;
      if(hevcFrameStalled&&!signal.aborted)target.compatible=true;
      if (!signal.aborted && (hevcFrameStalled || target.compatible && (error as Error).message === '显卡解码暂不可用，正在切换兼容播放')) return this.prepare(index,target,signal,prewarm,preparation);
      if(error instanceof Error&&error.name!=='AbortError'){
        const readable=error.message.replace(/^Error invoking remote method (?:'[^'\r\n]+'|"[^"\r\n]+"): (?:Error: )?/, '');
        if(readable!==error.message)throw new Error(readable);
      }
      throw error;
    }
  }
}
