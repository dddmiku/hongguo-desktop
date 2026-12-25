"""Runtime playback routing manifest validates source, TTL, routes and fallback."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
import urllib.error
from unittest.mock import patch
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'service'))
from api_runtime_config import (
    BUILTIN_PLAYBACK_ROUTES, MANIFEST_CDN_URLS, MANIFEST_SOURCES, MANIFEST_URL,
    _open_manifest, _record_metadata, cached_playback_config, load_playback_config, load_playback_hosts,
)


class ApiRuntimeConfigTests(unittest.TestCase):
    def setUp(self):
        self.work=ROOT/'_work/api-runtime-config-tests'
        self.work.mkdir(parents=True,exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(prefix='manifest-',dir=self.work)
        self.addCleanup(self.temp.cleanup)
        self.data=Path(self.temp.name)
        self.builtin=['api5-normal-sinfonlineb.fqnovel.com','api5-normal-sinfonlinea.fqnovel.com']

    @staticmethod
    def response(value,url=MANIFEST_URL,status=200,headers=None):
        response=Mock();response.status=status;response.geturl.return_value=url
        response.read.return_value=json.dumps(value).encode()
        response.headers=headers or {}
        response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
        return response

    @staticmethod
    def routes():
        return [
            {'id':'single','kind':'single','method':'POST','path':'/novel/player/video_model/v2/'},
            {'id':'player','kind':'player_bucket','method':'POST','path':'/novel/player/multi_video_model/player/v2'},
        ]

    def test_remote_manifest_prioritizes_verified_playback_mirrors_and_caches(self):
        opener=Mock(return_value=self.response({'schemaVersion':1,'revision':7,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com']}))
        hosts=load_playback_hosts(self.data,self.builtin,opener=opener,now=1000)
        self.assertEqual(hosts,self.builtin[:0]+['api5-normal-sinfonlinec.fqnovel.com']+self.builtin)
        self.assertEqual(opener.call_count,1)
        cache=json.loads((self.data/'api-host-cache.json').read_text(encoding='utf-8'))
        self.assertEqual(cache['revision'],7)
        self.assertEqual(cache['fetchedAt'],1000)

    def test_fresh_cache_skips_network_and_expired_cache_falls_back_when_offline(self):
        (self.data/'api-host-cache.json').write_text(json.dumps({'schemaVersion':1,'revision':3,'fetchedAt':900,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com']}),encoding='utf-8')
        opener=Mock(side_effect=OSError('offline'))
        self.assertEqual(load_playback_hosts(self.data,self.builtin,opener=opener,now=1000)[0],'api5-normal-sinfonlinec.fqnovel.com')
        opener.assert_not_called()
        hosts=load_playback_hosts(self.data,self.builtin,opener=opener,now=1000+7*60*60)
        self.assertEqual(hosts[0],'api5-normal-sinfonlinec.fqnovel.com')
        self.assertEqual(opener.call_count,len(MANIFEST_SOURCES))
        self.assertEqual([call.args[0] for call in opener.call_args_list],
                         [url for url,_conditional in MANIFEST_SOURCES])

    def test_untrusted_domains_duplicates_and_malformed_manifest_are_rejected(self):
        payload={'schemaVersion':1,'revision':4,'playbackHosts':['attacker.example','127.0.0.1','api5-normal-sinfonlinec.fqnovel.com','api5-normal-sinfonlinec.fqnovel.com']}
        opener=Mock(return_value=self.response(payload))
        hosts=load_playback_hosts(self.data,self.builtin,opener=opener,now=1000)
        self.assertEqual(hosts,self.builtin)
        self.assertFalse((self.data/'api-host-cache.json').exists())

    def test_redirects_away_from_the_pinned_manifest_host_are_rejected(self):
        opener=Mock(return_value=self.response({'schemaVersion':1,'revision':9,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com']},'https://evil.example/manifest'))
        hosts=load_playback_hosts(self.data,self.builtin,opener=opener,now=1000)
        self.assertEqual(hosts,self.builtin)
        self.assertFalse((self.data/'api-host-cache.json').exists())

    def test_redirect_to_an_unrelated_path_on_the_manifest_host_is_rejected(self):
        opener=Mock(return_value=self.response({'schemaVersion':1,'revision':9,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com']},'https://raw.githubusercontent.com/other/repo/main/manifest.json'))
        hosts=load_playback_hosts(self.data,self.builtin,opener=opener,now=1000)
        self.assertEqual(hosts,self.builtin)
        self.assertFalse((self.data/'api-host-cache.json').exists())

    def test_manifest_updates_route_order_profile_and_refresh_window(self):
        payload={
            'schemaVersion':1,'revision':8,'refreshSeconds':300,
            'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
            'playbackRoutes':self.routes(),
            'playbackProfile':{
                'versionCode':'75132','versionName':'7.5.1.32',
                'headers':{'lc':'101','x-vc-bdturing-sdk-version':'4.0.3.cn'},
            },
        }
        opener=Mock(return_value=self.response(payload,headers={'ETag':'"route-8"'}))
        config=load_playback_config(self.data,self.builtin,opener=opener,now=1000)
        self.assertEqual(config['playbackHosts'][0],'api5-normal-sinfonlinec.fqnovel.com')
        self.assertEqual(config['playbackRoutes'],self.routes())
        self.assertEqual(config['playbackProfile']['versionCode'],'75132')
        self.assertEqual(config['playbackProfile']['headers']['lc'],'101')
        self.assertEqual(config['refreshSeconds'],300)
        cache=json.loads((self.data/'api-host-cache.json').read_text(encoding='utf-8'))
        self.assertEqual(cache['playbackRoutes'],self.routes())
        self.assertEqual(cache['playbackProfile']['versionName'],'7.5.1.32')
        self.assertEqual(cache['etag'],'"route-8"')
        opener.reset_mock()
        self.assertEqual(load_playback_config(self.data,self.builtin,opener=opener,now=1299)['playbackRoutes'],self.routes())
        opener.assert_not_called()
        load_playback_config(self.data,self.builtin,opener=opener,now=1301)
        opener.assert_called_once()

    def test_invalid_route_or_profile_rejects_whole_manifest_and_keeps_cache(self):
        valid={'schemaVersion':1,'revision':3,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
               'playbackRoutes':self.routes(),'playbackProfile':{'versionCode':'75132','versionName':'7.5.1.32'}}
        load_playback_config(self.data,self.builtin,opener=Mock(return_value=self.response(valid)),now=1000)
        invalid_cases=[
            {'schemaVersion':1,'revision':4,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
             'playbackRoutes':[{'id':'x','kind':'unknown','method':'POST','path':'/novel/player/x'}]},
            {'schemaVersion':1,'revision':4,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
             'playbackRoutes':[{'id':'x','kind':'single','method':'POST','path':'https://evil.example/x'}]},
            {'schemaVersion':1,'revision':4,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
             'playbackRoutes':[{'id':'x','kind':'single','method':'POST','path':'/novel/player/x?token=1'}]},
            {'schemaVersion':1,'revision':4,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
             'playbackRoutes':[]},
            {'schemaVersion':1,'revision':4,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
             'playbackProfile':{'headers':{'user-agent':'attacker'}}},
            {'schemaVersion':1,'revision':4,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
             'playbackProfile':{'versionCode':'75132','versionName':'7.5.1.32','headers':{'lc':'101\r\nX: y'}}},
        ]
        for index,payload in enumerate(invalid_cases):
            with self.subTest(index=index):
                opener=Mock(return_value=self.response(payload))
                config=load_playback_config(self.data,self.builtin,opener=opener,now=2000)
                self.assertEqual(config['revision'],3)
                self.assertEqual(config['playbackRoutes'],self.routes())
                cache=json.loads((self.data/'api-host-cache.json').read_text(encoding='utf-8'))
                self.assertEqual(cache['revision'],3)

    def test_conditional_304_refreshes_fetch_time_without_replacing_routes(self):
        payload={'schemaVersion':1,'revision':5,'refreshSeconds':300,
                 'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],'playbackRoutes':self.routes()}
        opener=Mock(return_value=self.response(payload,headers={'ETag':'"route-5"'}))
        load_playback_config(self.data,self.builtin,opener=opener,now=1000)
        opener.reset_mock()
        opener.return_value=self.response({},status=304,headers={'ETag':'"route-5"'})
        config=load_playback_config(self.data,self.builtin,opener=opener,now=1301)
        self.assertEqual(config['playbackRoutes'],self.routes())
        self.assertEqual(opener.call_args.kwargs,{'etag':'"route-5"','last_modified':None})
        cache=json.loads((self.data/'api-host-cache.json').read_text(encoding='utf-8'))
        self.assertEqual(cache['fetchedAt'],1301)
        self.assertEqual(cache['revision'],5)

    def test_legacy_host_only_cache_uses_builtin_routes_until_refreshed(self):
        (self.data/'api-host-cache.json').write_text(json.dumps({
            'schemaVersion':1,'revision':3,'fetchedAt':900,
            'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com']}),encoding='utf-8')
        config=cached_playback_config(self.data,self.builtin)
        self.assertEqual(config['playbackRoutes'],list(BUILTIN_PLAYBACK_ROUTES))
        self.assertEqual(config['playbackProfile'],{})
        self.assertEqual(config['refreshSeconds'],900)

    def test_raw_failure_falls_back_to_jsdelivr_in_order_without_cdn_etag(self):
        (self.data/'api-host-cache.json').write_text(json.dumps({
            'schemaVersion':1,'revision':3,'fetchedAt':900,'refreshSeconds':300,
            'playbackHosts':['api5-normal-sinfonlineb.fqnovel.com'],
            'etag':'"raw-3"'}),encoding='utf-8')
        calls=[]
        def opener(url,**kwargs):
            calls.append((url,dict(kwargs)))
            if url==MANIFEST_URL:
                raise OSError('raw endpoint unavailable')
            if url==MANIFEST_CDN_URLS[0]:
                return self.response({'schemaVersion':1,'revision':4,'refreshSeconds':300,
                                      'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com']},url=url)
            raise AssertionError('later CDN must not be called after a valid fallback')
        config=load_playback_config(self.data,self.builtin,opener=opener,now=2000)
        self.assertEqual(config['revision'],4)
        self.assertEqual(calls[0],(MANIFEST_URL,{'etag':'"raw-3"','last_modified':None}))
        self.assertEqual(calls[1],(MANIFEST_CDN_URLS[0],{}))
        self.assertEqual(len(calls),2)
        cache=json.loads((self.data/'api-host-cache.json').read_text(encoding='utf-8'))
        self.assertIsNone(cache['etag'])
        self.assertIsNone(cache['lastModified'])

    def test_invalid_raw_and_missing_mirrors_fall_back_to_last_cdn(self):
        calls=[]
        last_source=MANIFEST_SOURCES[-1][0]
        def opener(url,**kwargs):
            calls.append((url,dict(kwargs)))
            if url==MANIFEST_URL:
                return self.response({'schemaVersion':1,'revision':4,
                                      'playbackHosts':['attacker.example']},url=url)
            if url!=last_source:
                return self.response({},url=url,status=404)
            return self.response({'schemaVersion':1,'revision':5,
                                  'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
                                  'playbackRoutes':self.routes()},url=url)
        config=load_playback_config(self.data,self.builtin,opener=opener,now=1000)
        self.assertEqual(config['revision'],5)
        self.assertEqual(config['playbackHosts'][0],'api5-normal-sinfonlinec.fqnovel.com')
        self.assertEqual(config['playbackRoutes'],self.routes())
        self.assertEqual([url for url,_kwargs in calls],list(dict(MANIFEST_SOURCES).keys()))
        self.assertTrue(all(not kwargs for _url,kwargs in calls))

    def test_stale_cdn_revision_cannot_rollback_existing_cache(self):
        payload={'schemaVersion':1,'revision':7,'refreshSeconds':300,
                 'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
                 'playbackRoutes':self.routes()}
        load_playback_config(self.data,self.builtin,
                             opener=Mock(return_value=self.response(payload,headers={'ETag':'"raw-7"'})),
                             now=1000)
        stale={'schemaVersion':1,'revision':6,'refreshSeconds':300,
               'playbackHosts':['api5-normal-sinfonlineb.fqnovel.com']}
        calls=[]
        def opener(url,**kwargs):
            calls.append(url)
            if url==MANIFEST_URL:
                raise OSError('raw endpoint unavailable')
            return self.response(stale,url=url)
        config=load_playback_config(self.data,self.builtin,opener=opener,now=2000)
        self.assertEqual(config['revision'],7)
        self.assertEqual(config['playbackHosts'][0],'api5-normal-sinfonlinec.fqnovel.com')
        self.assertEqual(config['playbackRoutes'],self.routes())
        self.assertEqual(calls,[MANIFEST_URL,*MANIFEST_CDN_URLS])
        cache=json.loads((self.data/'api-host-cache.json').read_text(encoding='utf-8'))
        self.assertEqual(cache['revision'],7)
        self.assertEqual(cache['playbackHosts'],['api5-normal-sinfonlinec.fqnovel.com'])

    def test_same_revision_content_drift_is_rejected(self):
        payload={'schemaVersion':1,'revision':7,'refreshSeconds':300,
                 'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
                 'playbackRoutes':self.routes()}
        load_playback_config(self.data,self.builtin,
                             opener=Mock(return_value=self.response(payload)),
                             now=1000)
        changed={**payload,'playbackHosts':['api5-normal-sinfonlineb.fqnovel.com']}
        calls=[]
        def opener(url,**kwargs):
            calls.append(url)
            return self.response(changed,url=url)
        config=load_playback_config(self.data,self.builtin,opener=opener,now=2000)
        self.assertEqual(config['revision'],7)
        self.assertEqual(config['playbackHosts'][0],'api5-normal-sinfonlinec.fqnovel.com')
        self.assertEqual(calls,[MANIFEST_URL,*MANIFEST_CDN_URLS])
        cache=json.loads((self.data/'api-host-cache.json').read_text(encoding='utf-8'))
        self.assertEqual(cache['playbackHosts'],['api5-normal-sinfonlinec.fqnovel.com'])

    def test_malicious_final_urls_reject_every_source(self):
        payload={'schemaVersion':1,'revision':9,'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com']}
        calls=[]
        def opener(url,**kwargs):
            calls.append(url)
            if url==MANIFEST_URL:
                return self.response(payload,url='https://raw.githubusercontent.com.evil.example/manifest.json')
            if url==MANIFEST_CDN_URLS[0]:
                return self.response(payload,url='https://cdn.jsdelivr.net/gh/other/repo@main/service/api-runtime.json')
            return self.response(payload,url=url+'?source=attacker')
        hosts=load_playback_hosts(self.data,self.builtin,opener=opener,now=1000)
        self.assertEqual(hosts,self.builtin)
        self.assertEqual(calls,[MANIFEST_URL,*MANIFEST_CDN_URLS])
        self.assertFalse((self.data/'api-host-cache.json').exists())

    def test_real_urllib_304_http_error_and_redirect_are_handled_without_following(self):
        class Handler(BaseHTTPRequestHandler):
            mode='304'
            def do_GET(self):
                if self.mode=='302':
                    self.send_response(302)
                    self.send_header('Location','http://127.0.0.1/other')
                    self.end_headers()
                    return
                if self.headers.get('If-None-Match')=='"local"':
                    self.send_response(304)
                    self.send_header('ETag','"local"')
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header('Content-Type','application/json')
                self.send_header('ETag','"local"')
                self.end_headers()
                self.wfile.write(b'{}')
            def log_message(self,_format,*_args):
                pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True)
        thread.start()
        url=f'http://127.0.0.1:{server.server_address[1]}/manifest.json'
        try:
            with patch.dict(os.environ,{'HG_PROXY_MODE':'direct'}):
                with _open_manifest(url,etag='"local"') as response:
                    self.assertEqual(response.status,304)
                    self.assertEqual(response.headers.get('ETag'),'"local"')
                    self.assertEqual(response.geturl(),url)
                    self.assertEqual(_record_metadata(response)[0],'"local"')
                Handler.mode='302'
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    _open_manifest(url)
                self.assertEqual(caught.exception.code,302)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__=='__main__':unittest.main()
