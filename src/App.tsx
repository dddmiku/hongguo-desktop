/**
 * 红果桌面应用外壳。参考 现有 App 切页、详情和续播交互。
 * 恢复片单 → 打开详情或播放 → 季数跨入口共享，切换账号时清空当次缓存。
 * 依赖 React、NativeBridge 和 seasonStore，启动参数不变。
 */
import { CurrentSeason, SeasonCount } from './components/SeasonCount';
import { seasonStore } from './season-store';
import { ArrowLeft, ArrowRight, ArrowUp, Bookmark, Check, ChevronRight, Clock3, Compass, Heart, Layers3, LoaderCircle, Maximize2, Minus, Play, RefreshCw, Settings2, ShieldCheck, Sparkles, Trash2, Trophy, UserRound, X } from 'lucide-react';
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import type { Genre, HistoryItem, Library, Series, SeriesDetail, Session, Settings as Preferences, UpdateCheckSnapshot, UpdateInfo } from '../shared/contracts';
import Catalog from './components/Catalog';
import type { CatalogPage } from './components/Catalog';
import Account from './components/Account';
import Settings from './components/Settings';
import History from './components/History';
import Favorites from './components/Favorites';
import { continueWatching, continueWatchingLabel, detailPlaybackLabel, historyPlaybackTarget } from './history-query';
import { Dialog, Empty, Failure, Loading, Poster, message } from './components/ui';
import { clearPrivateCatalogs } from './catalog-cache';
import {mediaPreload} from './playback/MediaPreload';
import PlaybackPlaceholder from './components/PlaybackPlaceholder';
import SeasonOverview from './components/SeasonOverview';
import DetailMetadata from './components/DetailMetadata';
import SearchBox from './components/SearchBox';
import { applyDetailEnrichment, mergeSeriesDetail } from './detail-metadata';
import brandIcon from '../assets/brand.png';
const loadPlayer=()=>import('./components/Player');
const Player = lazy(loadPlayer);

type Page = CatalogPage | 'favorites' | 'history' | 'account' | 'settings';
const defaults: Preferences = { theme: 'dark', quality: 'auto', rate: 1, autoplay: true, volume: .8, cacheGB: 4, closeToTray: true, bossKey: 'Ctrl+Shift+B', proxyMode: 'direct', contentGender: 'all', autoCheckUpdate: true };
const emptyLibrary: Library = { history: [], favorites: [] };
const nav = [{ id: 'discover', title: '发现', icon: Compass }, { id: 'recommend', title: '为你推荐', icon: Sparkles }, { id: 'rank', title: '排行榜', icon: Trophy }, { id: 'browse', title: '探索片库', icon: Layers3 }];

export default function App() {
  const [page, setPage] = useState<Page>('discover'), [genre, setGenre] = useState<Genre>('short_play');
  const [query, setQuery] = useState('');
  const [settings, setSettings] = useState<Preferences>(defaults), [library, setLibrary] = useState<Library>(emptyLibrary);
  const [booting, setBooting] = useState(true), [bootError, setBootError] = useState(''), [syncing, setSyncing] = useState(false), [toast, setToast] = useState('');
  const [updateState, setUpdateState] = useState<UpdateCheckSnapshot | null>(null);
  const windowVisible = useRef(true);
  const pageRef = useRef(page);
  const pendingUpdateAnnouncement = useRef<UpdateInfo | null>(null);
  pageRef.current = page;
  const [detail, setDetail] = useState<SeriesDetail | null>(null), [detailId, setDetailId] = useState(''), [detailError, setDetailError] = useState(''), [detailLoading, setDetailLoading] = useState(false), [episodeLimit, setEpisodeLimit] = useState(120);
  const [play, setPlay] = useState<{ key:number;detail: SeriesDetail; episode: number; position?: number } | null>(null), [selectedHistory, setSelectedHistory] = useState<HistoryItem | undefined>();
  const playVisibleRef = useRef(false);
  const playbackSequence=useRef(0);
  const [playVisible, setPlayVisible] = useState(false);
  playVisibleRef.current = playVisible;
  const [backToTop, setBackToTop] = useState(false);
  const [historyRevision, setHistoryRevision] = useState(0);
  const lastVisibleLibrary = useRef(library);
  const [drawer, setDrawer] = useState(false);
  const preloadTimer=useRef<ReturnType<typeof setTimeout>|undefined>(undefined);
  const [session, setSession] = useState<Session | null>(null);
  const account = useRef({ key: 'local' });
  const sessionRevision = useRef(0);
  const requests = useRef(0), toggling = useRef(new Set<string>()), latestSettings = useRef(settings), scroll = useRef<HTMLDivElement>(null), search = useRef<HTMLInputElement>(null);
  const retryDetail = useRef<() => void>(undefined);
  const scrollPositions = useRef(new Map<string, number>()), restoringScroll = useRef(false), listWasHidden = useRef(false);
  const contentKey = `${page}:${page === 'search' ? query : ''}:${genre}`;
  const notify = useCallback((text: string) => setToast(text), []);
  const refreshLibrary = useCallback(async () => {
    const identity = account.current;
    const current = await window.hongguo.getLibrary();
    if (identity === account.current) setLibrary(current);
  }, []);
  const applySession = useCallback((value: Session) => {
    const key = value.loggedIn ? value.uid || 'local' : 'local';
    setSession(value);
    if (key === account.current.key) return;
    account.current = { key };
    requests.current++;
    retryDetail.current = undefined;
    clearTimeout(preloadTimer.current);
    toggling.current.clear();
    clearPrivateCatalogs();
    seasonStore.clear();
    mediaPreload(window.hongguo).clear();
    setLibrary(emptyLibrary);
    setSelectedHistory(undefined);
    setDetailId('');
    setDetail(null);
    setDetailError('');
    setDetailLoading(false);
    setDrawer(false);
    setPlay(null);
    setPlayVisible(false);
    setSyncing(false);
    void refreshLibrary().catch(error => notify(message(error)));
  }, [notify, refreshLibrary]);
  const refreshSession = useCallback(async () => {
    const revision = ++sessionRevision.current;
    try {
      const current = await window.hongguo.request<Session>('/account/session');
      if (revision === sessionRevision.current) applySession(current);
    } catch { /* Offline libraries remain usable without an account request. */ }
  }, [applySession]);
  useEffect(()=>window.hongguo?.onLibrary(setLibrary),[]);
  useEffect(()=>window.hongguo?.onSettings(setSettings),[]);
  useEffect(() => {
    let active = true;
    window.hongguo?.getUpdateState?.().then(state => { if (active) setUpdateState(state); }).catch(() => {});
    const unsubscribe = window.hongguo?.onUpdateState?.(state => { if (active) setUpdateState(state); });
    return () => { active = false; unsubscribe?.(); };
  }, []);
  useEffect(() => {
    const offVisibility = window.hongguo?.onVisibility?.(visible => {
      windowVisible.current = visible;
      if (!visible) return;
      const pending = pendingUpdateAnnouncement.current;
      pendingUpdateAnnouncement.current = null;
      if (pending && pageRef.current !== 'settings') notify(`发现新版本 ${pending.version}，可前往设置查看更新`);
    });
    const offAnnouncement = window.hongguo?.onUpdateAnnouncement?.(announcement => {
      if (announcement.native) return;
      if (!windowVisible.current) {
        pendingUpdateAnnouncement.current = announcement.info;
        return;
      }
      if (pageRef.current !== 'settings') notify(`发现新版本 ${announcement.info.version}，可前往设置查看更新`);
    });
    return () => { offVisibility?.(); offAnnouncement?.(); };
  }, [notify]);
  useEffect(() => window.hongguo?.onUpdateOpen?.(() => {
    if (playVisibleRef.current) return;
    setDrawer(false);
    setDetailId('');
    setPage('settings');
  }), []);
  useEffect(() => window.hongguo?.onSession(value => {
    sessionRevision.current++;
    applySession(value);
  }), [applySession]);
  useEffect(() => {
    // A hidden history page can hold many loaded pages. Consume progress updates
    // together when it becomes visible, keeping its filters and cursor alive.
    if (playVisible || lastVisibleLibrary.current === library) return;
    lastVisibleLibrary.current = library;
    setHistoryRevision(value => value + 1);
  }, [library, playVisible]);
  useEffect(() => { if (window.hongguo) void refreshSession(); }, [refreshSession]);
  useEffect(() => () => { clearTimeout(preloadTimer.current); if (window.hongguo) mediaPreload(window.hongguo).clear(); }, []);
  useEffect(()=>{
    const online=()=>{void window.hongguo?.setOnline?.(navigator.onLine).catch(()=>{});};
    online();window.addEventListener('online',online);window.addEventListener('offline',online);
    return()=>{window.removeEventListener('online',online);window.removeEventListener('offline',online);};
  },[]);
  const boot = useCallback(async () => {
    setBooting(true); setBootError('');
    const identity = account.current;
    try { const [preferences, local] = await Promise.all([window.hongguo.getSettings(), window.hongguo.getLibrary()]); setSettings(preferences); latestSettings.current = preferences; if (identity === account.current) setLibrary(local); }
    catch (e) { setBootError(message(e)); }
    finally { setBooting(false); }
  }, []);
  useEffect(() => { if (!window.hongguo) { setBooting(false); setBootError('桌面连接未就绪，请从红果桌面应用启动客户端。'); return; } void boot(); }, [boot]);
  useEffect(() => { latestSettings.current = settings; const system = window.matchMedia('(prefers-color-scheme: dark)'); const apply = () => { document.documentElement.dataset.theme = settings.theme === 'system' ? system.matches ? 'dark' : 'light' : settings.theme; }; apply(); system.addEventListener('change', apply); return () => system.removeEventListener('change', apply); }, [settings.theme]);
  useEffect(() => { if (!toast) return; const timer = setTimeout(() => setToast(''), 5500); return () => clearTimeout(timer); }, [toast]);
  const restoreScroll = useCallback((settled=false) => { if (!scroll.current || playVisible) return; restoringScroll.current = true; scroll.current.scrollTop = scrollPositions.current.get(contentKey) || 0; const waitingForCatalog=['discover','recommend','rank','browse','search'].includes(page);if(settled||!waitingForCatalog)requestAnimationFrame(() => { restoringScroll.current = false; }); }, [contentKey,page,playVisible]);
  const catalogReady=useCallback(()=>restoreScroll(true),[restoreScroll]);
  const backToTopVisible = !playVisible && backToTop;
  const scrollToTop = useCallback(() => {
    const node = scroll.current;
    if (!node) return;
    setBackToTop(false);
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    node.scrollTo({ top: 0, behavior: reduce ? 'auto' : 'smooth' });
  }, []);
  useEffect(() => {
    if (playVisible) { setBackToTop(false); return; }
    const frame = requestAnimationFrame(() => setBackToTop((scroll.current?.scrollTop || 0) > 480));
    return () => cancelAnimationFrame(frame);
  }, [contentKey, playVisible]);
  useLayoutEffect(() => {
    if (playVisible) { listWasHidden.current = true; return; }
    restoreScroll(listWasHidden.current);
    listWasHidden.current = false;
  }, [restoreScroll, playVisible]);
  useEffect(() => { const key = (e: KeyboardEvent) => { if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k' && !document.fullscreenElement && search.current?.getClientRects().length) { e.preventDefault(); search.current.focus(); search.current.select(); } }; document.addEventListener('keydown', key); return () => document.removeEventListener('keydown', key); }, []);
  const saveSettings = useCallback(async (patch: Partial<Preferences>) => { const saved = await window.hongguo.saveSettings(patch); latestSettings.current = saved; setSettings(saved); }, []);
  const playerLibrary = useCallback(() => { void refreshLibrary().catch(e => notify(message(e))); }, [refreshLibrary, notify]);
  const playerSeries = useCallback((value:SeriesDetail)=>setPlay(previous=>previous?{...previous,detail:value}:previous),[]);
  const playerSettings = useCallback((patch: Partial<Preferences>) => { void saveSettings(patch).catch(e => notify(message(e))); }, [saveSettings, notify]);
  // The player refreshes the library after a successful save, including async
  // saves finishing after close. Closing alone does not change the library.
  const closePlayer = useCallback(() => {
    clearTimeout(preloadTimer.current);
    mediaPreload(window.hongguo).clear();
    setPlay(null);
    setPlayVisible(false);
  }, []);
  const syncOnNavigation = useCallback(() => {
    const identity=account.current;
    if(identity.key==='local')return;
    void window.hongguo.syncLibrary({background:true}).then(result=>{
      if(identity===account.current)setLibrary(result.library);
    }).catch(()=>{});
  },[]);
  const sync = useCallback(async () => {
    if (syncing) return;
    const identity = account.current;
    setSyncing(true);
    try {
      const result = await window.hongguo.syncLibrary();
      if (identity !== account.current) return;
      setLibrary(result.library);
      notify(result.warnings.length ? result.warnings.join('；') : '观看历史与收藏已同步');
    } catch (error) {
      if (identity === account.current) notify(`同步未完成：${message(error)}，本地记录仍可查看`);
    } finally {
      if (identity === account.current) setSyncing(false);
    }
  }, [notify, syncing]);
  const afterLogin = useCallback(async () => {
    await refreshSession();
    // The main process owns the single login sync and publishes its result.
    await refreshLibrary();
  }, [refreshLibrary, refreshSession]);
  const favorite = async (series: Series) => {
    const identity = account.current;
    if (toggling.current.has(series.id)) return;
    toggling.current.add(series.id);
    try {
      const current = await window.hongguo.toggleFavorite(series);
      if (identity === account.current) setLibrary(current);
    } catch (error) {
      if (identity === account.current) notify(message(error));
    } finally {
      if (identity === account.current) toggling.current.delete(series.id);
    }
  };
  const removeHistory = async (id: string) => {
    const identity = account.current;
    const current = await window.hongguo.removeHistory(id);
    if (identity === account.current) setLibrary(current);
  };
  const closeDetail = useCallback((preservePrepared=false) => {clearTimeout(preloadTimer.current);if(!preservePrepared)mediaPreload(window.hongguo).clear();requests.current++; setDetailId(''); setDetail(null); setDetailError(''); setDetailLoading(false); }, []);
  const prepareEpisode=(value:SeriesDetail,index:number,position=0)=>{mediaPreload(window.hongguo).prepare({seriesId:value.series.id,episode:index,quality:latestSettings.current.quality,start:position,duration:value.episodes.find(item=>item.index===index)?.duration});};
  const openDetail = async (series: Series, autoplay = false, progress?: HistoryItem) => {
    void loadPlayer().catch(()=>{});
    clearTimeout(preloadTimer.current);mediaPreload(window.hongguo).clear();
    setDrawer(false);
    const remembered = progress || library.history.find(item=>item.series.id===series.id); setSelectedHistory(remembered);
    const id = ++requests.current; setDetailId(series.id); setDetail({ series, episodes: [] }); setDetailLoading(true); setDetailError(''); setEpisodeLimit(120);
    retryDetail.current = () => void openDetail(series, autoplay, remembered);
    try {
      const result = mergeSeriesDetail(series, await window.hongguo.request<SeriesDetail>(`/catalog/series/${encodeURIComponent(series.id)}`));
      if (id !== requests.current) return;
      setDetailLoading(false);
      const target = historyPlaybackTarget(result.episodes, remembered);
      if (autoplay && target) {
        prepareEpisode(result, target.episode, target.position);
        setPlay({key: ++playbackSequence.current, detail: result, episode: target.episode, position: target.position});
        setPlayVisible(true);
        setDetailId('');
      } else {
        setDetail(result);
        // 评分、剧评与主创走独立请求，不再拖住剧集列表和播放按钮。
        void window.hongguo.request<Partial<Series>>(`/catalog/series/${encodeURIComponent(series.id)}/enrichment`)
          .then(patch => { if (id === requests.current) setDetail(current => current && current.series.id === series.id ? { ...current, series: applyDetailEnrichment(current.series, patch) } : current); })
          .catch(() => {});
        if (target) preloadTimer.current = setTimeout(() => {
          if (requests.current === id) prepareEpisode(result, target.episode, target.position);
        }, 250);
      }
    }
    catch (e) { if (id === requests.current) { setDetailLoading(false); setDetailError(message(e)); } }
  };
  const prefetchDetail = useCallback((series: Series) => {
    if (detailId) return;
    // 悬停预取只命中服务端/磁盘详情缓存，不打开弹窗也不改变当前列表。
    void window.hongguo.request<SeriesDetail>(`/catalog/series/${encodeURIComponent(series.id)}`).catch(() => {});
  }, [detailId]);
  const start = (value: SeriesDetail, episode: number, position?: number) => {prepareEpisode(value,episode,position); closeDetail(true); setPlay({ key:++playbackSequence.current,detail: value, episode, position }); setPlayVisible(true); };
  const go = (next: Page) => {
    setPage(next); setPlayVisible(false); setDrawer(false); closeDetail();
    // Refresh on the click itself, including a second click on the selected tab.
    if(next==='discover'||next==='history')syncOnNavigation();
  };
  const catalogNavigate=(next:'browse'|'rank'|'recommend',nextGenre?:Genre)=>{if(nextGenre)setGenre(nextGenre);go(next);};
  const returnPlayer = () => { closeDetail(); setDrawer(false); setPlayVisible(true); };
  const closeDrawer = useCallback(() => setDrawer(false), []);
  const recent = continueWatching(library.history);
  const watchSignal = library.history.map(item => `${item.series.id}:${item.episode}:${item.position}:${item.watchedAt}`).join('|');
  const currentHistory = detail ? selectedHistory?.series.id===detail.series.id?selectedHistory:library.history.find(item => item.series.id === detail.series.id) : undefined;
  const detailTarget = detail && historyPlaybackTarget(detail.episodes, currentHistory);
  const isFavorite = detail ? library.favorites.some(item => item.id === detail.series.id) : false;
  const updateAvailable = !!updateState?.info?.available;
  const playerView = play && <div className="playback-page" hidden={!playVisible}><Suspense fallback={<PlaybackPlaceholder series={play.detail.series}/>}><Player key={play.key} detail={play.detail} initialEpisode={play.episode} initialPosition={play.position} isActive={playVisible} settings={settings} accountKey={session?.uid || 'local'} onClose={closePlayer} onSettings={playerSettings} onLibrary={playerLibrary} onSeries={playerSeries} /></Suspense></div>;
  return <div className="app-shell app-topnav">
    <main className="app-main"><header className="app-header">
      <button className="top-brand" onClick={() => go('discover')} aria-label="红果桌面首页"><img className="brand-icon" src={brandIcon} alt="" draggable={false}/><strong>红果<span>桌面</span></strong></button>
      <nav className="top-nav" aria-label="主导航">{nav.map(item => <button key={item.id} aria-label={item.title} aria-current={page === item.id && !playVisible ? 'page' : undefined} className={page === item.id && !playVisible ? 'active' : ''} onClick={() => go(item.id as Page)}><item.icon size={18} /><span>{item.title}</span></button>)}</nav>
      <div className="header-drag-space" />
      <SearchBox inputRef={search} onSearch={value=>{setQuery(value);go('search');}} onSelect={series=>void openDetail(series)}/>
      <div className="header-tools"><button className={`header-shortcut icon-button ${page === 'history' && !play ? 'active' : ''}`} title="观看历史" aria-label="观看历史" onClick={() => go('history')}><Clock3 size={19} /></button><button className={`header-shortcut icon-button ${page === 'favorites' && !play ? 'active' : ''}`} title="我的收藏" aria-label="我的收藏" onClick={() => go('favorites')}><Heart size={19} /></button><button className={`my-library-button ${drawer ? 'active' : ''}`} aria-label="我的片库" aria-expanded={drawer} onClick={() => setDrawer(value => !value)}><Bookmark size={19} /><span>我的片库</span>{library.history.length > 0 && <i />}</button><button className={`header-account icon-button ${page === 'account' ? 'active' : ''} ${session?.loggedIn ? 'signed-in' : ''}`} aria-label={session?.loggedIn ? '我的账号' : '登录账号'} title={session?.loggedIn ? `${session.nickname || '已登录'} · 账号与同步` : '登录红果账号'} onClick={() => go('account')}><UserRound size={19} />{session?.loggedIn && <i />}</button><button className={`header-settings icon-button ${page === 'settings' ? 'active' : ''} ${updateAvailable ? 'has-update' : ''}`} onClick={() => go('settings')} aria-label="设置" title={updateAvailable ? `设置 · 发现新版本 ${updateState?.info?.version}` : '设置'}><Settings2 size={19} />{updateAvailable && <i />}</button></div>
      <div className="window-buttons"><button aria-label="最小化窗口" onClick={() => void window.hongguo?.window('minimize')}><Minus size={17} /></button><button aria-label="最大化或还原窗口" onClick={() => void window.hongguo?.window('maximize')}><Maximize2 size={14} /></button><button className="window-close" aria-label="关闭窗口" onClick={() => void window.hongguo?.window('close')}><X size={19} /></button></div>
    </header>
      {play && !playVisible && <div className="playback-resume-bar"><button aria-label="返回播放" onClick={returnPlayer}><Play size={16}/><span><strong>返回播放</strong><small>{play.detail.series.title}</small><CurrentSeason series={play.detail.series}/></span><ArrowRight size={16}/></button><span>播放已暂停 · 进度保留</span><button className="icon-button" aria-label="结束播放" title="结束播放" onClick={closePlayer}><X size={16}/></button></div>}
      {/* Playback hides the current page without discarding its list, cursor or local filters. */}
      <div className="content-scroll" hidden={playVisible} ref={scroll} onScroll={e => { const top = e.currentTarget.scrollTop; if (!playVisible && !restoringScroll.current) scrollPositions.current.set(contentKey, top); setBackToTop(top > 480); }}>{booting ? <Loading text="正在打开你的片库…" /> : bootError ? <Failure text={bootError} retry={boot} /> : (['discover', 'recommend', 'rank', 'browse', 'search'].includes(page) ? <Catalog page={page as CatalogPage} query={query} genre={genre} contentGender={settings.contentGender || 'all'} onGenre={setGenre} favorites={library.favorites} history={recent} accountKey={session?.uid || 'local'} onReady={catalogReady} onOpen={(series, immediate, progress) => void openDetail(series, immediate, progress)} onFavorite={series => void favorite(series)} onPrefetch={prefetchDetail} paused={!!detailId} watchSignal={playVisible ? '' : watchSignal} onNavigate={catalogNavigate} /> : page === 'account' ? !playVisible && <Account onLibrary={afterLogin} notify={notify} /> : page === 'settings' ? !playVisible && <Settings settings={settings} onChange={saveSettings} notify={notify} updateState={updateState} /> : page === 'history' ? <History key={session?.uid || 'local'} onOpen={(series, immediate, progress)=>void openDetail(series, immediate, progress)} onRemove={removeHistory} onSync={sync} syncing={syncing} revision={historyRevision} notify={notify}/> : <Favorites key={session?.uid || 'local'} items={library.favorites} syncing={syncing} onSync={sync} watchSignal={playVisible ? '' : watchSignal} onOpen={series=>void openDetail(series)} onFavorite={series=>void favorite(series)} onDiscover={()=>go('discover')}/>)}</div>
      {!booting && !bootError && play && <div key={play.key} className="content-scroll playback-scroll" hidden={!playVisible}>{playerView}</div>}
      <button type="button" className={`back-to-top ${backToTopVisible ? 'visible' : ''}`} aria-label="回到顶部" title="回到顶部" aria-hidden={!backToTopVisible} tabIndex={backToTopVisible ? 0 : -1} onClick={scrollToTop}><ArrowUp size={16} /><span>回到顶部</span></button>
    </main>
    {drawer && <Dialog drawer title="我的片库" onClose={closeDrawer}><div className="drawer-heading"><span className="drawer-kicker">自己的片库</span><h2>我的片库</h2><p>继续观看，或者找回收藏的故事。</p></div><div className="drawer-shortcuts"><button aria-label="观看历史" onClick={() => go('history')}><Clock3 size={22} /><span><strong>观看历史</strong><small>{library.historyTotal ?? library.history.length} 部作品</small></span><ChevronRight size={16} /></button><button aria-label="我的收藏" onClick={() => go('favorites')}><Bookmark size={22} /><span><strong>我的收藏</strong><small>{library.favorites.length} 部作品</small></span><ChevronRight size={16} /></button></div><div className="drawer-section-title"><h3>接着看</h3>{library.history.length > 0 && <button aria-label="观看历史" onClick={() => go('history')}>查看全部<ArrowRight size={14} /></button>}</div>{recent.length ? <div className="drawer-history">{recent.map(item => <button key={item.series.id} onClick={() => void openDetail(item.series, true, item)} aria-label={`继续观看 ${item.series.title}`}><Poster cover={item.series.cover} title={item.series.title} /><span><strong>{item.series.title}</strong><small>{continueWatchingLabel(item)}</small></span><Play size={17} fill="currentColor" /></button>)}</div> : <Empty title={library.history.length ? '暂无可续看的剧集' : '还没有观看记录'} text={library.history.length ? '看完的剧仍保留在观看历史中。' : '看过的剧会自动保存在这里。'} />}<div className="drawer-footer"><button aria-label="我的账号" onClick={() => go('account')}><span className="drawer-account-icon"><UserRound size={21} /></span><span><strong>{session?.loggedIn ? session.nickname || '我的账号' : '登录账号'}</strong><small>{session?.loggedIn ? '已登录 · 账号与同步' : '登录后同步手机记录'}</small></span><ChevronRight size={16} /></button><button aria-label="设置" onClick={() => go('settings')}><Settings2 size={21} /><span>设置</span><ChevronRight size={16} /></button><p><ShieldCheck size={13} />本机记录 · 离线也可查看</p></div></Dialog>}
    {detailId && <Dialog title={detail?.series.title || '剧集详情'} onClose={closeDetail} wide>{!detail && !detailError ? <Loading text="正在加载剧集详情…" /> : detailError ? <Failure text={detailError} retry={() => retryDetail.current?.()} /> : detail && <><div className="detail-hero"><div className="detail-poster"><Poster cover={detail.series.cover} title={detail.series.title} /></div><div className="detail-copy"><span className="eyebrow">剧集详情</span><h2>{detail.series.title}</h2><div className="detail-meta"><SeasonCount series={detail.series} passive/><span>{detail.episodes.length || detail.series.totalEpisodes ? `全 ${detail.episodes.length || detail.series.totalEpisodes} 集` : '集数待更新'}</span></div><p>{detail.series.intro || '暂无剧情简介。'}</p>{!detail.series.cast?.length && detail.series.actors?.length > 0 && <p className="detail-cast">主演：{detail.series.actors.join('、')}</p>}<div className="detail-actions"><button className="btn primary" disabled={!detailTarget} onClick={() => detailTarget && start(detail, detailTarget.episode, detailTarget.position)}><Play size={18} fill="currentColor" />{detailTarget ? detailPlaybackLabel(detailTarget) : detailLoading ? '正在加载…' : '立即播放'}</button><button className={`btn secondary ${isFavorite ? 'favorite-saved' : ''}`} onClick={() => void favorite(detail.series)}>{isFavorite ? <Check size={17} /> : <Bookmark size={17} />}{isFavorite ? '已收藏' : '收藏'}</button></div></div></div><DetailMetadata series={detail.series} episodeCount={detail.episodes.length} />{detailLoading ? <div className="detail-loading" role="status"><LoaderCircle size={18} className="spin" /><span>正在加载剧集列表…</span></div> : <><SeasonOverview key={detail.series.id} series={detail.series} onSelect={series=>void openDetail(series)}/><div className="detail-episodes"><div className="section-heading"><h3>选集播放</h3><span>{detail.episodes.length} 集</span></div>{detail.episodes.length ? <><div className="episode-grid">{detail.episodes.slice(0, episodeLimit).map(ep => <button key={ep.index} className={currentHistory?.episode === ep.index ? 'watched' : ''} onClick={() => start(detail, ep.index)} aria-label={`播放第 ${ep.index} 集`}>{String(ep.index).padStart(2, '0')}{currentHistory?.episode === ep.index && <Play size={10} />}</button>)}</div>{episodeLimit < detail.episodes.length && <button className="btn subtle episodes-more" onClick={() => setEpisodeLimit(n => n + 120)}>显示更多集数<ArrowRight size={15} /></button>}</> : <Empty title="暂时没有可播放的剧集" text="稍后再来查看这部作品。" />}</div></>}</>}</Dialog>}
    {toast && <div className="toast" role="status"><Check size={17} /><span>{toast}</span><button aria-label="关闭提示" onClick={() => setToast('')}><X size={15} /></button></div>}
  </div>;
}
