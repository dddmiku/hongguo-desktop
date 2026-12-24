import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from itertools import count
from pathlib import Path
import unittest
from unittest.mock import Mock
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from web_search import OfficialWebSearch,WebSearchError,WebPlaybackError

class WebSearchTests(unittest.TestCase):
    def test_empty_http200_body_is_retried_once_and_each_response_is_closed(self):
        empty=Mock(status_code=200,content=b'',json=Mock(side_effect=ValueError('empty JSON')))
        valid=Mock(status_code=200,content=b'{"suggestionList":[]}',
                   json=Mock(return_value={'suggestionList':[]}))
        client=Mock();client.get.side_effect=[empty,valid]
        with patch('web_search.requests.Session',return_value=client):
            self.assertEqual(OfficialWebSearch().suggestions('作品'),[])
        self.assertEqual(client.get.call_count,2)
        self.assertEqual(client.get.call_args_list[0],client.get.call_args_list[1])
        empty.close.assert_called_once_with();valid.close.assert_called_once_with()

    def test_two_empty_http200_bodies_stop_after_two_requests(self):
        responses=[Mock(status_code=200,content=b'',json=Mock(return_value={'suggestionList':[]})) for _ in range(2)]
        client=Mock();client.get.side_effect=responses
        with patch('web_search.requests.Session',return_value=client),self.assertRaises(WebSearchError):
            OfficialWebSearch().suggestions('作品')
        self.assertEqual(client.get.call_count,2)
        for response in responses:response.close.assert_called_once_with()

    def test_valid_empty_json_status_denials_and_nonempty_errors_are_never_retried(self):
        cases=[(200,b'{"suggestionList":[]}',{'suggestionList':[]},False),
               (403,b'',None,True),(444,b'',None,True),
               (200,b'not JSON',ValueError('invalid JSON'),True),
               (200,b' ',ValueError('whitespace JSON'),True),
               (200,b'{"code":400}',{'code':400},True),
               (200,b'x'*(2*1024*1024+1),{'suggestionList':[]},True)]
        for status,content,value,fails in cases:
            with self.subTest(status=status,body_size=len(content)):
                response=Mock(status_code=status,content=content)
                if isinstance(value,ValueError):response.json.side_effect=value
                else:response.json.return_value=value
                client=Mock();client.get.return_value=response
                with patch('web_search.requests.Session',return_value=client):
                    if fails:
                        with self.assertRaises(WebSearchError):OfficialWebSearch().suggestions('作品')
                    else:self.assertEqual(OfficialWebSearch().suggestions('作品'),[])
                client.get.assert_called_once();response.close.assert_called_once_with()

    def test_candidates_reuse_all_successful_suggestions_after_both_routes_fail(self):
        rows=[{'video_data':{'series_id':str(51000000+i),'series_title':'作品'+str(i),
                             'category':['剧情'],'series_cover':'https://public.example/cover.jpg'}} for i in range(19)]
        transport=Mock(return_value={'suggestionList':rows})
        website=OfficialWebSearch(transport)
        visible=website.suggestions(' 作品 ')
        self.assertEqual(len(visible),8)
        visible[0]['title']='调用方修改';visible[0]['category'].append('调用方分类')
        transport.side_effect=WebSearchError('fixed outage')
        recovered=website.candidates('作品')
        self.assertEqual(len(recovered),19)
        self.assertEqual(recovered[0]['title'],'作品0')
        self.assertEqual(recovered[0]['category'],['剧情'])
        self.assertEqual(recovered[0]['cover'],'')
        recovered[0]['category'].append('再次修改')
        self.assertEqual(website.candidates('作品')[0]['category'],['剧情'])

    def test_newer_valid_empty_snapshot_suppresses_older_rows_from_either_route(self):
        for empty_source in ('result','suggestion'):
            with self.subTest(empty_source=empty_source):
                transport=Mock(return_value={'searchList':[{'video_data':{'series_id':'51000001','series_title':'作品'}}],
                                             'suggestionList':[{'video_data':{'series_id':'51000002','series_title':'旧建议'}}]})
                website=OfficialWebSearch(transport)
                with patch('web_search.time.monotonic',return_value=0):
                    website.search('作品');website.suggestions('作品')
                    transport.return_value={'searchList':[],'suggestionList':[]}
                    (website.search if empty_source=='result' else website.suggestions)('作品')
                    transport.side_effect=WebSearchError('fixed outage')
                    self.assertEqual(website.candidates('作品'),[])

    def test_late_older_rows_cannot_repopulate_a_newer_empty_snapshot(self):
        for older_source in ('result','suggestion'):
            for newer_source in ('result','suggestion'):
                with self.subTest(older_source=older_source,newer_source=newer_source):
                    started,release=threading.Event(),threading.Event()
                    offline=[False]
                    def transport(path,_params):
                        if offline[0]:raise WebSearchError('fixed outage')
                        source=path.rsplit('/',1)[-1]
                        key='searchList' if source=='result' else 'suggestionList'
                        if threading.current_thread() is older:
                            started.set()
                            if not release.wait(timeout=3):raise AssertionError('older website read was not released')
                            return {key:[{'video_data':{'series_id':'51000001','series_title':'合成旧作品'}}]}
                        return {key:[]}
                    website=OfficialWebSearch(transport)
                    results,errors=[],[]
                    def read():
                        try:results.extend((website.search if older_source=='result' else website.suggestions)('作品'))
                        except Exception as error:errors.append(error)
                    older=threading.Thread(target=read)
                    try:
                        older.start();self.assertTrue(started.wait(timeout=3))
                        self.assertEqual((website.search if newer_source=='result' else website.suggestions)('作品'),[])
                    finally:
                        release.set();older.join(timeout=3)
                    self.assertFalse(older.is_alive());self.assertEqual(errors,[])
                    self.assertEqual(len(results),1)
                    offline[0]=True

                    self.assertEqual(website.candidates('作品'),[])

    def test_late_older_empty_snapshot_cannot_erase_newer_rows(self):
        for older_source in ('result','suggestion'):
            for newer_source in ('result','suggestion'):
                with self.subTest(older_source=older_source,newer_source=newer_source):
                    started,release=threading.Event(),threading.Event()
                    offline=[False]
                    def transport(path,_params):
                        if offline[0]:raise WebSearchError('fixed outage')
                        source=path.rsplit('/',1)[-1]
                        key='searchList' if source=='result' else 'suggestionList'
                        if threading.current_thread() is older:
                            started.set()
                            if not release.wait(timeout=3):raise AssertionError('older website read was not released')
                            return {key:[]}
                        return {key:[{'video_data':{'series_id':'51000002','series_title':'合成新作品'}}]}
                    website=OfficialWebSearch(transport)
                    errors=[]
                    def read():
                        try:(website.search if older_source=='result' else website.suggestions)('作品')
                        except Exception as error:errors.append(error)
                    older=threading.Thread(target=read)
                    try:
                        older.start();self.assertTrue(started.wait(timeout=3))
                        (website.search if newer_source=='result' else website.suggestions)('作品')
                    finally:
                        release.set();older.join(timeout=3)
                    self.assertFalse(older.is_alive());self.assertEqual(errors,[])
                    offline[0]=True

                    self.assertEqual([row['series_id'] for row in website.candidates('作品')],['51000002'])

    def test_late_older_nonempty_snapshot_cannot_replace_newer_same_route_rows(self):
        started,release=threading.Event(),threading.Event()
        offline=[False]
        def transport(path,_params):
            if offline[0]:raise WebSearchError('fixed outage')
            if threading.current_thread() is older:
                started.set()
                if not release.wait(timeout=3):raise AssertionError('older website read was not released')
                sid='51000001'
            else:sid='51000002'
            return {'searchList':[{'video_data':{'series_id':sid,'series_title':'合成作品'}}]}
        website=OfficialWebSearch(transport)
        errors=[]
        def read():
            try:website.search('作品')
            except Exception as error:errors.append(error)
        older=threading.Thread(target=read)
        try:
            older.start();self.assertTrue(started.wait(timeout=3))
            website.search('作品')
        finally:
            release.set();older.join(timeout=3)
        self.assertFalse(older.is_alive());self.assertEqual(errors,[])
        offline[0]=True

        self.assertEqual([row['series_id'] for row in website.candidates('作品')],['51000002'])

    def test_older_route_cannot_revive_snapshot_after_newer_empty_expires_or_is_evicted(self):
        for prune in ('expiry','eviction'):
            with self.subTest(prune=prune):
                started,release=threading.Event(),threading.Event()
                now=[0]
                def transport(path,params):
                    key='searchList' if path.endswith('/result') else 'suggestionList'
                    if threading.current_thread() is older:
                        started.set()
                        if not release.wait(timeout=3):raise AssertionError('older read was not released')
                        return {key:[{'video_data':{'series_id':'51000001','series_title':'旧作品'}}]}
                    return {key:[]}
                website=OfficialWebSearch(transport)
                errors=[]
                def read():
                    try:website.suggestions('作品')
                    except Exception as error:errors.append(error)
                older=threading.Thread(target=read)
                with patch('web_search.time.monotonic',side_effect=lambda:now[0]):
                    try:
                        older.start();self.assertTrue(started.wait(timeout=3))
                        website.search('作品')
                        if prune=='expiry':now[0]=60
                        else:
                            for number in range(33):website.search('其他作品'+str(number))
                        self.assertIsNone(website._cached_candidates('作品'))
                    finally:
                        release.set();older.join(timeout=3)
                    self.assertFalse(older.is_alive());self.assertEqual(errors,[])
                    self.assertIsNone(website._cached_candidates('作品'))
                    self.assertEqual(website._snapshot_active,{})
                    self.assertLessEqual(len(website._snapshots),website._SNAPSHOT_QUERIES)

    def test_active_evicted_query_does_not_republish_expired_sibling_rows(self):
        started,release=threading.Event(),threading.Event()
        now=[0]
        def transport(path,params):
            key='searchList' if path.endswith('/result') else 'suggestionList'
            if threading.current_thread() is pending:
                started.set()
                if not release.wait(timeout=3):raise AssertionError('pending read was not released')
                sid='51000002'
            else:sid='51000001'
            return {key:[{'video_data':{'series_id':sid,'series_title':'合成作品'}}]}
        website=OfficialWebSearch(transport)
        errors=[]
        def read():
            try:website.suggestions('作品')
            except Exception as error:errors.append(error)
        pending=threading.Thread(target=read)
        with patch('web_search.time.monotonic',side_effect=lambda:now[0]):
            website.search('作品')
            try:
                pending.start();self.assertTrue(started.wait(timeout=3))
                for number in range(33):website.search('其他作品'+str(number))
                self.assertIsNone(website._cached_candidates('作品'))
                now[0]=60
            finally:
                release.set();pending.join(timeout=3)
            self.assertFalse(pending.is_alive());self.assertEqual(errors,[])
            self.assertEqual([row['series_id'] for row in website._cached_candidates('作品')],['51000002'])
            self.assertEqual(website._snapshot_active,{})
            self.assertLessEqual(len(website._snapshots),website._SNAPSHOT_QUERIES)

    def test_out_of_order_nonempty_sibling_routes_still_merge_without_extending_older_ttl(self):
        started,release=threading.Event(),threading.Event()
        now=[0]
        def transport(path,params):
            key='searchList' if path.endswith('/result') else 'suggestionList'
            if threading.current_thread() is older:
                started.set()
                if not release.wait(timeout=3):raise AssertionError('older read was not released')
                sid='51000001'
            else:sid='51000002'
            return {key:[{'video_data':{'series_id':sid,'series_title':'合成作品'}}]}
        website=OfficialWebSearch(transport)
        errors=[]
        def read():
            try:website.search('作品')
            except Exception as error:errors.append(error)
        older=threading.Thread(target=read)
        with patch('web_search.time.monotonic',side_effect=lambda:now[0]):
            try:
                older.start();self.assertTrue(started.wait(timeout=3))
                website.suggestions('作品')
                now[0]=10
            finally:
                release.set();older.join(timeout=3)
            self.assertFalse(older.is_alive());self.assertEqual(errors,[])
            self.assertEqual([row['series_id'] for row in website._cached_candidates('作品')],['51000001','51000002'])
            now[0]=60
            self.assertEqual([row['series_id'] for row in website._cached_candidates('作品')],['51000001'])
            now[0]=70
            self.assertIsNone(website._cached_candidates('作品'))
            self.assertEqual(website._snapshot_active,{})

    def test_failed_older_request_does_not_block_new_success_or_leave_active_state(self):
        started,release=threading.Event(),threading.Event()
        def transport(path,params):
            if threading.current_thread() is older:
                started.set()
                if not release.wait(timeout=3):raise AssertionError('older read was not released')
                raise WebSearchError('fixed older failure')
            return {'searchList':[{'video_data':{'series_id':'51000002','series_title':'新作品'}}]}
        website=OfficialWebSearch(transport)
        errors=[]
        def read():
            try:website.search('作品')
            except Exception as error:errors.append(error)
        older=threading.Thread(target=read)
        try:
            older.start();self.assertTrue(started.wait(timeout=3))
            website.search('作品')
        finally:
            release.set();older.join(timeout=3)
        self.assertFalse(older.is_alive())
        self.assertEqual(len(errors),1);self.assertIsInstance(errors[0],WebSearchError)
        self.assertEqual([row['series_id'] for row in website._cached_candidates('作品')],['51000002'])
        self.assertEqual(website._snapshot_active,{})

    def test_rejected_older_response_does_not_extend_newer_snapshot_ttl(self):
        started,release=threading.Event(),threading.Event()
        now=[0]
        def transport(path,params):
            if threading.current_thread() is older:
                started.set()
                if not release.wait(timeout=3):raise AssertionError('older read was not released')
                sid='51000001'
            else:sid='51000002'
            return {'searchList':[{'video_data':{'series_id':sid,'series_title':'合成作品'}}]}
        website=OfficialWebSearch(transport)
        errors=[]
        def read():
            try:website.search('作品')
            except Exception as error:errors.append(error)
        older=threading.Thread(target=read)
        with patch('web_search.time.monotonic',side_effect=lambda:now[0]):
            try:
                older.start();self.assertTrue(started.wait(timeout=3))
                website.search('作品')
                now[0]=59
            finally:
                release.set();older.join(timeout=3)
            self.assertFalse(older.is_alive());self.assertEqual(errors,[])
            self.assertEqual([row['series_id'] for row in website._cached_candidates('作品')],['51000002'])
            now[0]=60
            self.assertIsNone(website._cached_candidates('作品'))

    def test_candidate_snapshot_expires_without_being_extended_by_failures(self):
        transport=Mock(return_value={'suggestionList':[{'video_data':{'series_id':'51000001','series_title':'作品'}}]})
        website=OfficialWebSearch(transport)
        with patch('web_search.time.monotonic',return_value=100):website.suggestions('作品')
        transport.side_effect=WebSearchError('fixed outage')
        with patch('web_search.time.monotonic',return_value=159):
            self.assertEqual(website.candidates('作品')[0]['series_id'],'51000001')
        with patch('web_search.time.monotonic',return_value=160),self.assertRaises(WebSearchError):
            website.candidates('作品')

    def test_snapshot_is_query_and_instance_specific_and_new_success_replaces_it(self):
        transport=Mock(return_value={'searchList':[{'video_data':{'series_id':'51000001','series_title':'旧作品'}}]})
        website=OfficialWebSearch(transport)
        with patch('web_search.time.monotonic',return_value=0):website.search('作品')
        transport.side_effect=WebSearchError('fixed outage')
        with patch('web_search.time.monotonic',return_value=1):
            with self.assertRaises(WebSearchError):website.candidates('另一作品')
            with self.assertRaises(WebSearchError):OfficialWebSearch(transport).candidates('作品')
        transport.side_effect=None
        transport.return_value={'searchList':[{'video_data':{'series_id':'51000002','series_title':'新作品'}}]}
        with patch('web_search.time.monotonic',return_value=59):website.search('作品')
        transport.side_effect=WebSearchError('fixed outage')
        with patch('web_search.time.monotonic',return_value=61):
            self.assertEqual([row['series_id'] for row in website.candidates('作品')],['51000002'])

    def test_search_snapshot_keeps_all_valid_rows_before_ui_limit_and_is_bounded(self):
        rows=[{'video_data':{'series_id':str(51000000+i),'series_title':'作品'+str(i)}} for i in range(200)]
        transport=Mock(return_value={'searchList':rows})
        website=OfficialWebSearch(transport)
        self.assertEqual(len(website.search('作品',1)),1)
        transport.side_effect=WebSearchError('fixed outage')
        candidates=website.candidates('作品')
        self.assertEqual(len(candidates),100)
        self.assertEqual(candidates[-1]['series_id'],'51000099')

    def test_cached_sources_merge_full_first_deduplicate_and_cap_total_rows(self):
        def rows(start,stop,label):
            return [{'video_data':{'series_id':str(51000000+i),'series_title':label+str(i)}} for i in range(start,stop)]
        transport=Mock(return_value={'searchList':rows(0,100,'完整'),'suggestionList':rows(50,150,'建议')})
        website=OfficialWebSearch(transport)
        website.search('作品');website.suggestions('作品')
        transport.side_effect=WebSearchError('fixed outage')
        candidates=website.candidates('作品')
        self.assertEqual(len(candidates),128)
        self.assertEqual([row['series_id'] for row in candidates],[str(51000000+i) for i in range(128)])
        self.assertEqual(candidates[50]['title'],'完整50')
        self.assertEqual(candidates[100]['title'],'建议100')

    def test_candidate_snapshot_evicts_old_queries_at_the_instance_bound(self):
        transport=Mock(return_value={'suggestionList':[{'video_data':{'series_id':'51000001','series_title':'作品'}}]})
        website=OfficialWebSearch(transport)
        with patch('web_search.time.monotonic',return_value=0):
            for number in range(33):website.suggestions('作品'+str(number))
            transport.side_effect=WebSearchError('fixed outage')
            with self.assertRaises(WebSearchError):website.candidates('作品0')
            self.assertEqual(website.candidates('作品1')[0]['series_id'],'51000001')
            self.assertEqual(website.candidates('作品32')[0]['series_id'],'51000001')

    def test_candidate_snapshots_are_shared_safely_across_worker_threads(self):
        seen=set();lock=threading.Lock();ready=threading.Barrier(8)
        def transport(path,params):
            if path=='/api/search/result':raise WebSearchError('fixed result outage')
            query=params['query']
            with lock:
                if query in seen:raise WebSearchError('fixed suggestion outage')
                seen.add(query)
            return {'suggestionList':[{'video_data':{'series_id':'51000001','series_title':query}}]}
        website=OfficialWebSearch(transport)
        def worker(number):
            website.suggestions('作品'+str(number))
            ready.wait(timeout=5)
            return website.candidates('作品'+str((number+1)%8))[0]['title']
        with ThreadPoolExecutor(max_workers=8) as workers:
            recovered=list(workers.map(worker,range(8)))
        self.assertEqual(recovered,['作品'+str((number+1)%8) for number in range(8)])

    def test_live_valid_empty_results_take_priority_over_cached_other_route(self):
        for live_source in ('result','suggestion'):
            with self.subTest(live_source=live_source):
                transport=Mock(return_value={'searchList':[{'video_data':{'series_id':'51000001','series_title':'作品'}}],
                                             'suggestionList':[{'video_data':{'series_id':'51000002','series_title':'旧建议'}}]})
                website=OfficialWebSearch(transport)
                website.search('作品');website.suggestions('作品')
                def live(path,_params):
                    if path.endswith('/'+live_source):return {'searchList':[],'suggestionList':[]}
                    raise WebSearchError('fixed other-route outage')
                transport.side_effect=live
                self.assertEqual(website.candidates('作品'),[])
                transport.side_effect=WebSearchError('fixed outage')
                self.assertEqual(website.candidates('作品'),[])

    def test_anonymous_suggestions_keep_only_real_series_and_deduplicate(self):
        real={'video_data':{'series_id':'7663491547907755033','series_title':'无敌财神','episode_cnt':77}}
        response={'suggestionList':[real,{'name':'无敌财神第七季','video_data':None},real,{'video_data':{'series_id':'missing','series_title':'无效'}}]}
        transport=Mock(return_value=response)
        rows=OfficialWebSearch(transport).suggestions('无敌财神')
        self.assertEqual([(row['series_id'],row['episode_cnt']) for row in rows],[('7663491547907755033',77)])
        transport.assert_called_once_with('/api/search/suggestion',{'aid':'8662','query':'无敌财神'})

    def test_result_supports_real_nested_video_data_without_other_fields(self):
        transport=Mock(return_value={'searchList':[{'video_data':[{'series_id':'7663491547907755033','series_title':'无敌财神','episode_cnt':77}]}]})
        self.assertEqual(OfficialWebSearch(transport).search('无敌财神')[0]['title'],'无敌财神')

    def test_season_candidates_use_full_results_not_eight_row_autocomplete(self):
        rows=[{'video_data':{'series_id':str(7663491547907755000+i),
                             'series_title':'系列测试作品，第%d季' % (i+1),
                             'episode_cnt':100}} for i in range(19)]
        transport=Mock(return_value={'searchList':rows})
        candidates=OfficialWebSearch(transport).candidates('系列测试作品')
        self.assertEqual(len(candidates),19)
        transport.assert_called_once_with('/api/search/result',{'aid':'8662','query':'系列测试作品'})

    def test_season_candidates_fall_back_to_all_available_suggestions_on_result_outage(self):
        rows=[{'video_data':{'series_id':str(7663491547907755000+i),
                             'series_title':'系列测试作品，第%d季' % (i+1),
                             'episode_cnt':100}} for i in range(10)]
        def transport(path,_params):
            if path=='/api/search/result':raise WebSearchError('fixed result outage')
            return {'suggestionList':rows}
        candidates=OfficialWebSearch(transport).candidates('系列测试作品')
        self.assertEqual(len(candidates),10)
        self.assertEqual(candidates[-1]['series_id'],rows[-1]['video_data']['series_id'])

    def test_season_candidates_fill_known_gaps_when_full_results_are_unavailable(self):
        title='系列测试作品，扩展标题3D版'
        rows=[{'video_data':{'series_id':str(51000000+i),
                             'series_title':title+(str(i)+'季' if i>1 else ''),
                             'episode_cnt':100+i}} for i in range(1,20)]
        initial=[rows[i-1] for i in (1,2,19,3,4,12,8,5,6)]
        calls=[]
        def transport(path,params):
            calls.append((path,params['query']))
            if path=='/api/search/result':raise WebSearchError('fixed result outage')
            if params['query']==title:return {'suggestionList':initial}
            from seasons import parse_season_title
            number=parse_season_title(params['query']).index
            return {'suggestionList':[rows[number-1]]}
        candidates=OfficialWebSearch(transport).candidates(title)
        self.assertEqual({row['series_id'] for row in candidates},
                         {row['video_data']['series_id'] for row in rows})
        self.assertEqual(sum(path=='/api/search/result' for path,_ in calls),1)
        self.assertIn(('/api/search/suggestion',title+'第九季'),calls)
        self.assertLessEqual(len(calls),18)

    def test_unrelated_high_season_does_not_expand_the_family_probe_range(self):
        title='系列测试作品'
        rows=[{'video_data':{'series_id':'51000001','series_title':title}},
              {'video_data':{'series_id':'61000099','series_title':'无关作品99季'}}]
        transport=Mock(return_value={'searchList':rows})
        candidates=OfficialWebSearch(transport).candidates(title)
        self.assertEqual(len(candidates),2)
        transport.assert_called_once()

    def test_gap_probe_budget_retains_partial_candidates_without_requesting_future_seasons(self):
        title='系列测试作品'
        initial=[{'video_data':{'series_id':str(51000000+i),
                               'series_title':title+str(i)+'季'}} for i in (1,99)]
        calls=[]
        def transport(path,params):
            calls.append(params['query'])
            if path=='/api/search/result':return {'searchList':initial}
            raise WebSearchError('fixed suggestion outage')
        with patch('web_search.time.monotonic',return_value=0):
            candidates=OfficialWebSearch(transport).candidates(title)
        self.assertEqual(len(candidates),2)
        self.assertEqual(len(calls),17)
        self.assertTrue(calls[-1].endswith('第十七季'))

    def test_elapsed_gap_budget_stops_before_another_request(self):
        title='系列测试作品'
        initial=[{'video_data':{'series_id':str(51000000+i),
                               'series_title':title+str(i)+'季'}} for i in (1,19)]
        transport=Mock(return_value={'searchList':initial})
        # Every clock read advances past the 20s probe budget. This stays valid
        # when snapshot bookkeeping also reads the monotonic clock.
        with patch('web_search.time.monotonic',side_effect=count(0,21)):
            candidates=OfficialWebSearch(transport).candidates(title)
        self.assertEqual(len(candidates),2)
        transport.assert_called_once()

    def test_autocomplete_remains_limited_to_eight_rows_even_with_larger_requested_limit(self):
        rows=[{'video_data':{'series_id':str(51000000+i),'series_title':'作品'+str(i)}} for i in range(19)]
        self.assertEqual(len(OfficialWebSearch(lambda *args:{'suggestionList':rows}).suggestions('作品',40)),8)

    def test_unrelated_gap_results_cannot_crowd_out_the_remaining_seasons(self):
        from seasons import parse_season_title
        title='系列测试作品'
        def row(number):return {'video_data':{'series_id':str(51000000+number),'series_title':title+str(number)+'季'}}
        def transport(path,params):
            if path=='/api/search/result':return {'searchList':[row(i) for i in (1,2,19)]}
            number=parse_season_title(params['query']).index
            unrelated=[{'video_data':{'series_id':str(61000000+number*10+i),
                                      'series_title':'无关作品'+str(i)}} for i in range(7)]
            return {'suggestionList':[row(number),*unrelated]}
        with patch('web_search.time.monotonic',return_value=0):
            candidates=OfficialWebSearch(transport).candidates(title)
        self.assertEqual({row['series_id'] for row in candidates},{str(51000000+i) for i in range(1,20)})

    def test_full_result_capacity_keeps_space_for_bounded_later_candidate_queries(self):
        from seasons import parse_season_title
        title='系列测试作品'
        def row(number):return {'video_data':{'series_id':str(51000000+number),'series_title':title+str(number)+'季'}}
        noise=[{'video_data':{'series_id':str(61000000+i),'series_title':'无关作品'+str(i)}} for i in range(37)]
        def transport(path,params):
            return ({'searchList':[row(i) for i in (1,2,19)]+noise} if path=='/api/search/result' else
                    {'suggestionList':[row(parse_season_title(params['query']).index)]})
        with patch('web_search.time.monotonic',return_value=0):
            candidates=OfficialWebSearch(transport).candidates(title)
        self.assertTrue({str(51000000+i) for i in range(1,20)}.issubset({row['series_id'] for row in candidates}))
        self.assertLessEqual(len(candidates),128)

    def test_missing_exact_season_uses_short_query_when_full_title_suggestions_omit_it(self):
        from seasons import parse_season_title
        title='系列测试作品，扩展标题3D版'
        rows=[{'video_data':{'series_id':str(51000000+i),'series_title':title+str(i)+'季'}} for i in range(1,20)]
        calls=[]
        def transport(path,params):
            calls.append((path,params['query']))
            if path=='/api/search/result':return {'searchList':[row for i,row in enumerate(rows,1) if i!=17]}
            if params['query']==title+'第十七季':return {'suggestionList':rows[:3]}
            self.assertEqual(params['query'],'系列测试作品第十七季')
            return {'suggestionList':[rows[16]]}
        candidates=OfficialWebSearch(transport).candidates(title)
        self.assertEqual({row['series_id'] for row in candidates},{str(51000000+i) for i in range(1,20)})
        self.assertEqual(len(calls),3)

    def test_missing_season_can_use_arabic_query_without_inventing_future_seasons(self):
        title='同名作品'
        rows=[{'video_data':{'series_id':str(51000000+i),'series_title':title+str(i)+'季'}} for i in (1,2,3)]
        calls=[]
        def transport(path,params):
            calls.append(params['query'])
            if path=='/api/search/result':return {'searchList':[rows[0],rows[2]]}
            return {'suggestionList':[rows[1]] if params['query']==title+'第2季' else []}
        candidates=OfficialWebSearch(transport).candidates(title)
        self.assertEqual({row['series_id'] for row in candidates},{str(51000000+i) for i in (1,2,3)})
        self.assertEqual(calls,[title,title+'第二季',title+'第2季'])

    def test_malformed_upstream_cannot_be_a_successful_empty_result(self):
        for value in ({'code':400},{'suggestionList':None},[]):
            with self.subTest(value=value),self.assertRaises(WebSearchError):OfficialWebSearch(lambda *args:value).suggestions('无敌财神')

    def test_invalid_query_never_reaches_transport(self):
        transport=Mock()
        with self.assertRaises(ValueError):OfficialWebSearch(transport).suggestions('a\nb')
        transport.assert_not_called()

    def client(self,responses):
        client=Mock();client.__enter__=Mock(return_value=client);client.__exit__=Mock(return_value=False)
        client.post.side_effect=[Mock(status_code=status,content=b'bounded',json=Mock(return_value=value)) for status,value in responses]
        return client

    def test_official_playback_uses_only_current_episode_and_clear_allowed_vod(self):
        client=self.client([(200,{'base_resp':{'StatusCode':0},'legacy_play_info':{'main_url':'https://v3-hgweb.qznovelvod.com/fixture.mp4','width':'640','height':'360'}}),(200,{'main_url':'https://v3-hgweb.qznovelvod.com/fixture.mp4'})])
        with patch('web_search.requests.Session',return_value=client):
            tracks=OfficialWebSearch().playback_tracks('11111111','22222222',54,'720p')
        self.assertEqual(tracks[0]['_official_channel'],'website');self.assertFalse(tracks[0]['encrypt_info']['encrypt'])
        self.assertEqual(client.post.call_args_list[0].kwargs['json'],{'item_id':'11111111','series_id':'22222222','definition':'720p'})
        self.assertEqual(len(tracks),1);self.assertEqual(tracks[0]['video_meta']['definition'],'360p')

    def test_website_auth_denials_are_not_misreported_as_episode_entitlement(self):
        for status in (401,403):
            with self.subTest(status=status):
                client=self.client([(status,{'error':'browser_access_denied'}),
                                    (status,{'error':'browser_access_denied'})])
                with patch('web_search.requests.Session',return_value=client),self.assertRaises(WebPlaybackError) as caught:
                    OfficialWebSearch().playback_tracks('11111111','22222222',54,'720p')
                self.assertEqual(caught.exception.code,'WEB_PLAYBACK_UNAVAILABLE')
                self.assertTrue(all(call.kwargs['json']['item_id']=='11111111' for call in client.post.call_args_list))

    def test_untrusted_media_address_is_never_used(self):
        client=self.client([(200,{'main_url':'https://untrusted.example/fixture.mp4'}),(200,{'main_url':'http://127.0.0.1/private.mp4'})])
        with patch('web_search.requests.Session',return_value=client),self.assertRaises(WebPlaybackError):
            OfficialWebSearch().playback_tracks('11111111','22222222',1,'720p')

    def test_unusable_play_info_uses_short_credential_scoped_fallback_cooldown(self):
        valid={'base_resp':{'StatusCode':0},'legacy_play_info':{
            'main_url':'https://v3-hgweb.qznovelvod.com/fixture.mp4'}}
        client=self.client([
            (200,{'base_resp':{'StatusCode':0},'legacy_play_info':{'main_url':''}}),
            (200,{'main_url':'https://v3-hgweb.qznovelvod.com/fallback.mp4'}),
            (200,{'main_url':'https://v3-hgweb.qznovelvod.com/fallback.mp4'}),
            (200,valid),
        ])
        website=OfficialWebSearch()
        with patch('web_search.requests.Session',return_value=client),patch('web_search.time.monotonic',return_value=100.0):
            first=website.playback_tracks('11111111','22222222',1,'1080p')
            second=website.playback_tracks('11111111','22222222',1,'1080p')
        self.assertEqual(len(first),1);self.assertEqual(len(second),1)
        urls=[call.args[0] for call in client.post.call_args_list]
        self.assertTrue(urls[0].endswith('/play-info'))
        self.assertTrue(urls[1].endswith('/fallback-play-info'))
        self.assertTrue(urls[2].endswith('/fallback-play-info'))
        self.assertFalse(any('play-info' in url and 'fallback' not in url for url in urls[2:]))

        client.post.side_effect=[
            Mock(status_code=200,content=b'bounded',json=Mock(return_value=valid)),
            Mock(status_code=200,content=b'bounded',json=Mock(return_value={
                'main_url':'https://v3-hgweb.qznovelvod.com/fallback.mp4'})),
        ]
        before_expired=client.post.call_count
        with patch('web_search.requests.Session',return_value=client),patch('web_search.time.monotonic',return_value=281.0):
            website.playback_tracks('11111111','22222222',1,'1080p')
        self.assertTrue(client.post.call_args_list[before_expired].args[0].endswith('/play-info'))

    def test_reset_fallback_state_forgets_account_scoped_cooldown(self):
        client=self.client([
            (401,{'error':'browser_access_denied'}),
            (200,{'main_url':'https://v3-hgweb.qznovelvod.com/fallback.mp4'}),
            (200,{'main_url':'https://v3-hgweb.qznovelvod.com/play.mp4'}),
            (200,{'main_url':'https://v3-hgweb.qznovelvod.com/play.mp4'}),
        ])
        website=OfficialWebSearch()
        with patch('web_search.requests.Session',return_value=client):
            website.playback_tracks('11111111','22222222',1,'720p')
            website.reset_fallback_state()
            website.playback_tracks('11111111','22222222',1,'720p')
        urls=[call.args[0] for call in client.post.call_args_list]
        self.assertTrue(urls[2].endswith('/play-info'))

if __name__=='__main__':unittest.main()
