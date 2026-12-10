import sys
from pathlib import Path
import unittest
from unittest.mock import Mock
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from web_search import OfficialWebSearch,WebSearchError,WebPlaybackError

class WebSearchTests(unittest.TestCase):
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
                             'series_title':'执掌京师书院，第%d季' % (i+1),
                             'episode_cnt':100}} for i in range(19)]
        transport=Mock(return_value={'searchList':rows})
        candidates=OfficialWebSearch(transport).candidates('执掌京师书院')
        self.assertEqual(len(candidates),19)
        transport.assert_called_once_with('/api/search/result',{'aid':'8662','query':'执掌京师书院'})

    def test_season_candidates_fall_back_to_all_available_suggestions_on_result_outage(self):
        rows=[{'video_data':{'series_id':str(7663491547907755000+i),
                             'series_title':'执掌京师书院，第%d季' % (i+1),
                             'episode_cnt':100}} for i in range(10)]
        def transport(path,_params):
            if path=='/api/search/result':raise WebSearchError('fixed result outage')
            return {'suggestionList':rows}
        candidates=OfficialWebSearch(transport).candidates('执掌京师书院')
        self.assertEqual(len(candidates),10)
        self.assertEqual(candidates[-1]['series_id'],rows[-1]['video_data']['series_id'])

    def test_season_candidates_fill_known_gaps_when_full_results_are_unavailable(self):
        title='执掌京师书院，誉满国子监3D版'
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
        title='执掌京师书院'
        rows=[{'video_data':{'series_id':'51000001','series_title':title}},
              {'video_data':{'series_id':'61000099','series_title':'无关作品99季'}}]
        transport=Mock(return_value={'searchList':rows})
        candidates=OfficialWebSearch(transport).candidates(title)
        self.assertEqual(len(candidates),2)
        transport.assert_called_once()

    def test_gap_probe_budget_retains_partial_candidates_without_requesting_future_seasons(self):
        title='执掌京师书院'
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
        title='执掌京师书院'
        initial=[{'video_data':{'series_id':str(51000000+i),
                               'series_title':title+str(i)+'季'}} for i in (1,19)]
        transport=Mock(return_value={'searchList':initial})
        with patch('web_search.time.monotonic',side_effect=[0,21]):
            candidates=OfficialWebSearch(transport).candidates(title)
        self.assertEqual(len(candidates),2)
        transport.assert_called_once()

    def test_autocomplete_remains_limited_to_eight_rows_even_with_larger_requested_limit(self):
        rows=[{'video_data':{'series_id':str(51000000+i),'series_title':'作品'+str(i)}} for i in range(19)]
        self.assertEqual(len(OfficialWebSearch(lambda *args:{'suggestionList':rows}).suggestions('作品',40)),8)

    def test_unrelated_gap_results_cannot_crowd_out_the_remaining_seasons(self):
        from seasons import parse_season_title
        title='执掌京师书院'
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
        title='执掌京师书院'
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
        title='执掌京师书院，誉满国子监3D版'
        rows=[{'video_data':{'series_id':str(51000000+i),'series_title':title+str(i)+'季'}} for i in range(1,20)]
        calls=[]
        def transport(path,params):
            calls.append((path,params['query']))
            if path=='/api/search/result':return {'searchList':[row for i,row in enumerate(rows,1) if i!=17]}
            if params['query']==title+'第十七季':return {'suggestionList':rows[:3]}
            self.assertEqual(params['query'],'执掌京师书院第十七季')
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

if __name__=='__main__':unittest.main()
