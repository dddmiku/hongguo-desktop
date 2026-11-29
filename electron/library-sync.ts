import type {Library} from '../shared/contracts';

export interface SyncContext {uid:string; background:boolean; isCurrent:()=>boolean;}
export interface SyncResult {library:Library; warnings:string[];}
interface Dependencies {
  load:(context:SyncContext)=>Promise<SyncResult>;
  library:()=>Library;
  publish:(result:SyncResult)=>void;
}

/** One explicitly requested synchronization; no polling, cooldown or automatic retries. */
export class LibrarySyncController {
  private uid='local';
  private generation=0;
  private online=true;
  private disposed=false;
  private pending:{generation:number;promise:Promise<SyncResult>}|undefined;
  constructor(private dependencies:Dependencies){}
  get available(){return !this.disposed&&this.online&&this.uid!=='local';}
  setAccount(uid:string){if(uid!==this.uid){this.uid=uid;this.generation++;}}
  setOnline(online:boolean){this.online=online;}
  async request(force=false):Promise<SyncResult>{
    const cached=()=>({library:this.dependencies.library(),warnings:[]});
    if(this.disposed||this.uid==='local')return cached();
    if(!this.online){if(force)throw new Error('当前网络未连接，请联网后点击刷新');return cached();}
    const generation=this.generation,uid=this.uid;
    const isCurrent=()=>!this.disposed&&generation===this.generation&&uid===this.uid;
    if(this.pending){
      if(this.pending.generation===generation)return this.pending.promise;
      await this.pending.promise.catch(()=>{});
      return isCurrent()?this.request(force):cached();
    }
    const promise=Promise.resolve().then(()=>this.dependencies.load({uid,background:!force,isCurrent})).then(result=>{
      if(!isCurrent())return cached();
      this.dependencies.publish(result);return result;
    }).catch(error=>{if(!isCurrent())return cached();throw error;}).finally(()=>{
      if(this.pending?.promise===promise)this.pending=undefined;
    });
    this.pending={generation,promise};return promise;
  }
  dispose(){this.disposed=true;this.generation++;}
}
