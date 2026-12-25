/**
 * 桌面进程通信类型。参考片单元数据、SeasonOverview 及 preload。
 * 片单可携带明确总数、更新文案或多季信号；可见作品按 ID 补充，不暴露原始详情。
 * 依赖 TypeScript；旧片单与无批量查询能力的旧桥接仍可使用。
 */
import type {MediaRequestResult} from './media-request';
export type Genre = 'short_play' | 'comic_series' | 'ai_series';
export interface SeriesCast { name: string; role?: string; kind?: string; avatar?: string; }
export interface SeasonSummary {
  seasonCount?: number;
  /** True only when the service computed seasonCount from a fresh, complete family snapshot. */
  seasonVerified?: boolean;
  seasonLabel?: string;
  seasonIndex?: number;
  multiSeason?: boolean;
}
export interface Series extends SeasonSummary {
  id: string; title: string; cover: string; intro: string; totalEpisodes: number; tags: string[]; actors: string[]; score?: string;
  recommendText?: string; heatText?: string; likeText?: string; favoriteText?: string;
  expectText?: string; reserveText?: string;
  scoreCount?: number; playCount?: number; followCount?: number; diggCount?: number; hotScore?: number; commentCount?: number;
  copyright?: string; producer?: string; status?: string; premiere?: string; cast?: SeriesCast[];
}
export interface Episode { index: number; vid: string; title: string; duration?: number; }
export interface SeriesDetail { series: Series; episodes: Episode[]; }
export interface NextSeason { seriesId:string; status:'found'|'none'|'ambiguous'; season:number|null; nextSeason:number|null; next:Series|null; source:'official'|'title'|null; firstEpisode:number|null; }
export interface SeasonOverview {seriesId:string;status:'found'|'single'|'ambiguous';source:'official'|'title'|null;currentSeason:number|null;seasons:{season:number;series:Series}[];complete?:boolean;warning?:string;}
export interface HistoryItem { series: Series; episode: number; position: number; duration: number; watchedAt: number; uid: string; }
export interface WatchBadge { watched: boolean; episode: number; totalEpisodes: number; finished: boolean; season: number; watchedSeason: number; multiSeason: boolean; }
export interface WatchBadgeQuery { id: string; title: string; totalEpisodes?: number; }
export type ProxyMode = 'direct' | 'system';
export type ContentGender = 'all' | 'male' | 'female';
export interface Settings { theme: 'dark' | 'light' | 'system'; quality: string; rate: number; autoplay: boolean; volume: number; cacheGB: number; closeToTray: boolean; bossKey: string; proxyMode: ProxyMode; contentGender: ContentGender; autoCheckUpdate?: boolean; danmaku?: import('./danmaku-settings').DanmakuPreferences; }
export interface Library { history: HistoryItem[]; favorites: Series[]; historyTotal?: number; }
export interface HistoryQuery { search?: string; period?: 'all' | 'today' | 'week' | 'month'; status?: 'all' | 'unfinished' | 'finished'; cursor?: string; limit?: number; }
export interface HistoryPage { items: HistoryItem[]; total: number; nextCursor: string | null; }
export interface Session { loggedIn: boolean; uid: string; nickname: string; avatar: string; mobile: string; deviceInitializationPaused?: boolean; }
export interface QrLoginState {id:string;status:'waiting'|'scanned'|'verifying'|'confirmed'|'expired'|'cancelled'|'failed';expiresAt:number;pollAfter:number;message:string;imageDataUrl?:string;session?:Session;error?:{code:string;message:string};}
export interface Comment { id: string; text: string; nickname: string; avatar: string; likes: number; time: string; }
export interface CommentsPage { items: Comment[]; total: number; cursor: string | number; hasMore: boolean; }
export interface DanmakuItem { id: string; text: string; time: number; }
export interface DanmakuPage { items: DanmakuItem[]; start: number; end: number; hasMore: boolean; seriesId: string; vid: string; source: 'mobile'; }
export interface MediaSession { id: string; url: string; phase: 'preparing' | 'ready' | 'complete' | 'error' | 'cancelled'; error?: string; errorCode?: string; cached?: boolean; quality?: string; duration?: number; delivery?: 'remux' | 'transcode'; videoCodec?: string; }
export interface CacheStatus { bytes: number; limit: number; entries: number; active: number; }
export interface Health { ok: boolean; version: string; signer: boolean; error?: string; }
export interface PlaybackProgress { series: Series; episode: number; position: number; duration: number; expectedUid?: string; }
export interface UpdateHot { protocol: number; version: string; url: string; sha256: string; size: number; }
export interface UpdateInfo {
  available: boolean; version: string; notes: string; url: string; sha256: string;
  size?: number; hot?: UpdateHot; fullRequired?: boolean; fullReason?: string;
}
export interface UpdateAnnouncement { info: UpdateInfo; native: boolean; }
export interface UpdateCheckSnapshot {
  info: UpdateInfo | null;
  checkedAt: number;
  nextCheckAt: number;
  blockedUntil: number;
  checking: boolean;
}
export interface UpdateTask { phase: string; downloaded: number; total: number; error?: string; hot?: boolean; }
export interface NativeBridge {
  bootReady?(): void;
  mediaRequestResult<T>(path:string,options?:{method?:string;body?:unknown;timeout?:number}):Promise<MediaRequestResult<T>>;
  request<T>(path: string, options?: { method?: string; body?: unknown; timeout?: number }): Promise<T>;
  getSettings(): Promise<Settings>; saveSettings(value: Partial<Settings>): Promise<Settings>;
  getLibrary(): Promise<Library>; saveProgress(value: PlaybackProgress): Promise<void>;
  getHistory(query?: HistoryQuery): Promise<HistoryPage>;
  historyBadges(items: WatchBadgeQuery[]): Promise<Record<string, WatchBadge>>;
  seasonSummaries?(ids: string[]): Promise<Record<string, SeasonSummary>>;
  toggleFavorite(series: Series, desired?: boolean): Promise<Library>; removeHistory(id: string): Promise<Library>;
  syncLibrary(options?:{background?:boolean}): Promise<{ library: Library; warnings: string[] }>;
  setOnline(online:boolean):Promise<void>;
  recordPlaybackDiagnostics(snapshot:PlaybackTraceSnapshot):Promise<void>;
  window(action: 'minimize' | 'maximize' | 'close' | 'quit' | 'fullscreen' | 'exitfullscreen' | 'pip' | 'exitpip'): Promise<void | boolean>;
  openExternal(url: string): Promise<void>; exportDiagnostics(): Promise<string>;
  checkUpdate(): Promise<UpdateInfo>; downloadUpdate(info: UpdateInfo): Promise<void>;
  getUpdateState?(): Promise<UpdateCheckSnapshot>;
  onUpdate(callback: (task: UpdateTask) => void): () => void;
  onUpdateState?(callback: (state: UpdateCheckSnapshot) => void): () => void;
  onUpdateAnnouncement?(callback: (announcement: UpdateAnnouncement) => void): () => void;
  onUpdateOpen?(callback: () => void): () => void;
  onVisibility(callback: (visible: boolean) => void): () => void;
  onShutdown(callback: () => Promise<void>): () => void;
  onLibrary(callback: (library: Library) => void): () => void;
  onSettings(callback: (settings: Settings) => void): () => void;
  onSession(callback: (session: Session) => void): () => void;
}
declare global { interface Window { hongguo: NativeBridge; } }
import type {PlaybackTraceSnapshot} from './playback-diagnostics';
