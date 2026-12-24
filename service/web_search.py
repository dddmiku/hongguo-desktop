"""Anonymous official website search; titles are candidates, never season links.

参考桌面搜索建议：筛选真实作品 ID → 投影标签与显式季数 → 返回公开条目。
_rows(value, key) 接收现有搜索结果，沿用 requests 和 rank_metadata，不触发附加请求。
"""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
import hashlib
import re
import threading
import time
import requests
from urllib.parse import urlsplit
import network
from rank_metadata import season_summary

ORIGIN='https://hongguoduanju.com'

class WebSearchError(RuntimeError):
    pass

class WebPlaybackError(RuntimeError):
    def __init__(self,code,message):
        self.code=code
        super().__init__(message)

class OfficialWebSearch:
    _SNAPSHOT_TTL=60
    _SNAPSHOT_QUERIES=32
    _SNAPSHOT_ROWS=128

    def __init__(self, transport=None):
        self.transport=transport
        self.local=threading.local()
        self._snapshot_lock=threading.RLock()
        self._snapshots=OrderedDict()
        self._snapshot_sequence=0
        self._snapshot_active={}
        self._play_info_denied={}
        self._force_fallback=False
        self.last_play_info_denied=False

    def set_fallback_first(self, enabled=True):
        self._force_fallback=bool(enabled)

    def reset_fallback_state(self):
        with self._snapshot_lock:
            self._play_info_denied.clear()
            self._force_fallback=False
            self.last_play_info_denied=False

    def _get(self,path,query):
        query=str(query or '').strip()
        if not 1<=len(query)<=80 or any(ord(char)<32 for char in query):
            raise ValueError('搜索关键词格式不正确')
        if self.transport:
            value=self.transport(path,{'aid':'8662','query':query})
        else:
            session=getattr(self.local,'session',None)
            if session is None:
                session=requests.Session();network.configure_session(session)
                session.headers.update({'User-Agent':'Mozilla/5.0','Referer':ORIGIN+'/'})
                self.local.session=session
            for attempt in range(2):
                response=None
                try:
                    response=session.get(ORIGIN+path,params={'aid':'8662','query':query},timeout=(4,6),allow_redirects=False)
                    if response.status_code!=200 or len(response.content)>2*1024*1024:
                        raise WebSearchError('官网搜索暂时不可用')
                    if response.content==b'':
                        if attempt==0:continue
                        raise WebSearchError('官网搜索暂时不可用')
                    value=response.json()
                    break
                except (requests.RequestException,ValueError):
                    raise WebSearchError('官网搜索暂时不可用') from None
                finally:
                    if response is not None:response.close()
        if not isinstance(value,dict) or value.get('code') not in (None,0):
            raise WebSearchError('官网搜索暂时不可用')
        return value

    @staticmethod
    def _rows(value,key):
        rows=value.get(key)
        if not isinstance(rows,list):raise WebSearchError('官网搜索结果格式异常')
        result=[];seen=set()
        for item in rows[:100]:
            if not isinstance(item,dict):continue
            video=item.get('video_data')
            if isinstance(video,list):video=video[0] if video else None
            if not isinstance(video,dict):continue
            sid=str(video.get('series_id') or '')
            title=str(video.get('series_title') or '')
            # Text-only keyword suggestions can mention an unreleased season.
            # Without a real series ID it must not appear as a playable result.
            if not re.fullmatch(r'\d{8,24}',sid) or not title.strip() or sid in seen:continue
            seen.add(sid)
            result.append({**season_summary(video), 'series_id':sid,'title':title[:200],
                           'cover':str(video.get('series_cover') or '')[:3000],
                           'episode_cnt':video.get('episode_cnt',0),
                           'intro':str(video.get('series_intro') or '')[:2000],
                           'category':video.get('category') or [],'score':video.get('score') or ''})
        return result

    def _prune_snapshots(self,now):
        for query,state in list(self._snapshots.items()):
            self._prune_sources(state,now)
            if not state['sources']:del self._snapshots[query]

    @staticmethod
    def _prune_sources(state,now):
        for source,(expires,_rows) in list(state['sources'].items()):
            if expires<=now:del state['sources'][source]

    def _begin_candidates(self,query):
        with self._snapshot_lock:
            self._prune_snapshots(time.monotonic())
            state=self._snapshot_active.get(query)
            if state is None:
                state=self._snapshots.get(query)
                if state is None:state={'sources':{},'versions':{},'empty_version':0,'pending':0}
                self._snapshot_active[query]=state
            state['pending']+=1
            self._snapshot_sequence+=1
            return state,self._snapshot_sequence

    def _end_candidates(self,query,state):
        with self._snapshot_lock:
            state['pending']-=1
            if not state['pending']:self._snapshot_active.pop(query,None)

    def _remember_candidates(self,query,source,rows,state,sequence):
        # Only public candidate metadata lives in memory, never session state or
        # cover URLs. Keep a private copy before applying the caller's UI limit.
        snapshot=deepcopy(rows[:self._SNAPSHOT_ROWS])
        for row in snapshot:row['cover']=''
        with self._snapshot_lock:
            now=time.monotonic()
            self._prune_snapshots(now)
            # An active query can have been evicted from the bounded LRU while
            # another route is still pending. Never resurrect its expired rows.
            self._prune_sources(state,now)
            versions=state['versions']
            if sequence<max(versions.get(source,0),state['empty_version']):return
            # Empty results affect both sources. A late older empty response
            # cannot erase a newer success from either route.
            if not rows and sequence<max(versions.values(),default=0):return
            sources=state['sources']
            # A valid empty response replaces this route and invalidates older
            # sibling-route rows. A later live success can populate them again.
            if not rows:
                sources.clear()
                state['empty_version']=sequence
            versions[source]=sequence
            sources[source]=(now+self._SNAPSHOT_TTL,snapshot)
            self._snapshots[query]=state
            self._snapshots.move_to_end(query)
            while len(self._snapshots)>self._SNAPSHOT_QUERIES:self._snapshots.popitem(last=False)

    def _cached_candidates(self,query):
        with self._snapshot_lock:
            self._prune_snapshots(time.monotonic())
            state=self._snapshots.get(query)
            if state is None:return None
            sources=state['sources']
            self._snapshots.move_to_end(query)
            result=[];seen=set()
            # Merge only after both live routes fail. Full-result metadata wins
            # duplicate IDs; each route has its own expiry and replacement.
            for source in ('result','suggestion'):
                if source not in sources:continue
                for row in sources[source][1]:
                    if row['series_id'] in seen:continue
                    seen.add(row['series_id']);result.append(row)
                    if len(result)>=self._SNAPSHOT_ROWS:return deepcopy(result)
            return deepcopy(result)

    def _candidate_rows(self,query,source):
        path,key=(('/api/search/result','searchList') if source=='result' else
                  ('/api/search/suggestion','suggestionList'))
        query=str(query or '').strip()
        state,sequence=self._begin_candidates(query)
        try:
            rows=self._rows(self._get(path,query),key)
            self._remember_candidates(query,source,rows,state,sequence)
            return rows
        finally:
            self._end_candidates(query,state)

    def suggestions(self,query,max_items=8):
        return self._candidate_rows(query,'suggestion')[:max(1,min(8,int(max_items)))]

    def search(self,query,max_items=40):
        return self._candidate_rows(query,'result')[:max(1,min(40,int(max_items)))]

    def candidates(self,query):
        """Return a bounded full-result discovery set for season recovery.

        ``suggestionList`` is intentionally tiny (normally eight rows) and is
        designed for autocomplete, not enumerating a multi-season family.
        SeasonResolver verifies every candidate against official metadata. Use
        full results first, then probe missing indexes within an observed family
        range; never guess an unobserved future season or claim completeness.
        """
        from seasons import parse_season_title
        from search import title_key
        query=str(query or '').strip()
        try:
            result=self.search(query,max_items=40)
        except WebSearchError:
            try:
                result=self._candidate_rows(query,'suggestion')[:40]
            except WebSearchError:
                cached=self._cached_candidates(query)
                if cached is None:raise
                return cached
        base=parse_season_title(query)
        if not base.safe:return result
        stem=base.base if base.explicit else query
        family=title_key(base.base)
        def indexes():
            return {parsed.index for row in result
                    if (parsed:=parse_season_title(row['title'])).safe
                    and title_key(parsed.base)==family}
        observed=indexes()
        if not observed:return result
        # A website suggestion can expose season 19 while omitting 9/13/17.
        # Bound both request count and elapsed time below the UI's 90s budget.
        upper=max(observed)
        seen={row['series_id'] for row in result}
        deadline=time.monotonic()+20
        attempts=0
        digits='零一二三四五六七八九'
        def chinese(number):
            return (digits[number] if number<10 else
                    (digits[number//10] if number>=20 else '')+'十'+(digits[number%10] if number%10 else ''))
        def probe(target):
            nonlocal attempts
            if len(target)>80:return True
            if attempts>=16 or time.monotonic()>=deadline or len(result)>=128:return False
            attempts+=1
            try:
                additional=self._candidate_rows(target,'suggestion')
            except WebSearchError:
                return True
            for row in additional:
                parsed=parse_season_title(row['title'])
                if not parsed.safe or title_key(parsed.base)!=family:continue
                if row['series_id'] not in seen:
                    result.append(row);seen.add(row['series_id'])
                    if len(result)>=128:break
            return True
        # Freeze the first pass: an unverified same-title hit from another album
        # must not suppress the exact probe of another initially missing index.
        missing=[number for number in range(1,upper+1) if number not in observed]
        for number in missing:
            if not probe(stem+'第'+chinese(number)+'季'):return result
        # Suggestion ranking can omit even the exact requested season. Retry only
        # unresolved initial holes with alternate query shapes, within the same
        # total count/time budget; never broaden the family identity check.
        short=re.split(r'[,，:：?？]',stem,maxsplit=1)[0].strip()
        styles=([(short,True)] if short!=stem and len(short)>=3 else [])+[(stem,False)]
        for base_query,use_chinese in styles:
            for number in missing:
                if number in indexes():continue
                label=chinese(number) if use_chinese else str(number)
                if not probe(base_query+'第'+label+'季'):return result
        return result

    def playback_tracks(self,vid,series_id,episode,quality,cancelled=None,*,session=None):
        """Read this exact episode; anonymous web denial does not prove app entitlement."""
        if not re.fullmatch(r'\d{8,24}',str(vid)) or not re.fullmatch(r'\d{8,24}',str(series_id)):
            raise ValueError('播放参数不正确')
        def check():
            if cancelled and cancelled():raise WebPlaybackError('MEDIA_CANCELLED','已取消播放准备')
        credentials=session or {}
        headers={'User-Agent':'Mozilla/5.0','Referer':ORIGIN+'/player/'+str(series_id),'Origin':ORIGIN}
        if credentials.get('cookie'):headers['Cookie']=credentials['cookie']
        if credentials.get('token'):headers['x-tt-token']=credentials['token']
        for item in str(credentials.get('cookie') or '').split(';'):
            name,_,value=item.strip().partition('=')
            if name=='passport_csrf_token':headers['x-tt-passport-csrf-token']=value
        cred_key=hashlib.sha256(f"{credentials.get('cookie') or ''}\0{credentials.get('token') or ''}".encode('utf-8')).hexdigest()
        with self._snapshot_lock:
            prefer_fallback=self._force_fallback or self._play_info_denied.get(cred_key,0.0)>time.monotonic()
        paths=('/api/video/protected/fallback-play-info','/api/video/protected/play-info') if prefer_fallback else ('/api/video/protected/play-info','/api/video/protected/fallback-play-info')
        tracks=[];seen=set()
        play_info_unusable=False
        for path in paths:
            check()
            is_play_info=path.endswith('/play-info')
            tracks_before=len(tracks)
            body={'item_id':str(vid)}
            if path.endswith('/play-info'):body.update(series_id=str(series_id),definition=quality if quality!='auto' else '720p')
            try:
                client=requests.Session();network.configure_session(client)
                with client:
                    response=client.post(ORIGIN+path,params={'aid':'8662'},json=body,headers=headers,timeout=(4,8),allow_redirects=False)
                # The anonymous website route can reject this desktop request
                # for web-session, anti-bot or client-policy reasons. A generic
                # HTTP 401/403 does not establish that this episode is locked
                # in the user's signed-in mobile app.
                if response.status_code in (401,403):
                    continue
                if response.status_code!=200 or len(response.content)>1024*1024:continue
                value=response.json();check()
                if not isinstance(value,dict) or value.get('base_resp',{}).get('StatusCode') not in (None,0):continue
                playable=value.get('legacy_play_info') or value
                if not isinstance(playable,dict):continue
                address=str(playable.get('main_url') or '')
                parsed=urlsplit(address)
                host=parsed.hostname or ''
                # Authorization stays within official search/playback and first-party VOD hosts.
                if parsed.scheme!='https' or parsed.username or parsed.password or not any(
                    host==domain or host.endswith('.'+domain) for domain in ('qznovelvod.com','snssdk.com','bytevod.com','bytedance.com','douyinvod.com','bytecdn.cn')):continue
                try:
                    dimensions=[int(playable.get(key) or 0) for key in ('width','height')]
                    dimensions=[value for value in dimensions if value>0]
                    short=min(dimensions) if dimensions else 0
                    actual=360 if short<=360 else 480 if short<=480 else 540 if short<=540 else 720 if short<=720 else 1080
                except (ValueError,TypeError):actual=720
                if address not in seen:
                    seen.add(address)
                    tracks.append({'video_meta':{'definition':str(actual)+'p','codec_type':'h264','size':0},
                         'main_url':address,'encrypt_info':{'encrypt':False},'_official_channel':'website'})
            except (requests.RequestException,ValueError,TypeError):continue
            finally:
                if is_play_info and len(tracks)==tracks_before:
                    play_info_unusable=True
            if tracks and prefer_fallback and path.endswith('/fallback-play-info'):
                break
        check()
        if tracks:
            with self._snapshot_lock:
                if not prefer_fallback:
                    if play_info_unusable:
                        self._play_info_denied[cred_key]=time.monotonic()+180.0
                    else:
                        self._play_info_denied.pop(cred_key,None)
                self.last_play_info_denied=bool(play_info_unusable or prefer_fallback)
            return tracks
        raise WebPlaybackError('WEB_PLAYBACK_UNAVAILABLE','官网播放线路暂时不可用，请重试当前集')
