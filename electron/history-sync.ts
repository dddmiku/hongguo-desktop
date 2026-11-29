import type {HistoryItem} from '../shared/contracts';

export interface RemoteHistoryPage {items:HistoryItem[];hasMore:boolean;nextCursor:string|null;complete:boolean;total:number;warning?:string;}
export interface HistoryCheckpoint {complete:boolean;count:number;remoteTotal:number;}
interface Context {uid:string;isCurrent:()=>boolean;canContinue:()=>boolean;}
interface Dependencies {
  read:(uid:string,cursor?:string)=>Promise<RemoteHistoryPage>;
  local:(uid:string)=>HistoryItem[];
  merge:(uid:string,items:HistoryItem[])=>Promise<unknown>;
  publish:()=>void;
  checkpoint:(uid:string)=>HistoryCheckpoint|undefined;
  saveCheckpoint:(uid:string,checkpoint:HistoryCheckpoint)=>Promise<void>;
}
const stamp=(value:number)=>Number.isFinite(value)&&value>0?(value>100000000000?value/1000:value):0;

/** Compare the effective HistoryStore merge, including richer local metadata and progress. */
export function historyItemWouldChange(local:HistoryItem|undefined,remote:HistoryItem):boolean{
  if(!local||local.uid!==remote.uid||local.series.id!==remote.series.id)return true;
  const before=stamp(local.watchedAt),after=stamp(remote.watchedAt);
  if(before>after)return false;
  if(before===after&&local.episode!==remote.episode)return false;
  if(before!==after||local.episode!==remote.episode)return true;
  const position=Math.max(0,Number.isFinite(remote.position)?remote.position:0);
  const duration=Math.max(0,Number.isFinite(remote.duration)?remote.duration:0);
  if(position>local.position||duration>local.duration)return true;
  const series={...local.series,...remote.series,
    intro:remote.series.intro||local.series.intro||'',tags:remote.series.tags?.length?remote.series.tags:local.series.tags||[],
    actors:remote.series.actors?.length?remote.series.actors:local.series.actors||[],totalEpisodes:remote.series.totalEpisodes||local.series.totalEpisodes||0};
  return ['title','cover','intro','totalEpisodes','score'].some(key=>series[key as keyof typeof series]!==local.series[key as keyof typeof series])
    ||JSON.stringify(series.tags)!==JSON.stringify(local.series.tags)||JSON.stringify(series.actors)!==JSON.stringify(local.series.actors);
}

/** Sequential pages owned by one user/startup trigger; failures never schedule a retry. */
export class HistorySynchronizer {
  private continuation:{uid:string;cursor:string;head:string}|undefined;
  constructor(private dependencies:Dependencies){}
  reset(){this.continuation=undefined;}
  async run({uid,isCurrent,canContinue}:Context):Promise<string[]>{
    const warnings:string[]=[],local=this.dependencies.local(uid),known=new Map(local.map(item=>[item.series.id,item]));
    const checkpoint=this.dependencies.checkpoint(uid);
    const previous=this.continuation?.uid===uid?this.continuation:undefined;
    let allowOverlap=!!checkpoint?.complete&&local.length>=checkpoint.count&&!previous;
    let cursor:string|undefined,head='',remoteTotal=checkpoint?.remoteTotal||0;
    const visited=new Set<string>();
    const save=async(complete:boolean)=>{
      if(!isCurrent())return;
      try{await this.dependencies.saveCheckpoint(uid,{complete,count:this.dependencies.local(uid).length,remoteTotal});}catch{}
    };
    const incomplete=async(message:string,next?:string)=>{
      warnings.push(message);
      if(isCurrent()){
        this.continuation=next?{uid,cursor:next,head}:undefined;
        await save(false);
      }
      return warnings;
    };
    for(let pageNumber=0;pageNumber<101;pageNumber++){
      if(!isCurrent())return warnings;
      if(!canContinue())return incomplete('历史同步已暂停，已保留收到的记录，下次点击刷新继续',cursor);
      visited.add(cursor||'');
      let page:RemoteHistoryPage;
      try{page=await this.dependencies.read(uid,cursor);}
      catch(error){
        const invalid=error instanceof Error&&/HISTORY_CURSOR_INVALID|历史同步位置已失效/.test(error.message);
        return incomplete('云端历史暂时不可用，已保留本机记录，下次点击刷新继续',invalid?undefined:cursor);
      }
      if(!isCurrent())return warnings;
      remoteTotal=Math.max(0,Number.isFinite(page.total)?page.total:0);
      if(!cursor){
        head=JSON.stringify(page.items.map(item=>[item.series.id,item.episode,item.position,item.watchedAt]));
        if(checkpoint&&remoteTotal>checkpoint.remoteTotal)allowOverlap=false;
      }
      const unchanged=page.items.length>0&&page.items.every(item=>!historyItemWouldChange(known.get(item.series.id),item));
      await this.dependencies.merge(uid,page.items);
      if(!isCurrent())return warnings;
      if(page.items.length)this.dependencies.publish();
      if(page.warning)return incomplete(page.warning,page.nextCursor||cursor);
      if(!page.hasMore){
        if(!page.complete)return incomplete('历史尚未完整同步，已保留本机记录，下次点击刷新继续');
        this.continuation=undefined;await save(true);return warnings;
      }
      let next=page.nextCursor;
      if(!next||visited.has(next))return incomplete('历史分页未前进，已保留本机记录，下次点击刷新继续');
      if(allowOverlap&&unchanged){this.continuation=undefined;await save(true);return warnings;}
      // Reuse an unfinished tail only while the refreshed head has the same boundary.
      // A changed head starts fresh pagination so newly inserted rows cannot fall in a gap.
      if(!cursor&&previous?.head===head)next=previous.cursor;
      if(!next||visited.has(next))return incomplete('历史分页未前进，已保留本机记录，下次点击刷新继续');
      cursor=next;
    }
    return incomplete('本次历史同步页数较多，已保留收到的记录，下次点击刷新继续',cursor);
  }
}
