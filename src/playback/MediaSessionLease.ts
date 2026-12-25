/**
 * 本地播放会话归属与回收，参考 MediaSession 和 requestMedia 的本机调用契约。
 * 接管初始会话 → 检查同 ID 心跳 → 候选就绪后切换 → 按持有关系取消与回收。
 * 由播放器传入 transport、播放目标与 AbortSignal；重试决策交给外层恢复协调器。
 */
import type {MediaSession} from '../../shared/contracts';
import {MediaRequestError,requestMedia,isRetryableMediaRequestError,type MediaRequestTransport} from '../../shared/media-request';
type Transport=MediaRequestTransport;
type Payload={seriesId:string;episode:number;quality:string;start:number;acceptHevc?:boolean};
const aborted=()=>new DOMException('Playback preparation cancelled','AbortError');
const expired=(error:unknown)=>error instanceof MediaRequestError?error.code==='MEDIA_SESSION_EXPIRED':error instanceof Error&&/播放会话(?:已过期|不存在)|请求的资源不存在或参数不正确/.test(error.message);
const transientTaskCodes=new Set(['UPSTREAM_TIMEOUT','UPSTREAM_UNAVAILABLE','MEDIA_SOURCE_EMPTY','MEDIA_DOWNLOAD_FAILED']);
const transientTaskMessages=new Set([
  '手机播放接口连接超时，请稍后重试当前集','手机播放接口连接超时，请稍后重试',
  '手机播放接口暂时不可用，请稍后重试当前集','手机播放接口暂时不可用，请稍后重试',
  '手机接口没有返回这集的播放地址，请稍后重试当前集','手机接口没有返回这集的播放地址，请稍后重试',
  '各播放线路暂时连接失败，请重试当前集','各播放线路暂时连接失败，请稍后重试',
]);
const safeTaskCode=(value:unknown)=>(typeof value==='string'&&/^[A-Z0-9_]{1,64}$/.test(value)?value:'');
class SessionStateError extends Error{
  constructor(readonly phase:'error'|'cancelled',message:string,readonly code=''){super(message);this.name='SessionStateError';}
}
/** A failed replacement job is a source/encode failure, not an expired connection. */
export class MediaSessionTaskError extends Error{
  readonly code:string;
  readonly retryable:boolean;
  constructor(message:string,code=''){
    super(message);this.name='MediaSessionTaskError';
    this.code=safeTaskCode(code)||'MEDIA_TASK_FAILED';
    // Current services send the fixed code. Exact legacy messages keep an
    // older bundled service compatible without guessing from arbitrary text.
    this.retryable=safeTaskCode(code)?transientTaskCodes.has(this.code):transientTaskMessages.has(message);
  }
}
export class MediaSessionRecoveryError extends Error{
  constructor(){super('播放连接暂时不可用，请重试当前集');this.name='MediaSessionRecoveryError';}
}
export class MediaSessionNeedsRecoveryError extends Error{
  constructor(message:string){super(message);this.name='MediaSessionNeedsRecoveryError';}
}
const transientTransport=isRetryableMediaRequestError;
const pause=(signal:AbortSignal,delay=150)=>new Promise<void>((resolve,reject)=>{
  const cancel=()=>{clearTimeout(timer);reject(aborted());};
  const timer=setTimeout(()=>{signal.removeEventListener('abort',cancel);resolve();},delay);
  signal.addEventListener('abort',cancel,{once:true});if(signal.aborted)cancel();
});

/** Lease ownership only. The decoded-playback coordinator owns all retry policy. */
export class MediaSessionLease {
  private current:MediaSession|null=null;
  // A replacement can reuse an ID. Only a commit, not a heartbeat, advances this generation.
  private generation=0;
  private released=false;
  private reconnecting:Promise<MediaSession>|null=null;
  private reconnectAbort:AbortController|null=null;
  private deleted=new Set<string>();
  private held=new Map<string,number>();
  private hold(id:string){this.held.set(id,(this.held.get(id)||0)+1);}
  private unhold(id:string){const count=(this.held.get(id)||0)-1;if(count>0)this.held.set(id,count);else this.held.delete(id);}
  constructor(private transport:Transport,private payload:Payload,private signal:AbortSignal){}
  get id(){return this.current?.id||'';}
  private check(operation?:AbortSignal){if(this.released||this.signal.aborted||operation?.aborted)throw aborted();}
  private dispose(id:string){
    if(!id||this.deleted.has(id))return;this.deleted.add(id);
    void requestMedia(this.transport,`/media/session/${id}`,{method:'DELETE'}).catch(()=>{});
  }
  private validate(value:unknown,expectedId?:string):MediaSession{
    if(!value||typeof value!=='object')throw new Error('播放会话返回异常，请重试');
    const session=value as MediaSession;
    if(typeof session.id!=='string'||!/^[A-Za-z0-9_-]{1,128}$/.test(session.id)||typeof session.url!=='string'
        ||!['preparing','ready','complete','error','cancelled'].includes(session.phase))throw new Error('播放会话返回异常，请重试');
    if(session.errorCode!==undefined&&safeTaskCode(session.errorCode)!==session.errorCode)throw new Error('播放会话返回异常，请重试');
    if(expectedId!==undefined&&session.id!==expectedId)throw new Error('播放会话返回标识异常，请重试');
    return session;
  }
  private accept(session:MediaSession):MediaSession{
    if(this.released||this.signal.aborted){this.dispose(session.id);throw aborted();}
    // A replacement may commit an ID whose earlier ownership was already
    // disposed; that tombstone must not suppress cleanup of this new claim.
    this.deleted.delete(session.id);
    this.current=session;
    return session;
  }
  private async ready(session:MediaSession,operation=this.signal,committed=true):Promise<MediaSession>{
    const deadline=Date.now()+120000,generation=this.generation;
    while(session.phase==='preparing'){
      this.check(operation);if(Date.now()>deadline)throw new Error('准备时间较长，请重试当前集');
      await pause(operation);this.check(operation);
      if(committed&&generation!==this.generation&&this.current)return this.ready(this.current,operation);
      const result=await requestMedia(this.transport,`/media/session/${session.id}`);this.check(operation);
      if(committed&&generation!==this.generation&&this.current)return this.ready(this.current,operation);
      const next=this.validate(result,session.id);
      session=committed?this.accept(next):next;
    }
    this.check(operation);
    if(session.phase==='cancelled')throw new SessionStateError('cancelled','播放会话已过期，请重新连接');
    if(session.phase==='error')throw new SessionStateError('error',session.error||'视频准备失败，请重试当前集',session.errorCode||'');
    return session;
  }
  async open(prefetched?:Promise<MediaSession>):Promise<MediaSession>{
    this.check();
    try{
      const result=await(prefetched??requestMedia(this.transport,'/media/session',{method:'POST',body:this.payload}));
      const session=this.accept(this.validate(result));
      this.generation++;
      return await this.ready(session);
    }catch(error){
      this.check();
      if(expired(error))return this.reconnect();
      if(error instanceof SessionStateError&&error.phase==='error')throw new MediaSessionTaskError(error.message,error.code);
      throw error;
    }
  }
  async read(position=this.payload.start):Promise<MediaSession>{
    this.check();
    const id=this.id,generation=this.generation;
    try{
      const result=await requestMedia(this.transport,`/media/session/${id}`);this.check();
      if(generation!==this.generation&&this.current)return this.current;
      const current=await this.ready(this.accept(this.validate(result,id)));
      this.check();
      return generation!==this.generation&&this.current?this.current:current;
    }catch(error){
      this.check();
      if(generation!==this.generation&&this.current)return this.current;
      if(expired(error)||error instanceof SessionStateError)throw new MediaSessionNeedsRecoveryError(error instanceof Error?error.message:'播放会话已过期');
      throw error;
    }
  }
  async reconnect(position=this.payload.start):Promise<MediaSession>{
    this.check();
    if(this.reconnecting)return this.reconnecting;
    const previous=this.current;
    const operation=new AbortController();this.reconnectAbort=operation;
    if(previous)this.hold(previous.id);
    let candidate:MediaSession|null=null;
    const payload={...this.payload,start:Number.isFinite(position)?Math.max(0,position):this.payload.start};
    this.reconnecting=(async()=>{
      try{
        const result=await requestMedia(this.transport,'/media/session',{method:'POST',body:payload});
        candidate=this.validate(result);this.hold(candidate.id);
        if(!operation.signal.aborted&&!this.signal.aborted&&!this.released)this.deleted.delete(candidate.id);
        const replacement=await this.ready(candidate,operation.signal,false);
        this.check(operation.signal);
        this.deleted.delete(replacement.id);
        this.current=replacement;this.generation++;
        if(previous&&previous.id!==replacement.id)this.dispose(previous.id);
        return replacement;
      }
      catch(error){
        this.check(operation.signal);
        if(error instanceof MediaSessionTaskError)throw error;
        if(error instanceof MediaSessionRecoveryError)throw error;
        if(error instanceof SessionStateError){
          if(error.phase==='error')throw new MediaSessionTaskError(error.message,error.code);
          throw new Error('播放会话已过期，请重新连接');
        }
        if(expired(error))throw new Error('播放连接已失效，请重试当前集');
        if(transientTransport(error))throw new MediaSessionRecoveryError();
        throw error;
      }
      finally{
        if(previous){this.unhold(previous.id);if(this.released)this.dispose(previous.id);}
        if(candidate){
          this.unhold(candidate.id);
          // A cancelled POST can arrive after another transaction has claimed the same ID.
          if(this.released||(candidate.id!==this.id&&!this.held.has(candidate.id)))this.dispose(candidate.id);
        }
        if(this.reconnectAbort===operation){this.reconnectAbort=null;this.reconnecting=null;}
      }
    })();
    return this.reconnecting;
  }
  cancelReconnect(){this.reconnectAbort?.abort();this.reconnectAbort=null;this.reconnecting=null;for(const id of this.held.keys())if(id!==this.id)this.dispose(id);}
  release(){if(this.released)return;this.released=true;this.cancelReconnect();this.dispose(this.id);for(const id of this.held.keys())this.dispose(id);}
}
