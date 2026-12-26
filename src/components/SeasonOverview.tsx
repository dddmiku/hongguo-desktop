/**
 * 红果桌面详情、播放器的全部季面板。参考 1.5.40 既有 /seasons 合同。
 * 按 series.id 查询、刷新或选季，和片单共享已核实的季数；过期响应不更新当前面板。
 * 依赖 React 和 seasonStore；action 决定打开详情或播放，不改变选集行为。
 */
import {useEffect,useRef,useState} from 'react';
import {Layers3,RefreshCw,Check,ChevronRight,LoaderCircle} from 'lucide-react';
import type {SeasonOverview as Overview,Series} from '../../shared/contracts';
import {seasonStore} from '../season-store';
import {overviewSeasons} from '../season-info';
export {requestSeasonOverview} from '../season-store';
import {message,Poster} from './ui';
import './SeasonOverview.css';

export default function SeasonOverview({series,onSelect,action='view',pendingId='',disabled=false}:{series:Series;onSelect:(series:Series)=>void;action?:'view'|'play';pendingId?:string;disabled?:boolean}){
  const [overview,setOverview]=useState<Overview|null>(null),[error,setError]=useState(''),[loading,setLoading]=useState(true);
  const generation=useRef(0),alive=useRef(true);
  const load=async(refresh=false)=>{const id=++generation.current;setLoading(true);setError('');
    try{const result=await seasonStore.overview(series.id,refresh);if(alive.current&&generation.current===id)setOverview(result);}
    catch(failure){if(alive.current&&generation.current===id)setError(message(failure));}
    finally{if(alive.current&&generation.current===id)setLoading(false);}
  };
  useEffect(()=>{alive.current=true;setOverview(null);void load();return()=>{alive.current=false;generation.current++;};},[series.id]);
  const incomplete=overview?.complete===false || (overview?.status==='found' && overviewSeasons(overview)?.kind!=='total');
  const rows=overview?.seasons.filter(item=>item.series.totalEpisodes>0||item.series.id===series.id)??[];
  const showCards=overview&&rows.length>0&&(rows.length>1||incomplete&&overview.status==='single');
  if(!loading&&!error&&overview&&!incomplete&&(overview.status==='single'||rows.length<=1))return null;
  return <section className={`season-overview ${action==='play'?'player-season-overview':''}`} aria-label="全部季概览"><div className="season-overview-heading"><div><Layers3 size={18}/><h3>全部季</h3></div><span>{showCards?`${incomplete?'已找到 ':''}${rows.length} 季 · ${action==='play'?'点击切换，从第一集开始':'按顺序观看'}`:loading?'正在查找同系列作品…':''}</span><button className="btn subtle season-overview-refresh" aria-label="刷新季信息" disabled={loading} onClick={()=>void load(true)}><RefreshCw size={14} className={loading?'spin':''}/>{loading?'刷新中…':'刷新'}</button></div>
    {incomplete&&<p className="season-overview-hint season-overview-warning" role="status">{overview.warning?.trim()||'部分季暂未补齐，可刷新重试。'}</p>}
    {error&&<div className="season-overview-error" role="status"><span>{showCards?'刷新暂未完成，已保留当前季列表。':'季信息暂未加载，当前剧集可以正常播放。'}</span><button className="btn subtle" disabled={loading} onClick={()=>void load(true)}><RefreshCw size={14}/>重试</button></div>}
    {showCards?<div className="season-overview-grid">{rows.map(item=><button key={item.series.id} className={`season-overview-card ${item.series.id===series.id?'selected':''}`} disabled={disabled||item.series.totalEpisodes<=0} aria-busy={pendingId===item.series.id} aria-current={item.series.id===series.id?'true':undefined} aria-label={`${action==='play'?'播放':'查看'}第 ${item.season} 季：${item.series.title}，${item.series.totalEpisodes>0?`共 ${item.series.totalEpisodes} 集`:'即将上线'}`} onClick={()=>{if(item.series.totalEpisodes>0&&(item.series.id!==series.id||pendingId))onSelect({...item.series,seasonIndex:item.season});}}><Poster cover={item.series.cover} title={item.series.title}/><span><small>第 {item.season} 季 {item.series.id===series.id&&<Check size={12}/>}</small><strong>{item.series.title}</strong><em>{item.series.totalEpisodes>0?`${item.series.totalEpisodes} 集`:'即将上线'}{item.series.id===series.id&&action==='play'&&item.series.totalEpisodes>0?' · 当前播放':''}{pendingId===item.series.id?' · 正在准备…':''}</em></span>{pendingId===item.series.id?<LoaderCircle size={15} className="spin"/>:<ChevronRight size={15}/>}</button>)}</div>:!error&&(overview?.status==='ambiguous'?<p className="season-overview-hint">同系列存在不同版本，暂未自动合并季信息。</p>:<div className="season-overview-loading" role="status"><span className="spinner"/>查找全部季及集数…</div>)}
  </section>;
}
