/**
 * 红果 PC 双槽切集控制器。参考 Player.nextPaint 的绘制屏障和 HlsDeck 的释放契约。
 * 准备或接管暖槽 → 同集重建接收最新定位 → 保留旧槽至展示和绘制完成 → 回收后才能复用。
 * 由播放器注入 DeckAdapter 与 PlaybackTarget；依赖 AbortController 和本地错误分类。
 */
export interface PlaybackTarget { seriesId: string; episode: number; quality: string; start: number; duration?: number; compatible?: boolean; }
import {isRetryableMediaRequestError} from '../../shared/media-request';
import {MediaSessionTaskError} from './MediaSessionLease';
export interface PreparedDeck { index: number; target: PlaybackTarget; release(): void | Promise<void>; }
export interface PreparationHandoff { promoted: boolean; onSeek?:()=>void; }
export interface DeckAdapter<T extends PreparedDeck> {
  prepare(index: number, target: PlaybackTarget, signal: AbortSignal, prewarm?:boolean, handoff?:PreparationHandoff): Promise<T>;
  promote?(index:number,target:PlaybackTarget):void;
  present(next: T, previous: T | null, automatic: boolean): void;
  afterPresent(): Promise<void>;
}
const same = (a: PlaybackTarget, b: PlaybackTarget) => a.seriesId === b.seriesId && a.episode === b.episode && a.quality === b.quality && !!a.compatible === !!b.compatible && Math.abs(a.start - b.start) < .1;
const aborted=()=>new DOMException('Cancelled','AbortError');
const transientWarmFailure=(error:unknown)=>{
  if(error instanceof MediaSessionTaskError)return error.retryable;
  return error instanceof Error&&error.name!=='AbortError'&&!/(?:^|:\s*)AbortError\b/.test(error.message)&&isRetryableMediaRequestError(error);
};
type Operation<T> = { index:number;target: PlaybackTarget; warm: boolean; retryWarm:boolean; prewarm:boolean; handoff:PreparationHandoff; abort: AbortController; promise: Promise<T>; deck?: T; retryNow?:()=>void };

/** Keep the displayed deck alive until the replacement has a decoded frame. */
export class SeamlessSwitcher<T extends PreparedDeck> {
  current: T | null = null;
  private pending: Operation<T> | null = null;
  private selection=0;
  private disposed = false;
  private available: Promise<void>[] = [Promise.resolve(), Promise.resolve()];
  private releases=new WeakMap<T,Promise<void>>();
  private releasing=new Set<Promise<void>>();
  private finishPaint?:()=>void;
  constructor(private adapter: DeckAdapter<T>) {}
  private release(deck:T){
    const existing=this.releases.get(deck);if(existing)return existing;
    let complete!:()=>void;
    const task=new Promise<void>(resolve=>{complete=resolve;});
    this.releases.set(deck,task);this.releasing.add(task);
    const done=()=>{this.releasing.delete(task);complete();};
    try{void Promise.resolve(deck.release()).then(done,done);}catch{done();}
    return task;
  }
  private reserveUntilPainted(previous:T){
    // Either adapter callback can synchronously select another episode or
    // close the player. Publish the slot barrier before calling either one.
    let resolve!:(released:Promise<void>)=>void;
    this.available[previous.index]=new Promise<void>(done=>{resolve=done;});
    const finish=()=>{
      if(this.finishPaint!==finish)return;
      this.finishPaint=undefined;
      resolve(this.release(previous));
    };
    this.finishPaint=finish;
    return finish;
  }
  private retryDelay(op:Operation<T>,delay:number){
    return new Promise<void>((resolve,reject)=>{
      const finish=(error?:Error)=>{
        clearTimeout(timer);op.abort.signal.removeEventListener('abort',cancel);
        if(op.retryNow===wake)op.retryNow=undefined;
        error?reject(error):resolve();
      };
      const wake=()=>finish(),cancel=()=>finish(aborted());
      const timer=setTimeout(wake,delay);op.retryNow=wake;
      op.abort.signal.addEventListener('abort',cancel,{once:true});
      if(op.abort.signal.aborted)cancel();
    });
  }
  private prepare(op:Operation<T>,attempt=0):Promise<T>{
    if(op.abort.signal.aborted||this.disposed||this.pending!==op)return Promise.reject(aborted());
    const retry=(error:unknown):Promise<T>=>{
      // Automatic presentation inherits this warm operation's remaining budget,
      // not a fresh budget. A manual takeover retains immediate-error semantics.
      if(!op.retryWarm||attempt>=2||op.abort.signal.aborted||this.disposed||this.pending!==op||!transientWarmFailure(error))return Promise.reject(error);
      return this.retryDelay(op,attempt===0?1000:3000).then(()=>this.prepare(op,attempt+1));
    };
    try{return this.adapter.prepare(op.index,op.target,op.abort.signal,op.prewarm,op.handoff).catch(retry);}
    catch(error){return retry(error);}
  }
  private operation(target: PlaybackTarget, warm: boolean, automatic=false): Operation<T> {
    if (this.pending && same(this.pending.target, target)) {
      if(!warm){
        if(this.pending.prewarm&&!this.pending.handoff.promoted){
          this.pending.handoff.promoted=true;
          try{this.adapter.promote?.(this.pending.index,this.pending.target);}catch{}
        }
        this.pending.warm=false;
        if(!automatic){this.pending.retryWarm=false;this.pending.retryNow?.();}
      }
      return this.pending;
    }
    this.cancelPending();
    const index = this.current ? 1 - this.current.index : 0;
    const abort = new AbortController();
    const op: Operation<T> = { index,target, warm, retryWarm:warm||automatic, prewarm:warm, handoff:{promoted:!warm}, abort, promise: undefined as unknown as Promise<T> };
    this.pending = op;
    op.promise = this.available[index].then(() => this.prepare(op)).then(deck => {
      if (abort.signal.aborted || this.disposed || this.pending !== op) { return this.release(deck).then(()=>{throw new DOMException('Cancelled', 'AbortError');}); }
      op.deck = deck;
      return deck;
    });
    // Warm preparation is allowed to fail without producing an unhandled rejection.
    void op.promise.catch(() => { if(this.pending===op&&op.warm&&!op.abort.signal.aborted)this.pending=null; });
    return op;
  }
  async select(target: PlaybackTarget, automatic = false, force = false,allowPresent:()=>boolean=()=>true): Promise<T | null> {
    if (this.disposed||!allowPresent()) return null;
    if (!force && this.current && same(this.current.target, target)) return this.current;
    const selection=++this.selection;
    const op = this.operation(target, false, automatic);
    try {
      const deck = await op.promise;
      if (this.disposed || selection!==this.selection || this.pending !== op || op.abort.signal.aborted) return null;
      if(!allowPresent()){this.cancelPending();return null;}
      const previous = this.current;
      this.current = deck;
      this.pending = null;
      const finish=previous?this.reserveUntilPainted(previous):undefined;
      try{this.adapter.present(deck, previous, automatic);}
      catch{finish?.();return null;}
      if(finish&&!this.disposed){
        try{void this.adapter.afterPresent().then(finish,finish);}catch{finish();}
      }
      return deck;
    } catch (error) {
      if (this.disposed || selection!==this.selection || this.pending !== op || op.abort.signal.aborted) return null;
      this.pending = null;
      throw error;
    }
  }
  warm(target: PlaybackTarget) {
    if (this.disposed || !this.current || this.pending && !this.pending.warm || same(this.current.target, target)) return Promise.resolve(null);
    const op=this.operation(target, true);
    return op.promise.then(deck=>this.pending===op&&!op.abort.signal.aborted?deck:null).catch(()=>null);
  }
  prepared(target:PlaybackTarget){return !!this.pending?.warm&&!!this.pending.deck&&same(this.pending.target,target);}
  /** A seek on the displayed episode may retarget its replacement, never a different episode or prefetch. */
  seekPending(target:PlaybackTarget,position:number){
    const op=this.pending, displayed=this.current?.target;
    if(!op||op.prewarm||op.deck||op.target!==target||!displayed||displayed===target||
       displayed.seriesId!==target.seriesId||displayed.episode!==target.episode||
       !Number.isFinite(position)||position<0)return false;
    if(target.start!==position){
      // The media service prepares the whole episode. Before prepare() starts,
      // updating the target suffices; otherwise invalidate the previous frame.
      target.start=position;
      op.handoff.onSeek?.();
    }
    return true;
  }
  cancelPending() { const op=this.pending;this.pending=null;if(!op)return;op.abort.abort();if(op.deck)void this.release(op.deck);this.available[op.index]=Promise.allSettled([this.available[op.index],op.promise.then(deck=>this.release(deck))]).then(()=>{}); }
  async close() {
    if (this.disposed) return;
    this.disposed = true;
    const pending=this.pending,current=this.current;
    this.pending=null;this.current=null;
    pending?.abort.abort();
    if(current)void this.release(current);
    if(pending?.deck)void this.release(pending.deck);
    this.finishPaint?.();
    // Do not wait on unresolved preparation (including a cancelled slot's
    // availability chain). operation() still releases any deck arriving late.
    await Promise.all(this.releasing);
  }
}
