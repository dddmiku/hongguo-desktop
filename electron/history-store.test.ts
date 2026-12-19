import {describe,it,expect} from 'vitest';
import {mkdtemp,mkdir,rm,writeFile} from 'node:fs/promises';
import path from 'node:path';
import {HistoryStore} from './history-store';
import {Store} from './store';
import type {HistoryItem} from '../shared/contracts';
const history=(n:number,at=Date.now()/1000):HistoryItem=>({series:{id:String(1234567890123450+n),title:`历史剧 ${n}`,cover:'',intro:'',totalEpisodes:30,tags:[],actors:[]},episode:5,position:20,duration:60,watchedAt:at,uid:'user-a'});
describe('完整历史而非固定保留100条',()=>{
  it('1500条均持久保存，界面分页不截断存储',()=>{const s=new HistoryStore(':memory:');try{s.merge('user-a',Array.from({length:1500},(_,n)=>history(n,1700000000+n)));expect(s.count('user-a')).toBe(1500);let cursor:string|null=null,ids=new Set<string>();do{const page=s.query('user-a',{limit:50,...cursor?{cursor}:{}});for(const item of page.items)ids.add(item.series.id);cursor=page.nextCursor;expect(page.total).toBe(1500);}while(cursor);expect(ids.size).toBe(1500);expect(s.query('other').items).toHaveLength(0);}finally{s.close();}});
  it('云端毫秒与本机秒统一，真实回看更早集数不会被旧进度覆盖',()=>{const s=new HistoryStore(':memory:');try{s.merge('user-a',[{...history(1,1700000000000),episode:20}]);s.merge('user-a',[{...history(1,1700000001),episode:3}],true);expect(s.query('user-a').items[0].episode).toBe(3);expect(s.query('user-a').items[0].watchedAt).toBe(1700000001);}finally{s.close();}});
  it('同集云端记录没有单集时长时保留已知时长，换集时不沿用', () => {
    const store = new HistoryStore(':memory:');
    try {
      const old = { ...history(1, 1700000000), episode: 30, position: 57 };
      store.merge('user-a', [old]);
      store.merge('user-a', [{ ...old, watchedAt: 1700000001, duration: 0, position: 59 }]);
      expect(store.query('user-a', { status: 'finished' }).items[0]).toMatchObject({ duration: 60, position: 59 });
      store.merge('user-a', [{ ...old, watchedAt: 1700000002, duration: 0, episode: 29, position: 12 }]);
      expect(store.query('user-a').items[0]).toMatchObject({ episode: 29, duration: 0, position: 12 });
    } finally { store.close(); }
  });
  it('删除本机记录后，同一旧云记录不会下轮同步复活，主动观看重新记录',()=>{const s=new HistoryStore(':memory:');try{const item=history(1,1700000000);s.merge('user-a',[item]);s.remove('user-a',item.series.id);s.merge('user-a',[item]);expect(s.count('user-a')).toBe(0);s.merge('user-a',[history(1)],true);expect(s.count('user-a')).toBe(1);}finally{s.close();}});
  it('搜索与看完状态按真实字段筛选，游标不能跨账号/筛选复用',()=>{const s=new HistoryStore(':memory:');try{s.merge('user-a',[history(1),history(2),{...history(3),episode:30,position:60}]);expect(s.query('user-a',{status:'finished'}).items).toHaveLength(1);expect(s.query('user-a',{search:'历史剧 1'}).items).toHaveLength(1);const cursor=s.query('user-a',{limit:1}).nextCursor!;expect(()=>s.query('other',{cursor})).toThrow('分页已失效');expect(()=>s.query('user-a',{cursor,status:'finished'})).toThrow('分页已失效');}finally{s.close();}});
  it('旧JSON完整迁入SQLite并保留固定备份，元数据为空也能保留',async()=>{await mkdir(path.join(process.cwd(),'_work'),{recursive:true});const dir=await mkdtemp(path.join(process.cwd(),'_work/history-migrate-'));let s:Store|undefined;try{const file=path.join(dir,'library.json');await writeFile(file,JSON.stringify({schema:1,settings:{},libraries:{'user-a':{history:Array.from({length:1100},(_,n)=>history(n)),favorites:[]}}}));s=new Store(file);await s.load();expect(s.library('user-a').historyTotal).toBe(1100);expect(s.library('user-a').history).toHaveLength(50);expect(s.historyPage('user-a',{search:'历史剧 1099'}).items).toHaveLength(1);}finally{s?.close();await rm(dir,{recursive:true,force:true});}});
  it('卡片徽标按历史给出看完状态、当前集/总集与看过季数', () => {
    const s = new HistoryStore(':memory:');
    try {
      const make = (id: string, title: string, episode: number, position: number, duration: number, total = 30): HistoryItem => ({
        series: { id, title, cover: '', intro: '', totalEpisodes: total, tags: [], actors: [] },
        episode, position, duration, watchedAt: 1700000000, uid: 'user-a',
      });
      s.merge('user-a', [
        make('7100000000000000001', '我家院子有棵通天树', 30, 60, 60, 30),
        make('7100000000000000002', '我家院子有棵通天树第二季', 5, 20, 60, 30),
        make('7100000000000000009', '别的剧', 2, 20, 60, 30),
      ]);
      const out = s.watchBadges('user-a', [
        { id: '7100000000000000001', title: '我家院子有棵通天树', totalEpisodes: 30 },
        { id: '7100000000000000002', title: '我家院子有棵通天树第二季', totalEpisodes: 30 },
        { id: '7100000000000000003', title: '我家院子有棵通天树第三季', totalEpisodes: 30 },
        { id: '7100000000000000009', title: '别的剧', totalEpisodes: 30 },
      ]);
      expect(out['7100000000000000001']).toMatchObject({ watched: true, episode: 30, totalEpisodes: 30, finished: true, season: 1, watchedSeason: 2, multiSeason: true });
      expect(out['7100000000000000002']).toMatchObject({ watched: true, episode: 5, finished: false, season: 2, watchedSeason: 2, multiSeason: true });
      expect(out['7100000000000000003']).toMatchObject({ watched: false, episode: 0, totalEpisodes: 30, finished: false, season: 3, watchedSeason: 2, multiSeason: true });
      expect(out['7100000000000000009']).toMatchObject({ watched: true, season: 1, watchedSeason: 1, multiSeason: false });
      s.remove('user-a', '7100000000000000002');
      const afterRemove = s.watchBadges('user-a', [{ id: '7100000000000000003', title: '我家院子有棵通天树第三季', totalEpisodes: 30 }]);
      expect(afterRemove['7100000000000000003']).toMatchObject({ watched: false, watchedSeason: 1, multiSeason: true });
    } finally { s.close(); }
  });
});
