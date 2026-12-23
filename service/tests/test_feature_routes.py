"""红果桌面网关特性路由与原子扫码提交单测（本地合成夹具）。

参考：service/gateway.py、service/provider.py 的季数汇总、剧集详情与扫码路由。
流程：
1) 校验扫码会话原子落盘与账号切换防护；
2) 校验季数、详情、扫码接口的 Bearer 鉴权与错误返回契约；
3) 校验 /catalog/season-summaries 正常批量查询、去重及空参/超限/非法 ID 的 4xx 校验。
"""
import hashlib
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock
from fastapi.testclient import TestClient

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'service'))
from provider import Provider,ProviderError
from gateway import create_app
from qr_login import QrLoginError

class FeatureRoutesTests(unittest.TestCase):
    def setUp(self):
        work=ROOT/'_work/feature-route-tests';work.mkdir(parents=True,exist_ok=True)
        self.temp=tempfile.TemporaryDirectory(dir=work);self.addCleanup(self.temp.cleanup)
        self.state={}
        identity=lambda value:hashlib.sha256(str(value.get('uid','')).encode()).hexdigest()
        self.account=types.SimpleNamespace(load_session=lambda:dict(self.state),save_session=Mock(side_effect=lambda value:self.state.update(value)),clear_mfa=Mock(),_session_identity=identity,
            public_session=lambda:{'loggedIn':bool(self.state.get('cookie')),'uid':self.state.get('uid',''),'userName':'测试账号','mobile':''})
        self.provider=Provider(Path(self.temp.name),object(),self.account);self.addCleanup(self.provider.close)
        self.headers={'Authorization':'Bearer '+'a'*64}

    def test_qr_commit_saves_only_after_origin_identity_is_rechecked(self):
        origin=self.account._session_identity({})
        session=self.provider._commit_qr_session({'uid':'synthetic-user','cookie':'synthetic-only'},origin)
        self.assertTrue(session['loggedIn']);self.assertEqual(session['uid'],'synthetic-user')
        self.account.save_session.assert_called_once();self.account.clear_mfa.assert_called_once()
        with self.assertRaises(ProviderError) as failure:
            self.provider._commit_qr_session({'uid':'replacement-user','cookie':'synthetic-only'},origin)
        self.assertEqual(failure.exception.code,'ACCOUNT_CHANGED');self.account.save_session.assert_called_once()

    def test_qr_commit_rejects_unverified_candidate_without_writes(self):
        for candidate in ({'uid':'synthetic-user'},{'cookie':'synthetic-only'}):
            with self.assertRaises(QrLoginError):self.provider._commit_qr_session(candidate,self.account._session_identity({}))
        self.account.save_session.assert_not_called()

    def test_season_routes_are_authenticated_and_reach_the_resolver(self):
        self.provider.next_season=Mock(return_value={'status':'found'})
        self.provider.season_overview=Mock(return_value={'status':'single'})
        client=TestClient(create_app(self.provider,'a'*64))
        for suffix in ('next-season','seasons'):
            route='/catalog/series/12345678/'+suffix
            self.assertEqual(client.get(route).status_code,401)
            self.assertEqual(client.get(route+'?refresh=true',headers=self.headers).status_code,200)
        self.provider.next_season.assert_called_once_with('12345678',refresh=True)
        self.provider.season_overview.assert_called_once_with('12345678',refresh=True)

    def test_detail_route_returns_fast_core_and_enrichment_is_separate(self):
        self.provider.detail_fast=Mock(return_value={'series':{'id':'12345678','title':'剧'},'episodes':[]})
        self.provider.detail_enrichment=Mock(return_value={'score':'8.5','scoreCount':12})
        client=TestClient(create_app(self.provider,'a'*64))
        self.assertEqual(client.get('/catalog/series/12345678').status_code,401)
        core=client.get('/catalog/series/12345678',headers=self.headers)
        self.assertEqual(core.status_code,200)
        self.assertEqual(core.json(),{'series':{'id':'12345678','title':'剧'},'episodes':[]})
        extra=client.get('/catalog/series/12345678/enrichment',headers=self.headers)
        self.assertEqual(extra.status_code,200)
        self.assertEqual(extra.json(),{'score':'8.5','scoreCount':12})
        self.provider.detail_fast.assert_called_once_with('12345678')
        self.provider.detail_enrichment.assert_called_once_with('12345678')

    def test_qr_routes_require_bearer_and_errors_use_fixed_public_messages(self):
        identifier='b'*32
        self.provider.qr_login.create=Mock(return_value={'id':identifier,'status':'waiting'})
        self.provider.qr_login.status=Mock(side_effect=QrLoginError('QR_EXPIRED','二维码已过期',410))
        self.provider.qr_login.cancel=Mock(return_value={'id':identifier,'status':'cancelled'})
        client=TestClient(create_app(self.provider,'a'*64))
        self.assertEqual(client.post('/account/qr').status_code,401)
        self.assertEqual(client.get('/account/qr/'+identifier).status_code,401)
        self.assertEqual(client.delete('/account/qr/'+identifier).status_code,401)
        self.assertEqual(client.post('/account/qr',headers=self.headers).json()['status'],'waiting')
        result=client.get('/account/qr/'+identifier,headers=self.headers)
        self.assertEqual(result.status_code,410);self.assertEqual(result.json()['error']['code'],'QR_EXPIRED')
        self.assertEqual(client.delete('/account/qr/'+identifier,headers=self.headers).json()['status'],'cancelled')

    def test_season_summaries_route_batches_deduplicates_and_authenticates(self):
        batch_rows = {
            '12345678': {'video_data': {'series_id': '12345678', 'series_title': '测试系列A',
                                        'sub_title_list': [{'content': '共4季', 'data_type': 0}]}},
            '23456789': {'video_data': {'series_id': '23456789', 'series_title': '测试系列B',
                                        'is_multi_season': True}},
            '34567890': {'video_data': {'series_id': '34567890', 'series_title': '测试单季C',
                                        'is_multi_season': False}},
        }
        sdk = types.SimpleNamespace(
            _episodes_body=staticmethod(lambda ids: {'series_id': ids}),
            api=Mock(side_effect=lambda method, path, **kwargs: {
                'data': {sid: batch_rows[sid] for sid in kwargs['body']['series_id'].split(',') if sid in batch_rows}
            }),
        )
        self.provider.sdk = sdk
        self.provider.seasons.sdk = sdk
        client = TestClient(create_app(self.provider, 'a' * 64))

        self.assertEqual(client.get('/catalog/season-summaries?ids=12345678').status_code, 401)

        response = client.get('/catalog/season-summaries?ids=12345678,23456789,12345678,34567890', headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            '12345678': {'seasonLabel': '共4季'},
            '23456789': {'multiSeason': True},
            '34567890': {'seasonCount': 1},
        })
        sdk.api.assert_called_once_with(
            'POST',
            '/novel/player/multi_video_detail/v1/',
            body={'series_id': '12345678,23456789,34567890'},
        )

    def test_season_summaries_route_rejects_empty_over_limit_and_invalid_ids_with_4xx(self):
        self.provider.seasons.summaries = Mock(side_effect=AssertionError('should reject before resolver'))
        client = TestClient(create_app(self.provider, 'a' * 64))
        over_limit = ','.join(str(71000000 + index) for index in range(21))
        too_long_query = ','.join('9' * 24 for _ in range(21))
        invalid_cases = (
            ('/catalog/season-summaries', 422),
            ('/catalog/season-summaries?ids=', 422),
            ('/catalog/season-summaries?ids=1234567', 422),
            ('/catalog/season-summaries?ids=' + too_long_query, 422),
            ('/catalog/season-summaries?ids=' + over_limit, 400),
            ('/catalog/season-summaries?ids=1234567a', 400),
            ('/catalog/season-summaries?ids=12345678,', 400),
            ('/catalog/season-summaries?ids=12345678,,23456789', 400),
            ('/catalog/season-summaries?ids=12345678,1234567', 400),
            ('/catalog/season-summaries?ids=' + ('1' * 25), 400),
        )
        for route, expected_status in invalid_cases:
            with self.subTest(route=route):
                result = client.get(route, headers=self.headers)
                self.assertEqual(result.status_code, expected_status)
                self.assertEqual(result.json()['error']['code'], 'INPUT_INVALID')
        self.provider.seasons.summaries.assert_not_called()

if __name__=='__main__':unittest.main()
