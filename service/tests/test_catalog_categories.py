"""Category contracts only; no account or playback-progress operations."""
import ast
from pathlib import Path
import re
import sys
import types
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from gateway import create_app
from provider import Provider, ProviderError


class CategoryTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(__file__).resolve().parent / '.work' / 'categories' / self._testMethodName
        import shutil
        shutil.rmtree(self.work, ignore_errors=True)
        self.work.mkdir(parents=True, exist_ok=True)
        self.sdk = types.SimpleNamespace(filters=Mock(return_value=[
            {'type': 'category_dim_theme', 'items': [{'id': 'cate_5000', 'name': '爱情'}, {'id': 'cate_5021', 'name': '年代'}]},
            {'type': 'category_dim_role', 'items': [{'id': 'cate_5221', 'name': '女强'}]},
            {'type': 'category_dim_epoch', 'items': [{'id': 'cate_5338', 'name': '现代'}]},
        ]), browse_page=Mock(return_value={'items': [{'series_id': '12345678', 'title': '分类测试', 'category': ['爱情', '女强', '现代']}],
                                         'offset': 18, 'shown': ['12345678'], 'hasMore': True}))
        self.provider = Provider(self.work, self.sdk, types.SimpleNamespace())
        self.addCleanup(self.provider.close)

    def test_filters_keep_live_dimensions_and_ids(self):
        filters = self.provider.filters('short_play')['filters']
        self.assertEqual([group['name'] for group in filters['groups']], ['题材', '设定', '背景'])
        self.assertEqual(filters['themeOptions'], [{'id': 'cate_5000', 'name': '爱情'}, {'id': 'cate_5021', 'name': '年代'}])
        self.assertNotIn('cate_79', str(filters))

    def test_combined_filters_reach_real_leaf_without_name_mapping(self):
        result = self.provider.browse('short_play', 'hot_score', 'cate_5000', 'cate_5221', 'cate_5338')
        self.sdk.browse_page.assert_called_once_with('short_play', sort='hot_score', theme='cate_5000', setting='cate_5221', background='cate_5338', offset=0, shown=[])
        self.assertEqual(result['items'][0]['tags'], ['爱情', '女强', '现代'])
        self.assertTrue(result['hasMore'])

    def test_load_more_uses_same_filters_offset_and_exclusions(self):
        first = self.provider.browse(theme='cate_5000')
        self.provider.browse(theme='cate_5000', cursor=first['cursor'])
        self.assertEqual(self.sdk.browse_page.call_args.kwargs['offset'], 18)
        self.assertEqual(self.sdk.browse_page.call_args.kwargs['shown'], ['12345678'])
        self.assertEqual(self.sdk.browse_page.call_args.kwargs['theme'], 'cate_5000')
        self.provider.browse(theme='cate_5021')
        self.assertEqual(self.sdk.browse_page.call_args.kwargs['offset'], 0)
        self.assertEqual(self.sdk.browse_page.call_args.kwargs['shown'], [])

    def test_cursor_cannot_be_reused_for_another_category(self):
        first = self.provider.browse(theme='cate_5000')
        with self.assertRaises(ProviderError) as error:
            self.provider.browse(theme='cate_5021', cursor=first['cursor'])
        self.assertEqual(error.exception.code, 'CURSOR_EXPIRED')
        self.assertEqual(self.sdk.browse_page.call_count, 1)

    def test_expired_continuation_recovery_refreshes_the_same_filtered_first_page(self):
        first = self.provider.browse(theme='cate_5000')
        self.assertTrue(first['cursor'])
        refreshed = self.provider.browse(theme='cate_5000', refresh=True)
        self.assertEqual(self.sdk.browse_page.call_count, 2)
        self.assertEqual(self.sdk.browse_page.call_args.kwargs['theme'], 'cate_5000')
        self.assertEqual(self.sdk.browse_page.call_args.kwargs['offset'], 0)

    def test_unknown_or_old_dimension_id_never_fetches_a_fake_catalog(self):
        with self.assertRaises(ProviderError):
            self.provider.browse(theme='cate_79')
        self.sdk.browse_page.assert_not_called()

    def test_gateway_exposes_filters_and_keeps_query_dimensions(self):
        client = TestClient(create_app(self.provider, 'a' * 64))
        headers = {'Authorization': 'Bearer ' + 'a' * 64}
        self.assertEqual(client.get('/catalog/filters?genre=short_play', headers=headers).status_code, 200)
        response = client.get('/catalog/browse?genre=short_play&theme=cate_5021&setting=cate_5221&background=cate_5338', headers=headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.sdk.browse_page.call_args.kwargs['theme'], 'cate_5021')

    def extended_filters(self):
        self.sdk.filters.return_value.extend([
            {'type':'gender','items':[{'id':'1','name':'男频'},{'id':0,'name':'女频'}]},
            {'type':'online_time','items':[{'id':'days_7','name':'7天内上新'},{'id':'days_30','name':'30天内上新'}]},
            {'type':'creation_status','items':[{'id':'creation_status_0','name':'已完结'},{'id':'creation_status_1','name':'连载中'}]},
        ])

    def test_filters_expose_live_audience_time_status_and_zero_id(self):
        self.extended_filters()
        groups=self.provider.filters('comic_series')['filters']['groups']
        self.assertEqual([group['type'] for group in groups],['category_dim_theme','category_dim_role','category_dim_epoch','gender','online_time','creation_status'])
        gender=next(group for group in groups if group['type']=='gender')
        self.assertEqual(gender['items'][1],{'id':'0','name':'女频'})

    def test_extra_filters_reach_leaf_and_every_continuation(self):
        self.extended_filters()
        options={'genre':'comic_series','gender':'0','days':'days_7','status':'creation_status_1'}
        first=self.provider.browse(**options)
        self.provider.browse(**options,cursor=first['cursor'])
        call=self.sdk.browse_page.call_args.kwargs
        self.assertEqual((call['gender'],call['days'],call['status']),('0','days_7','creation_status_1'))
        self.assertEqual((call['offset'],call['shown']),(18,['12345678']))
        with self.assertRaises(ProviderError) as caught:
            self.provider.browse(**{**options,'days':'days_30'},cursor=first['cursor'])
        self.assertEqual(caught.exception.code,'CURSOR_EXPIRED')

    def test_unoffered_extra_filter_never_fetches_upstream(self):
        self.extended_filters()
        for options in ({'gender':'2'},{'days':'days_999'},{'status':'creation_status_9'},{'gender':'0;noop'}):
            with self.subTest(options=options),self.assertRaises(ProviderError):
                self.provider.browse('comic_series',**options)
        self.sdk.browse_page.assert_not_called()

    def test_gateway_transports_extra_query_dimensions(self):
        self.extended_filters()
        client=TestClient(create_app(self.provider,'a'*64))
        response=client.get('/catalog/browse?genre=comic_series&gender=0&days=days_7&status=creation_status_1',headers={'Authorization':'Bearer '+'a'*64})
        self.assertEqual(response.status_code,200)
        call=self.sdk.browse_page.call_args.kwargs
        self.assertEqual((call['gender'],call['days'],call['status']),('0','days_7','creation_status_1'))

    def style_filters(self):
        self.extended_filters()
        self.sdk.filters.return_value.append({'type':'category_dim_art_style','items':[
            {'id':'cate_5415','name':'3D漫'},{'id':'cate_5416','name':'2D漫'},{'id':'cate_5417','name':'表情包'}]})

    def test_style_group_and_gateway_preserve_actual_official_ids(self):
        self.style_filters()
        groups=self.provider.filters('comic_series')['filters']['groups']
        self.assertEqual(next(group for group in groups if group['type']=='category_dim_art_style')['name'],'画风')
        client=TestClient(create_app(self.provider,'a'*64))
        response=client.get('/catalog/browse?genre=comic_series&style=cate_5416&gender=0&days=days_7&status=creation_status_0',
                            headers={'Authorization':'Bearer '+'a'*64})
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.sdk.browse_page.call_args.kwargs['style'],'cate_5416')

    def test_every_added_dimension_is_part_of_cursor_scope(self):
        self.style_filters()
        options={'genre':'comic_series','gender':'0','days':'days_7','status':'creation_status_1','style':'cate_5415'}
        first=self.provider.browse(**options)
        for patch in ({'gender':'1'},{'days':'days_30'},{'status':'creation_status_0'},{'style':'cate_5416'}):
            with self.subTest(patch=patch),self.assertRaises(ProviderError) as caught:
                self.provider.browse(**{**options,**patch},cursor=first['cursor'])
            self.assertEqual(caught.exception.code,'CURSOR_EXPIRED')
        self.assertEqual(self.sdk.browse_page.call_count,1)

    def test_unavailable_style_or_status_is_not_fabricated_for_other_genres(self):
        for options in ({'style':'cate_5415'},{'status':'creation_status_1'}):
            with self.subTest(options=options),self.assertRaises(ProviderError):
                self.provider.browse('ai_series',**options)
        self.sdk.browse_page.assert_not_called()

    def test_default_sentinel_and_malformed_options_do_not_shadow_zero_gender(self):
        self.sdk.filters.return_value.append({'type':'gender','items':[
            {'id':'all','name':'全部受众'},{'id':0,'name':'女频'},{'id':True,'name':'无效布尔'},
            {'id':'0','name':'重复女频'}]})
        self.sdk.filters.return_value.append({'type':'online_time','items':{'invalid':'shape'}})
        groups=self.provider.filters('comic_series')['filters']['groups']
        self.assertEqual(next(group for group in groups if group['type']=='gender')['items'],[{'id':'0','name':'女频'}])


class CategoryLeafTests(unittest.TestCase):
    def test_real_leaf_posts_live_ids_and_vendor_pagination(self):
        source = Path(__file__).resolve().parents[1] / 'vendor' / 'hongguo.py'
        parsed = ast.parse(source.read_text(encoding='utf-8'))
        leaf = next(node for node in parsed.body if isinstance(node, ast.FunctionDef) and node.name == 'browse_page')
        api = Mock(return_value={'data': {'has_more': True, 'video_data': [
            {'series_id': '12345678', 'title': '测试', 'play_cnt': 123456, 'comment_count': 7,
             'copyright': '测试出品', 'category_schema': '[{"name": "年代"}, {"name":"现代"}]',
             'sub_title_list': [{'content': '6667万', 'data_type': 27}]}]}})
        namespace = {'GENRES': {'short_play': ('default', 'short_play')}, 'FILTER_CATE': {},
                     '_ids': lambda value, mapping: [value] if value else [], 'SIGN_LIST': True, 'api': api, 're': re}
        exec(compile(ast.Module(body=[leaf], type_ignores=[]), str(source), 'exec'), namespace)
        result = namespace['browse_page'](theme='cate_5021', background='cate_5338', offset=18, shown=['23456789'])
        body = api.call_args.kwargs['body']
        self.assertEqual(body['select_items']['category_dim_theme'], ['cate_5021'])
        self.assertEqual(body['select_items']['category_dim_epoch'], ['cate_5338'])
        self.assertEqual((body['offset'], body['filter_ids']), (18, '23456789'))
        self.assertTrue(api.call_args.kwargs['signed'])
        self.assertEqual(result['items'][0]['category'], ['年代', '现代'])
        self.assertEqual(result['items'][0]['play_cnt'], 123456)
        self.assertEqual(result['items'][0]['comment_count'], 7)
        self.assertEqual(result['items'][0]['copyright'], '测试出品')
        self.assertEqual(result['items'][0]['sub_title_list'], [{'content': '6667万', 'data_type': 27}])
        self.assertEqual(result['offset'], 19)

    def test_real_leaf_posts_audience_time_status_and_art_style(self):
        source=Path(__file__).resolve().parents[1]/'vendor'/'hongguo.py'
        leaf=next(node for node in ast.parse(source.read_text(encoding='utf-8')).body
                  if isinstance(node,ast.FunctionDef) and node.name=='browse_page')
        api=Mock(return_value={'data':{'has_more':False,'video_data':[]}})
        namespace={'GENRES':{'comic_series':('comic','comic_series')},'FILTER_CATE':{},'FILTER_GENDER':{},
                   'FILTER_DAYS':{},'FILTER_STATUS':{},'_ids':lambda value,mapping:[value] if value is not None and value!='' else [],
                   'SIGN_LIST':True,'api':api,'re':re}
        exec(compile(ast.Module(body=[leaf],type_ignores=[]),str(source),'exec'),namespace)
        namespace['browse_page']('comic_series',gender='0',days='days_7',status='creation_status_0',style='cate_5416',offset=36,shown=['12345678'])
        body=api.call_args.kwargs['body']
        selected=body['select_items']
        self.assertEqual(selected['gender'],['0'])
        self.assertEqual(selected['online_time'],['days_7'])
        self.assertEqual(selected['creation_status'],['creation_status_0'])
        self.assertEqual(selected['category_dim_art_style'],['cate_5416'])
        self.assertEqual((body['offset'],body['filter_ids']),(36,'12345678'))
        self.assertTrue(api.call_args.kwargs['signed'])


if __name__ == '__main__':
    unittest.main()
