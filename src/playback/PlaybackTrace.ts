/**
 * 双槽播放事件记录器，参考共享 v1 诊断契约与 Electron 最近故障槽。
 * 过滤事件 → 按槽采样 → 周期增量发送；失败另发完整有界上下文，不依赖普通刷新。
 * 调用方注入时钟和可选 IPC sink；不主动访问文件、网络或设置定时器。
 */
import {PLAYBACK_TRACE_CAPACITY,sanitizePlaybackTraceInput,type PlaybackDiagnosticEvent,type PlaybackIntentAction,type PlaybackTraceSnapshot} from '../../shared/playback-diagnostics';

export interface PlaybackTraceOptions {now?:()=>number;wallNow?:()=>number;sink?:(snapshot:PlaybackTraceSnapshot)=>void|Promise<void>;}
const failureActions=new Set(['error','failed','fatal','failed-before-ready']);
const intentActions=new Set(['manual-play','manual-pause','seek','retry']);
const defaultClock=()=>typeof performance!=='undefined'?performance.now():Date.now();
let recorderGeneration=0;

/** A fixed-size in-memory causal ledger. It has no timers, file access or retained media objects. */
export class PlaybackTrace {
  private events:PlaybackDiagnosticEvent[]=[];
  private sequence=0;
  private intentGeneration=0;
  private lastSignature='';
  // Two decoder slots plus one unscoped bucket. A global timestamp lets the
  // earlier warm-slot timer starve the currently presented slot forever.
  private sampledAt:Array<number|null>=[null,null,null];
  private elapsed=0;
  private disposed=false;
  private emitting=false;
  private pendingSnapshot:PlaybackTraceSnapshot|undefined;
  private inFlightFault:{snapshot:PlaybackTraceSnapshot;promise:Promise<boolean>}|undefined;
  private retrySnapshot:PlaybackTraceSnapshot|undefined;
  private flushedThrough=0;
  private activeBatch:PlaybackTraceSnapshot|undefined;
  private flushing?:Promise<void>;
  private flushAgain=false;
  private clock:()=>number;
  private wallClock:()=>number;
  private readonly traceGeneration:number;
  private origin:number;
  private sink:PlaybackTraceOptions['sink'];
  constructor(options:PlaybackTraceOptions={}){
    this.clock=options.now??defaultClock;this.sink=options.sink;this.origin=this.readClock();
    this.wallClock=options.wallNow??(()=>Date.now());
    this.traceGeneration=recorderGeneration=Math.min(1e9,recorderGeneration+1);
  }
  private readClock(){try{const now=this.clock();return Number.isFinite(now)?now:0;}catch{return 0;}}
  private occurrenceTime(){try{const now=this.wallClock();return Number.isFinite(now)&&now>=0?Math.min(1e13,now):0;}catch{return 0;}}
  private elapsedTime(){this.elapsed=Math.max(this.elapsed,Math.min(2592000000,Math.max(0,this.readClock()-this.origin)));return this.elapsed;}
  private static lastSequence(snapshot?:PlaybackTraceSnapshot){return snapshot?.events.at(-1)?.sequence??0;}
  private acceptFault(snapshot:PlaybackTraceSnapshot,ok:boolean){
    const through=PlaybackTrace.lastSequence(snapshot);
    if(ok){
      this.flushedThrough=Math.max(this.flushedThrough,through);
      if(this.retrySnapshot&&PlaybackTrace.lastSequence(this.retrySnapshot)<=through)this.retrySnapshot=undefined;
    }else if(!this.pendingSnapshot)this.retrySnapshot=snapshot;
  }
  private startFault(snapshot:PlaybackTraceSnapshot):Promise<boolean>{
    let settle!:(ok:boolean)=>void;
    const promise=new Promise<boolean>(resolve=>{settle=resolve;});
    this.inFlightFault={snapshot,promise};
    let finished=false;
    const finish=(ok:boolean)=>{
      if(finished)return;finished=true;
      if(this.inFlightFault?.promise===promise)this.inFlightFault=undefined;
      if(!this.disposed)this.acceptFault(snapshot,ok);
      if(this.disposed){
        this.pendingSnapshot=undefined;this.emitting=false;settle(ok);return;
      }
      if(this.pendingSnapshot){
        const next=this.pendingSnapshot;this.pendingSnapshot=undefined;
        // Keep the gate closed until one microtask starts only the latest queued fault.
        queueMicrotask(()=>{
          if(this.disposed||!this.sink||!this.emitting){this.emitting=false;return;}
          this.inFlightFault=undefined;
          void this.startFault(next);
        });
      }else this.emitting=false;
      settle(ok);
    };
    try{
      const result=this.sink!(snapshot);
      if(result)void Promise.resolve(result).then(()=>finish(true),()=>finish(false));
      else finish(true);
    }catch{finish(false);}
    return promise;
  }
  private deliver(snapshot:PlaybackTraceSnapshot){
    if(this.disposed||!this.sink)return;
    if(this.emitting){this.pendingSnapshot=snapshot;return;}
    this.emitting=true;
    void this.startFault(snapshot);
  }
  record(input:unknown):PlaybackDiagnosticEvent|null {
    if(this.disposed)return null;
    const safe=sanitizePlaybackTraceInput(input);if(!safe)return null;
    // Occurrence/recorder identity belong to this recorder. Boot and document
    // context identity belong to Electron main. None are caller state, and
    // forged values must not defeat deduplication before the trusted stamp.
    delete safe.occurredAtMs;delete safe.traceGeneration;delete safe.bootStartedAtMs;delete safe.contextGeneration;
    // Playback intent identity is recorder-local, not a caller supplied numeric identifier.
    safe.intentGeneration=this.intentGeneration;
    const signature=JSON.stringify(safe);if(signature===this.lastSignature)return null;
    const elapsedMs=this.elapsedTime();
    if(safe.action==='sample'){
      const bucket=safe.deckSlot??2,last=this.sampledAt[bucket];
      if(last!==null&&elapsedMs-last<2000)return null;
      this.sampledAt[bucket]=elapsedMs;
    }
    const event:PlaybackDiagnosticEvent={...safe,v:1,type:'playback_event',sequence:++this.sequence,elapsedMs,occurredAtMs:this.occurrenceTime(),traceGeneration:this.traceGeneration};
    this.lastSignature=signature;this.events.push(event);
    if(this.events.length>PLAYBACK_TRACE_CAPACITY)this.events.shift();
    if(failureActions.has(safe.action)&&this.sink){
      this.deliver(this.snapshot());
    }
    return Object.freeze({...event});
  }
  sample(input:unknown):PlaybackDiagnosticEvent|null {
    if(this.disposed)return null;
    const safe=sanitizePlaybackTraceInput(input);return safe?this.record({...safe,action:'sample'}):null;
  }
  beginIntent(action:PlaybackIntentAction):PlaybackDiagnosticEvent|null {
    if(this.disposed||!intentActions.has(action))return null;
    this.intentGeneration++;this.lastSignature='';
    return this.record({stage:'intent',action});
  }
  snapshot():PlaybackTraceSnapshot {return {v:1,events:this.events.map(event=>({...event}))};}
  // Failure snapshots have a dedicated, higher-priority delivery path. Never
  // let two periodic timers feed that path a second copy of the same fault.
  private delta(after:number):PlaybackTraceSnapshot|undefined {
    const last=this.events.at(-1);
    if(!last||last.sequence<=after)return;
    return {v:1,events:this.events.filter(e=>e.sequence>after).map(e=>({...e}))};
  }
  private async waitForFaults(){
    while(!this.disposed&&this.emitting){
      const pending=this.inFlightFault?.promise;
      if(pending)await pending;
      else await new Promise<void>(resolve=>queueMicrotask(resolve));
    }
  }
  flush():Promise<void>{
    if(this.disposed||!this.sink)return Promise.resolve();
    if(this.flushing){this.flushAgain=true;return this.flushing;}
    if(!this.emitting&&!this.retrySnapshot&&!this.pendingSnapshot&&!this.delta(this.flushedThrough))return Promise.resolve();
    let finish!:()=>void;
    const done=this.flushing=new Promise<void>(resolve=>{finish=resolve;});
    // One active IPC and a dirty bit, not one retained snapshot per tick.
    const drain=async()=>{
      try{
        while(this.sink&&!this.disposed){
          if(this.emitting)await this.waitForFaults();
          if(this.disposed||!this.sink)break;
          const pending=this.retrySnapshot??this.pendingSnapshot;
          if(pending){
            if(this.emitting){await this.waitForFaults();continue;}
            this.retrySnapshot=undefined;this.pendingSnapshot=undefined;
            this.emitting=true;
            const confirmed=await this.startFault(pending);
            if(!confirmed)break;
            continue;
          }
          const next=this.delta(this.flushedThrough);
          if(!next)break;
          this.activeBatch=next;
          this.flushAgain=false;
          try{
            await this.sink(next);
            this.flushedThrough=Math.max(this.flushedThrough,PlaybackTrace.lastSequence(next));
            if(this.activeBatch&&this.flushedThrough>=PlaybackTrace.lastSequence(this.activeBatch))this.activeBatch=undefined;
          }catch{break;}
          if(!this.flushAgain&&!this.emitting&&!this.retrySnapshot&&!this.pendingSnapshot)break;
        }
      }catch{/* Leave the cursor unchanged for a later flush; never stall playback. */}
      finally{this.flushing=undefined;this.flushAgain=false;finish();}
    };
    void drain();return done;
  }
  dispose(){
    if(this.disposed)return;
    const finalFault=this.pendingSnapshot??this.retrySnapshot??this.inFlightFault?.snapshot,sink=this.sink;
    const active=this.activeBatch&&PlaybackTrace.lastSequence(this.activeBatch)>this.flushedThrough?this.activeBatch:undefined;
    const covered=Math.max(this.flushedThrough,PlaybackTrace.lastSequence(finalFault),
      PlaybackTrace.lastSequence(active),this.inFlightFault?PlaybackTrace.lastSequence(this.inFlightFault.snapshot):0);
    const finalDelta=this.flushAgain?this.delta(covered):undefined;
    this.disposed=true;this.events=[];this.lastSignature='';this.sampledAt=[null,null,null];
    this.pendingSnapshot=undefined;this.retrySnapshot=undefined;this.inFlightFault=undefined;this.activeBatch=undefined;
    this.emitting=false;this.sink=undefined;this.clock=()=>0;this.wallClock=()=>0;
    // The IPC/file sink owns serialization. Do not let component teardown drop
    // the latest queued fault behind a still-pending earlier write. One detached
    // final delivery retains only the already sanitized numeric/enum snapshot.
    const send=(snapshot:PlaybackTraceSnapshot)=>{
      if(!sink)return;
      try{const result=sink(snapshot);if(result)void Promise.resolve(result).catch(()=>{});}catch{/* Diagnostics only. */}
    };
    if(finalFault)send(finalFault);
    if(active&&PlaybackTrace.lastSequence(active)>PlaybackTrace.lastSequence(finalFault))send(active);
    if(finalDelta&&PlaybackTrace.lastSequence(finalDelta)>Math.max(PlaybackTrace.lastSequence(finalFault),PlaybackTrace.lastSequence(active)))send(finalDelta);
  }
}
