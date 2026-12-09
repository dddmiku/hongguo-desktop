"""Runtime playback-host manifest validates source, TTL, and safe fallback."""
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'service'))
from api_runtime_config import MANIFEST_URL, load_playback_hosts


class ApiRuntimeConfigTests(unittest.TestCase):
    def setUp(self):
        self.work=ROOT/'_work/api-runtime-config-tests'
        self.work.mkdir(parents=True,exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(prefix='manifest-',dir=self.work)
        self.addCleanup(self.temp.cleanup)
        self.data=Path(self.temp.name)
        self.builtin=['api5-normal-sinfonlineb.fqnovel.com','api5-normal-sinfonlinea.fqnovel.com']

    @staticmethod
    def response(value,url=MANIFEST_URL):
        response=Mock();response.status=200;response.geturl.return_value=url
        response.read.return_value=json.dumps(value).encode()
        response.__enter__=Mock(return_value=response);response.__exit__=Mock(return_value=False)
        return response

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
        opener.assert_called_once()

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


if __name__=='__main__':unittest.main()
