import {describe,expect,it,vi} from 'vitest';
import type {HistoryItem} from '../shared/contracts';
import {HistorySynchronizer,historyItemWouldChange,type HistoryCheckpoint,type RemoteHistoryPage} from './history-sync';

const item=(id:number,patch:Partial<HistoryItem>={}):HistoryItem=>({uid:'a',series:{id:String(12345678+id),title:'剧集 '+id,cover:'',intro:'',totalEpisodes:100,tags:[],actors:[]},episode:1,position:10,duration:0,watchedAt:1700000000-id,...patch});
const page=(items:HistoryItem[],nextCursor:string|null=null,total=items.length):RemoteHistoryPage=>({items,nextCursor,total,hasMore:!!nextCursor,complete:!nextCursor});
const setup=(initial:HistoryItem[]=[],initialCheckpoint?:HistoryCheckpoint)=>{
  const rows=new Map(initial.map(row=>[row.series.id,row])),checkpoints=new Map<string,HistoryCheckpoint>();
  if(initialCheckpoint)checkpoints.set('a',initialCheckpoint);
  const read=vi.fn(async(_uid:string,_cursor?:string):Promise<RemoteHistoryPage>=>page([]));
  const publish=vi.fn(),saveCheckpoint=vi.fn(async(uid:string,value:HistoryCheckpoint)=>{checkpoints.set(uid,value);});
  const merge=vi.fn(async(_uid:string,items:HistoryItem[])=>{for(const row of items)rows.set(row.series.id,row);});
  const dependencies={read,local:()=>[...rows.values()],merge,publish,checkpoint:(uid:string)=>checkpoints.get(uid),saveCheckpoint};
  const sync=new HistorySynchronizer(dependencies),context={uid:'a',isCurrent:()=>true,canContinue:()=>true};
  return {sync,context,read,rows,publish,merge,saveCheckpoint,checkpoints,dependencies};
};

describe('effective remote history merge comparison',()=>{
  it('retains richer local duration, metadata and same-timestamp playback progress',()=>{
    const remote=item(1),local={...remote,position:20,duration:163,series:{...remote.series,intro:'简介',tags:['短剧'],actors:['演员']}};
    expect(historyItemWouldChange(local,remote)).toBe(false);
    expect(historyItemWouldChange({...local,watchedAt:remote.watchedAt+1},{...remote,episode:4})).toBe(false);
    expect(historyItemWouldChange({...local,episode:2},remote)).toBe(false);
  });
  it('detects changed progress, timestamps, titles and newly encountered records',()=>{
    const local=item(1);
    expect(historyItemWouldChange(undefined,local)).toBe(true);
    expect(historyItemWouldChange(local,{...local,position:11})).toBe(true);
    expect(historyItemWouldChange(local,{...local,watchedAt:local.watchedAt+1})).toBe(true);
    expect(historyItemWouldChange(local,{...local,series:{...local.series,title:'更新剧名'}})).toBe(true);
  });
});

describe('history pages owned by one explicit synchronization',()=>{
  it('sequentially imports the complete first baseline without timers or record truncation',async()=>{
    const f=setup();f.read.mockResolvedValueOnce(page([item(1)],'second',3)).mockResolvedValueOnce(page([item(2)],'third',3)).mockResolvedValueOnce(page([item(3)],null,3));
    expect(await f.sync.run(f.context)).toEqual([]);
    expect(f.read.mock.calls.map(call=>call[1])).toEqual([undefined,'second','third']);
    expect(f.rows.size).toBe(3);expect(f.publish).toHaveBeenCalledTimes(3);
    expect(f.checkpoints.get('a')).toEqual({complete:true,count:3,remoteTotal:3});
  });
  it('does not mistake an unchanged first page for a complete baseline when older records were never imported',async()=>{
    const f=setup([item(1)]);f.read.mockResolvedValueOnce(page([item(1)],'older',2)).mockResolvedValueOnce(page([item(2)],null,2));
    await f.sync.run(f.context);expect(f.read).toHaveBeenCalledTimes(2);expect(f.rows.size).toBe(2);
  });
  it('reuses a persisted complete checkpoint after restart and stops at an unchanged full page',async()=>{
    const f=setup([item(1),item(2)],{complete:true,count:2,remoteTotal:2});
    f.read.mockResolvedValueOnce(page([item(1)],'older',2));
    expect(await f.sync.run(f.context)).toEqual([]);expect(f.read).toHaveBeenCalledTimes(1);expect(f.rows.size).toBe(2);
  });
  it('compares before merge so a changed first page still loads until the next unchanged page',async()=>{
    const f=setup([item(1),item(2),item(3)],{complete:true,count:3,remoteTotal:3});
    f.read.mockResolvedValueOnce(page([item(1,{position:25})],'second',3)).mockResolvedValueOnce(page([item(2)],'third',3));
    await f.sync.run(f.context);expect(f.read).toHaveBeenCalledTimes(2);expect(f.rows.get(item(1).series.id)?.position).toBe(25);
  });
  it('a larger remote total or reduced local baseline forces the missing tail to be filled',async()=>{
    for(const [rows,checkpoint,total]of [
      [[item(1),item(2)],{complete:true,count:2,remoteTotal:2},3],
      [[item(1)],{complete:true,count:2,remoteTotal:2},2],
    ] as const){
      const f=setup([...rows],checkpoint);f.read.mockResolvedValueOnce(page([item(1)],'older',total)).mockResolvedValueOnce(page([item(2)],null,total));
      await f.sync.run(f.context);expect(f.read).toHaveBeenCalledTimes(2);
    }
  });
  it('a failed tail preserves merged rows and only a later explicit trigger resumes it',async()=>{
    const f=setup();f.read.mockResolvedValueOnce(page([item(1)],'second',3)).mockResolvedValueOnce(page([item(2)],'third',3)).mockRejectedValueOnce(new Error('fixture unavailable'));
    expect(await f.sync.run(f.context)).toHaveLength(1);expect(f.rows.size).toBe(2);expect(f.read).toHaveBeenCalledTimes(3);
    f.read.mockResolvedValueOnce(page([item(1)],'second',3)).mockResolvedValueOnce(page([item(3)],null,3));
    expect(await f.sync.run(f.context)).toEqual([]);
    expect(f.read.mock.calls.map(call=>call[1])).toEqual([undefined,'second','third',undefined,'third']);
    expect(f.rows.size).toBe(3);expect(f.checkpoints.get('a')?.complete).toBe(true);
  });
  it('a changed head restarts pagination instead of jumping over inserted records with an old cursor',async()=>{
    const f=setup();f.read.mockResolvedValueOnce(page([item(1)],'second',3)).mockResolvedValueOnce(page([item(2)],'third',3)).mockRejectedValueOnce(new Error('fixture unavailable'));
    await f.sync.run(f.context);
    f.read.mockResolvedValueOnce(page([item(0)],'new-second',4)).mockResolvedValueOnce(page([item(1),item(2),item(3)],null,4));
    await f.sync.run(f.context);expect(f.read.mock.calls.at(-1)?.[1]).toBe('new-second');expect(f.rows.size).toBe(4);
  });
  it('a cursor error is not retried within this trigger and the next trigger restarts from the head',async()=>{
    const f=setup();f.read.mockResolvedValueOnce(page([item(1)],'stale',2)).mockRejectedValueOnce(new Error('历史同步位置已失效，请重新同步'));
    await f.sync.run(f.context);expect(f.read).toHaveBeenCalledTimes(2);
    f.read.mockResolvedValueOnce(page([item(1)],'fresh',2)).mockResolvedValueOnce(page([item(2)],null,2));
    await f.sync.run(f.context);expect(f.read.mock.calls.map(call=>call[1])).toEqual([undefined,'stale',undefined,'fresh']);
  });
  it('repeated cursors stop a task and never claim completion, even at an unchanged overlap',async()=>{
    const f=setup();f.read.mockResolvedValueOnce(page([item(1)],'loop',3)).mockResolvedValueOnce(page([item(2)],'loop',3));
    expect(await f.sync.run(f.context)).toHaveLength(1);expect(f.read).toHaveBeenCalledTimes(2);expect(f.checkpoints.get('a')?.complete).toBe(false);
    const unchanged=setup([item(1)],{complete:true,count:1,remoteTotal:1});
    unchanged.read.mockResolvedValueOnce({...page([item(1)]),hasMore:true,complete:false,nextCursor:null});
    expect(await unchanged.sync.run(unchanged.context)).toHaveLength(1);expect(unchanged.checkpoints.get('a')?.complete).toBe(false);
  });
  it('caps one task at 101 pages and saves every received record for the next explicit continuation',async()=>{
    const f=setup();let next=0;f.read.mockImplementation(async()=>page([item(++next)],'cursor-'+next,1000));
    expect(await f.sync.run(f.context)).toHaveLength(1);expect(f.read).toHaveBeenCalledTimes(101);expect(f.rows.size).toBe(101);
    expect(f.checkpoints.get('a')?.complete).toBe(false);
  });
  it('account replacement drops the delayed page without merge, publish or checkpoint changes',async()=>{
    const f=setup();let current=true,resolve!:(page:RemoteHistoryPage)=>void;
    f.read.mockImplementationOnce(()=>new Promise(done=>{resolve=done;}));
    const pending=f.sync.run({...f.context,isCurrent:()=>current});current=false;f.sync.reset();resolve(page([item(1)]));
    await pending;expect(f.merge).not.toHaveBeenCalled();expect(f.publish).not.toHaveBeenCalled();expect(f.saveCheckpoint).not.toHaveBeenCalled();
  });
  it('offline stops between pages without polling and checkpoint write failure does not fail a successful import',async()=>{
    const f=setup();let online=true;
    f.read.mockImplementationOnce(async()=>{online=false;return page([item(1)],'older',2);});
    expect(await f.sync.run({...f.context,canContinue:()=>online})).toHaveLength(1);expect(f.read).toHaveBeenCalledTimes(1);expect(f.rows.size).toBe(1);
    const g=setup();g.read.mockResolvedValueOnce(page([item(1)]));g.saveCheckpoint.mockRejectedValueOnce(new Error('disk readonly'));
    expect(await g.sync.run(g.context)).toEqual([]);expect(g.rows.size).toBe(1);
  });
});
