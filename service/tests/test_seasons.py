"""红果桌面季信息与批量季数摘要单测。

参考：service/seasons.py 的 SeasonResolver（overview/resolve/summaries）与 _metadata 契约。
流程：
1) 校验系列发现、官方合集链接、回退补全、并发去重与缓存失效策略；
2) 校验 summaries(ids) 缓存命中复用、未命中批量投影、20 项限额与去重校验、缓存隔离及不完整缓存回退。
"""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from seasons import SeasonLookupError, SeasonResolver, parse_season_title
from web_search import OfficialWebSearch, WebSearchError


CURRENT = "12345678"
NEXT = "23456789"
THIRD = "34567890"
OTHER = "45678901"
ALBUM = "987654321"


def metadata(sid, title, *, season=0, album="", actors=("甲", "乙"), kind=1, **extras):
    return {"series_id": sid, "series_title": title, "content_type": kind,
            "season_index": season, "related_album_id": album, "is_multi_season": bool(album),
            "celebrities": [{"nickname": actor} for actor in actors], **extras}


class FixtureSDK:
    def __init__(self, values):
        self.values = {row["series_id"]: row for row in values}
        self.api = Mock(side_effect=self._api)
        self.search_rows = list(self.values.values())

    @staticmethod
    def _episodes_body(ids):
        return {"series_id": ids}

    @staticmethod
    def _parse_search_cell(row):
        return {"series_id": row["series_id"], "title": row["series_title"], "episode_cnt": 10}

    def _api(self, method, path, **kwargs):
        if method == "GET":
            return {"search_tabs": [{"tab_type": 29, "data": deepcopy(self.search_rows), "has_more": False}]}
        ids = kwargs["body"]["series_id"].split(",")
        return {"data": {sid: {"video_data": deepcopy(self.values[sid])} for sid in ids}}


class ObservedCondition(threading.Condition):
    """Confirm a second caller actually waited; no scheduling sleeps are needed."""
    def __init__(self, waiting):
        super().__init__()
        self.waiting = waiting

    def wait(self, *args, **kwargs):
        self.waiting.set()
        return super().wait(*args, **kwargs)


class SeasonTests(unittest.TestCase):
    def resolver(self, values, **kwargs):
        sdk = FixtureSDK(values)
        detail = Mock(side_effect=lambda sid: {"series": {"id": sid, "title": sdk.values[sid]["series_title"]},
                                             "episodes": [{"index": 2}, {"index": 1}]})
        read = Mock(side_effect=lambda label, loader: loader())
        resolver = SeasonResolver(sdk, detail, read, **kwargs)
        return resolver, sdk, detail

    def large_question_family(self, *, recommendation_tail=0, **kwargs):
        title = "谁说没灵根不能修仙的？之无灵证道"
        ids = [str(12000000 + number) for number in range(1, 47)]
        rows = [metadata(sid, title + (str(number) + "季" if number > 1 else ""),
                         season=number, album=ALBUM, total_episode=number + 77,
                         video_list=[{"vid_index": 1, "vid": str(22000000 + number)}])
                for number, sid in enumerate(ids, 1)]
        extras = [metadata(str(32000000 + number), "无关推荐" + str(number), total_episode=8)
                  for number in range(recommendation_tail)]
        resolver, sdk, detail = self.resolver([*rows, *extras], **kwargs)
        def pages(method, path, **options):
            if method != "GET":
                return sdk._api(method, path, **options)
            params = options["extra_query"]
            if params["query"] != "谁说没灵根不能修仙":
                return {"search_tabs": [{"tab_type": 29, "data": [rows[0], rows[-2]], "has_more": False}]}
            offset = int(params["offset"])
            size = 6 if offset == 0 else 10
            candidates = [*rows, *extras]
            return {"search_tabs": [{"tab_type": 29, "data": deepcopy(candidates[offset:offset + size]),
                    "has_more": offset + size < len(candidates), "next_offset": offset + size}]}
        sdk.api.side_effect = pages
        return resolver, sdk, detail, ids

    def test_question_subtitle_family_discovers_all_46_seasons_beyond_the_old_40_cap(self):
        resolver, sdk, detail, ids = self.large_question_family()
        result = resolver.overview(ids[0])
        self.assertEqual([row["season"] for row in result["seasons"]], list(range(1, 47)))
        self.assertTrue(result["complete"])
        self.assertEqual(result["seasons"][0]["series"]["totalEpisodes"], 78)
        queries = [call.kwargs["extra_query"]["query"] for call in sdk.api.call_args_list if call.args[0] == "GET"]
        self.assertEqual(set(queries), {"谁说没灵根不能修仙"})
        self.assertGreater(len(queries), 4)
        detail.assert_not_called()

    def test_real_drama_tab_returns_all_official_seasons_not_comprehensive_recommendations(self):
        title = '无敌财神！我觉醒了唯一隐藏职业'
        ids = [str(12000000 + index) for index in range(1, 7)]
        rows = [metadata(sid, title + (str(index) + '季' if index > 1 else ''), season=index,
                         album=ALBUM, total_episode=index + 76) for index, sid in enumerate(ids, 1)]
        resolver, sdk, _ = self.resolver(rows)
        def selected(method, path, **options):
            if method == 'GET':
                return {'selected_tab_idx': 1, 'search_tabs': [
                    {'tab_type': 11, 'title': '综合', 'data': [rows[0]], 'has_more': False},
                    {'tab_type': 29, 'title': '剧集', 'data': rows, 'has_more': False}]}
            return sdk._api(method, path, **options)
        sdk.api.side_effect = selected
        overview = resolver.overview(ids[0])
        self.assertEqual([row['season'] for row in overview['seasons']], list(range(1, 7)))
        calls = [call for call in sdk.api.call_args_list if call.args[0] == 'GET']
        self.assertEqual(calls[0].kwargs['extra_query']['tab_type'], '29')

    def web_family(self):
        title = '无敌财神！我觉醒了唯一隐藏职业'
        ids = [str(12000000 + index) for index in range(1, 7)]
        rows = [metadata(sid, title + (str(index) + '季' if index > 1 else ''), season=index,
                         album=ALBUM, total_episode=index + 76,
                         video_list=[{'vid_index':1, 'vid':str(22000000+index)}]) for index, sid in enumerate(ids, 1)]
        fallback = Mock(return_value=[{'series_id':row['series_id'], 'title':row['series_title']} for row in rows])
        resolver, sdk, detail = self.resolver(rows, search_fallback=fallback)
        return resolver, sdk, detail, fallback, rows, ids

    def test_web_candidates_fill_only_current_mobile_discovery_and_keep_official_links(self):
        resolver, sdk, detail, fallback, rows, ids = self.web_family()
        sdk.search_rows = rows[:1]
        overview = resolver.overview(ids[0])
        self.assertEqual([row['season'] for row in overview['seasons']], list(range(1, 7)))
        self.assertFalse(overview['complete'])
        self.assertEqual(overview['source'], 'official')
        self.assertEqual(resolver.resolve(ids[0])['next']['id'], ids[1])
        fallback.assert_called_once_with(parse_season_title(rows[0]['series_title']).base)
        detail.assert_not_called()

    def test_web_candidates_can_restore_mobile_search_outage_without_claiming_complete(self):
        resolver, sdk, _, fallback, rows, ids = self.web_family()
        def unavailable(method, path, **options):
            if method == 'GET':raise SeasonLookupError('固定手机搜索失败')
            return sdk._api(method, path, **options)
        sdk.api.side_effect = unavailable
        overview = resolver.overview(ids[0])
        self.assertEqual(len(overview['seasons']), 6)
        self.assertFalse(overview['complete'])
        self.assertEqual(overview['source'], 'official')
        fallback.assert_called_once()

    def test_cached_web_suggestions_restore_verified_seasons_across_threads_during_search_outage(self):
        title = '墨染江湖之天下归心'
        ids = [CURRENT, NEXT, THIRD]
        rows = [metadata(sid, title + (str(number) + '季' if number > 1 else ''),
                         season=number, album=ALBUM, total_episode=total,
                         video_list=[{'vid_index': 1, 'vid': str(22000000 + number)}])
                for number, (sid, total) in enumerate(zip(ids, (409, 225, 115)), 1)]
        rows.extend([metadata(OTHER, '无关推荐', season=4, album='111111111', total_episode=999),
                     metadata('56789012', title + '4季', season=4, album='111111111', total_episode=999),
                     metadata('67890123', title + '4季', season=4, album=ALBUM, kind=2, total_episode=999)])
        # Candidate titles/counts are deliberately wrong; only official detail
        # album, type, season index and supplemented totals establish the family.
        site_rows = [{'video_data': {'series_id': row['series_id'],
                                    'series_title': title + '9季', 'episode_cnt': 999}}
                     for row in rows]
        offline, website_calls = [False], []
        def transport(path, params):
            website_calls.append((threading.get_ident(), path, params['query']))
            if offline[0]:raise WebSearchError('fixed website outage')
            self.assertEqual(path, '/api/search/suggestion')
            return {'suggestionList': deepcopy(site_rows)}
        website = OfficialWebSearch(transport)
        warmed, errors = [], []
        def warm_suggestions():
            try:
                warmed.extend(website.suggestions(title))
            except Exception as error:
                errors.append(error)
        worker = threading.Thread(target=warm_suggestions)
        worker.start()
        worker.join(timeout=3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual([row['series_id'] for row in warmed], [row['series_id'] for row in rows])
        offline[0] = True
        resolver, sdk, detail = self.resolver(rows, search_fallback=website.candidates)
        def unavailable_search(method, path, **options):
            if method == 'GET':raise SeasonLookupError('固定手机搜索失败')
            result = sdk._api(method, path, **options)
            if ',' in options['body']['series_id']:
                for sid in (NEXT, THIRD):
                    result['data'][sid]['video_data'].pop('total_episode')
            return result
        sdk.api.side_effect = unavailable_search

        overview = resolver.overview(CURRENT)

        self.assertEqual([row['season'] for row in overview['seasons']], [1, 2, 3])
        self.assertEqual([row['series']['id'] for row in overview['seasons']], ids)
        self.assertEqual([row['series']['totalEpisodes'] for row in overview['seasons']], [409, 225, 115])
        self.assertEqual(overview['source'], 'official')
        self.assertFalse(overview['complete'])
        self.assertIn('warning', overview)
        self.assertEqual([call[1:] for call in website_calls], [('/api/search/suggestion', title),
                         ('/api/search/result', title), ('/api/search/suggestion', title)])
        self.assertNotEqual(website_calls[0][0], website_calls[1][0])
        single_reads = [call.kwargs['body']['series_id'] for call in sdk.api.call_args_list
                        if call.args[0] == 'POST' and ',' not in call.kwargs['body']['series_id']]
        self.assertCountEqual(single_reads, ids)
        detail.assert_not_called()

    def test_web_candidates_fill_gaps_when_mobile_discovery_only_has_first_and_sixth(self):
        resolver, sdk, _, fallback, rows, ids = self.web_family()
        sdk.search_rows = [rows[0], rows[-1]]
        overview = resolver.overview(ids[0])
        self.assertEqual([row['season'] for row in overview['seasons']], list(range(1, 7)))
        self.assertFalse(overview['complete'])
        fallback.assert_called_once()

    def test_official_result_fallback_restores_all_19_seasons_when_mobile_search_has_gaps(self):
        title = '系列测试作品，扩展标题3D版'
        ids = [str(51000000 + number) for number in range(1, 20)]
        rows = [metadata(sid, title + (str(number) + '季' if number > 1 else ''),
                         season=number, album=ALBUM, total_episode=number + 100)
                for number, sid in enumerate(ids, 1)]
        site_rows = [{'video_data': {'series_id': row['series_id'],
                                     'series_title': row['series_title'],
                                     'episode_cnt': row['total_episode']}} for row in rows]
        def transport(path, _params):
            if path == '/api/search/suggestion':
                return {'suggestionList': [*site_rows[:7],site_rows[10]]}
            if path == '/api/search/result':
                return {'searchList': site_rows}
            raise AssertionError('unexpected website endpoint')
        website = OfficialWebSearch(transport)
        resolver, sdk, _ = self.resolver(rows, search_fallback=website.candidates)
        # Match the real partial set visible in the report: 1-7, 11 and 18.
        sdk.search_rows = [*rows[:7], rows[10], rows[17]]

        overview = resolver.overview(ids[17])

        self.assertEqual([row['season'] for row in overview['seasons']], list(range(1, 20)))
        self.assertFalse(overview['complete'])

    def test_official_suggestion_gap_probes_restore_19_seasons_without_skipping_identity_checks(self):
        title='系列测试作品，扩展标题3D版'
        ids=[str(51000000+number) for number in range(1,20)]
        rows=[metadata(sid,title+(str(number)+'季' if number>1 else ''),
                       season=number,album=ALBUM,total_episode=number+100)
              for number,sid in enumerate(ids,1)]
        other=metadata('61000009',title+'9季',season=9,album='876543210',total_episode=999)
        def site(row):
            return {'video_data':{'series_id':row['series_id'],'series_title':row['series_title']}}
        initial=[site(rows[number-1]) for number in (1,2,19,3,4,12,8,5,6)]
        def transport(path,params):
            if path=='/api/search/result':raise WebSearchError('fixed result outage')
            if params['query'] in (title,parse_season_title(title).base):return {'suggestionList':initial}
            number=parse_season_title(params['query']).index
            if number==17 and params['query'].startswith(parse_season_title(title).base):
                return {'suggestionList':[site(rows[0]),site(other)]}
            return {'suggestionList':[site(rows[number-1]),site(other)]}
        resolver,sdk,_=self.resolver([*rows,other],search_fallback=OfficialWebSearch(transport).candidates)
        sdk.search_rows=[*rows[:7],rows[10],rows[17]]
        overview=resolver.overview(ids[17])
        self.assertEqual([row['season'] for row in overview['seasons']],list(range(1,20)))
        self.assertEqual([row['series']['id'] for row in overview['seasons']],ids)
        self.assertFalse(overview['complete'])
        self.assertEqual(resolver.resolve(ids[17])['next']['id'],ids[18])
        self.assertEqual(resolver.resolve(ids[18])['status'],'none')

    def test_web_failure_keeps_existing_mobile_rows_as_partial_and_refresh_is_retryable(self):
        resolver, sdk, _, fallback, rows, ids = self.web_family()
        sdk.search_rows = rows[:2]
        fallback.side_effect = SeasonLookupError('固定官网失败')
        # Force an incomplete discovery so both channels are necessary.
        def partial(method, path, **options):
            if method == 'GET':
                offset = options['extra_query']['offset']
                if offset != '0':raise SeasonLookupError('固定后页失败')
                return {'search_tabs':[{'tab_type':29, 'data':rows[:2], 'has_more':True,'next_offset':2}]}
            return sdk._api(method, path, **options)
        sdk.api.side_effect = partial
        overview = resolver.overview(ids[0])
        self.assertEqual([row['season'] for row in overview['seasons']], [1, 2])
        self.assertFalse(overview['complete'])
        self.assertLessEqual(resolver.values[ids[0]][0], resolver.clock() + resolver.empty_ttl)
        fallback.side_effect = None
        self.assertEqual(len(resolver.overview(ids[0], refresh=True)['seasons']), 6)

    def test_both_discovery_sources_failing_preserves_original_error_and_has_no_empty_cache(self):
        resolver, sdk, _, fallback, rows, ids = self.web_family()
        original = SeasonLookupError('固定手机原始失败')
        def unavailable(method, path, **options):
            if method == 'GET':raise original
            return sdk._api(method, path, **options)
        sdk.api.side_effect = unavailable
        fallback.side_effect = RuntimeError('固定官网失败')
        with self.assertRaises(SeasonLookupError) as caught:resolver.overview(ids[0])
        self.assertIs(caught.exception, original)
        self.assertFalse(resolver.values)

    def test_web_candidates_still_reject_other_official_album_and_invalid_entries(self):
        resolver, sdk, _, fallback, rows, ids = self.web_family()
        sdk.search_rows = rows[:1]
        sdk.values[OTHER] = metadata(OTHER, rows[0]['series_title'] + '7季', season=7,
                                     album='111111111', total_episode=20)
        fallback.return_value.extend([{'series_id':OTHER, 'title':sdk.values[OTHER]['series_title']},
                                       {'series_id':'invalid', 'title':'无效'}, 'invalid'])
        overview = resolver.overview(ids[0])
        self.assertEqual([row['season'] for row in overview['seasons']], list(range(1, 7)))
        self.assertNotIn(OTHER, [row['series']['id'] for row in overview['seasons']])

    def test_verified_mobile_family_does_not_need_optional_website_reads(self):
        resolver, sdk, _, fallback, rows, ids = self.web_family()
        overview = resolver.overview(ids[0])
        self.assertEqual(len(overview['seasons']), 6)
        self.assertTrue(overview['complete'])
        fallback.assert_not_called()

    def test_official_family_snapshot_is_reused_from_middle_season_without_requery(self):
        resolver, sdk, _, ids = self.large_question_family()
        resolver.overview(ids[0])
        calls = sdk.api.call_count
        result = resolver.overview(ids[44])
        self.assertEqual(result["currentSeason"], 45)
        self.assertEqual([row["season"] for row in result["seasons"]], list(range(1, 47)))
        self.assertEqual(resolver.resolve(ids[44])["next"]["id"], ids[45])
        self.assertEqual(sdk.api.call_count, calls)

    def test_recommendation_tail_stays_partial_with_short_cache_and_refresh(self):
        now = [100.0]
        resolver, sdk, _, ids = self.large_question_family(recommendation_tail=100,
                         ttl=600, empty_ttl=120, clock=lambda: now[0])
        result = resolver.overview(ids[0])
        self.assertEqual(len(result["seasons"]), 46)
        self.assertFalse(result["complete"])
        self.assertIn("warning", result)
        self.assertLessEqual(resolver.values[ids[0]][0] - now[0], 120)
        queries = [call for call in sdk.api.call_args_list if call.args[0] == "GET"]
        self.assertLess(len(queries), 12)
        count = sdk.api.call_count
        middle = resolver.overview(ids[44])
        self.assertFalse(middle["complete"])
        self.assertEqual(sdk.api.call_count, count)
        resolver.overview(ids[0], refresh=True)
        self.assertGreater(sdk.api.call_count, count)

    def test_large_family_missing_totals_uses_at_most_two_single_series_readers(self):
        resolver, sdk, _, ids = self.large_question_family()
        original = sdk.api.side_effect
        guard = threading.Lock()
        active, peak = [0], [0]
        def metadata_reads(method, path, **options):
            series = options.get("body", {}).get("series_id", "")
            if method == "POST" and "," in series:
                result = original(method, path, **options)
                for entry in result["data"].values():
                    entry["video_data"].pop("total_episode")
                return result
            if method == "POST" and series != ids[0]:
                with guard:
                    active[0] += 1
                    peak[0] = max(peak[0], active[0])
                try:
                    time.sleep(.005)
                    return original(method, path, **options)
                finally:
                    with guard:
                        active[0] -= 1
            return original(method, path, **options)
        sdk.api.side_effect = metadata_reads
        self.assertEqual(len(resolver.overview(ids[0])["seasons"]), 46)
        self.assertEqual(peak[0], 2)
        self.assertEqual(active[0], 0)

    def test_large_family_one_metadata_failure_keeps_verified_members_without_skipping_missing_next(self):
        resolver, sdk, _, ids = self.large_question_family()
        original = sdk.api.side_effect
        failing = [True]
        def unavailable_member(method, path, **options):
            series = options.get("body", {}).get("series_id", "")
            if method == "POST" and series == ids[1] and failing[0]:
                raise SeasonLookupError("固定第二季补读失败")
            result = original(method, path, **options)
            if method == "POST" and "," in series:
                for entry in result["data"].values():
                    entry["video_data"].pop("total_episode")
            return result
        sdk.api.side_effect = unavailable_member
        overview = resolver.overview(ids[0])
        self.assertEqual(len(overview["seasons"]), 45)
        self.assertFalse(overview["complete"])
        self.assertNotIn(2, [row["season"] for row in overview["seasons"]])
        following = resolver.resolve(ids[0])
        self.assertEqual(following["status"], "none")
        self.assertIsNone(following["next"])
        failing[0] = False
        self.assertEqual(len(resolver.overview(ids[0], refresh=True)["seasons"]), 46)

    def test_small_family_one_supplement_failure_keeps_verified_seasons_and_refresh_fills_the_gap(self):
        ids = [str(12000000 + number) for number in range(1, 6)]
        rows = [metadata(sid, "合成小家族" + (str(number) if number > 1 else ""), season=number,
                         album=ALBUM, total_episode=number + 20,
                         video_list=[{"vid_index": 1, "vid": str(22000000 + number)}])
                for number, sid in enumerate(ids, 1)]
        now = [100.0]
        resolver, sdk, detail = self.resolver(rows, clock=lambda: now[0], ttl=600, empty_ttl=2)
        failing = [True]
        def supplement(method, path, **options):
            requested = options.get("body", {}).get("series_id", "")
            if method == "POST" and requested == ids[1] and failing[0]:
                raise SeasonLookupError("固定第二季补读失败")
            result = sdk._api(method, path, **options)
            if method == "POST" and "," in requested:
                for entry in result["data"].values():
                    entry["video_data"].pop("total_episode")
            return result
        sdk.api.side_effect = supplement

        first = resolver.overview(ids[0])

        self.assertEqual([row["season"] for row in first["seasons"]], [1, 3, 4, 5])
        self.assertFalse(first["complete"])
        self.assertIn("warning", first)
        self.assertLessEqual(resolver.values[ids[0]][0], now[0] + 2)
        self.assertIsNone(resolver.resolve(ids[0])["next"])
        detail.assert_not_called()
        failing[0] = False
        refreshed = resolver.overview(ids[0], refresh=True)
        self.assertTrue(refreshed["complete"])
        self.assertEqual([row["season"] for row in refreshed["seasons"]], [1, 2, 3, 4, 5])
        self.assertEqual(resolver.resolve(ids[0])["next"]["id"], ids[1])
        self.assertEqual([row["season"] for row in first["seasons"]], [1, 3, 4, 5])

    def test_omitted_or_malformed_batch_candidate_cannot_erase_the_other_verified_seasons(self):
        for malformed in (None, {"video_data": "invalid"}, {"video_data": {}}):
            with self.subTest(malformed=malformed):
                resolver, sdk, _ = self.resolver([
                    metadata(CURRENT, "合成批次", season=1, album=ALBUM, total_episode=12),
                    metadata(NEXT, "合成批次2", season=2, album=ALBUM, total_episode=22),
                    metadata(THIRD, "合成批次3", season=3, album=ALBUM, total_episode=32)])
                failing = [True]
                def omitted(method, path, **options):
                    result = sdk._api(method, path, **options)
                    if method == "POST" and "," in options["body"]["series_id"] and failing[0]:
                        if malformed is None:
                            result["data"].pop(NEXT)
                        else:
                            result["data"][NEXT] = malformed
                    return result
                sdk.api.side_effect = omitted

                first = resolver.overview(CURRENT)

                self.assertEqual([row["season"] for row in first["seasons"]], [1, 3])
                self.assertFalse(first["complete"])
                self.assertIsNone(resolver.resolve(CURRENT)["next"])
                failing[0] = False
                self.assertEqual([row["season"] for row in resolver.overview(CURRENT, refresh=True)["seasons"]], [1, 2, 3])

    def test_one_failed_metadata_batch_keeps_other_batches_and_never_skips_missing_next(self):
        ids = [str(12000000 + number) for number in range(1, 25)]
        resolver, sdk, _ = self.resolver([
            metadata(sid, "合成分批" + (str(number) if number > 1 else ""), season=number,
                     album=ALBUM, total_episode=number + 10)
            for number, sid in enumerate(ids, 1)])
        failed = []
        def unavailable_batch(method, path, **options):
            requested = options.get("body", {}).get("series_id", "").split(",")
            if method == "POST" and len(requested) == 20:
                failed.append(True)
                raise SeasonLookupError("固定一个批次失败")
            return sdk._api(method, path, **options)
        sdk.api.side_effect = unavailable_batch

        first = resolver.overview(ids[0])

        self.assertEqual(failed, [True])
        self.assertEqual([row["season"] for row in first["seasons"]], [1, 22, 23, 24])
        self.assertFalse(first["complete"])
        self.assertIsNone(resolver.resolve(ids[0])["next"])
        sdk.api.side_effect = sdk._api
        self.assertEqual(len(resolver.overview(ids[0], refresh=True)["seasons"]), 24)

    def test_optional_season_count_failure_keeps_current_and_other_verified_members(self):
        resolver, _, detail = self.resolver([
            metadata(CURRENT, "合成详情", season=1, album=ALBUM, total_episode=12),
            metadata(NEXT, "合成详情2", season=2, album=ALBUM),
            metadata(THIRD, "合成详情3", season=3, album=ALBUM, total_episode=32)])
        original = detail.side_effect
        detail.side_effect = RuntimeError("固定单季集数失败")

        first = resolver.overview(CURRENT)

        self.assertEqual([row["season"] for row in first["seasons"]], [1, 3])
        self.assertFalse(first["complete"])
        self.assertIsNone(resolver.resolve(CURRENT)["next"])
        detail.side_effect = original
        self.assertEqual(len(resolver.overview(CURRENT, refresh=True)["seasons"]), 3)

    def test_partial_overview_after_cached_resolve_shortens_ttl_and_invalidates_aliases(self):
        now = [100.0]
        resolver, _, detail = self.resolver([
            metadata(CURRENT, "合成视图", season=1, album=ALBUM, total_episode=12),
            metadata(NEXT, "合成视图2", season=2, album=ALBUM, total_episode=22,
                     video_list=[{"vid_index": 1, "vid": "11111111"}]),
            metadata(THIRD, "合成视图3", season=3, album=ALBUM)],
            clock=lambda: now[0], ttl=600, empty_ttl=2)
        self.assertEqual(resolver.resolve(CURRENT)["next"]["id"], NEXT)
        detail.side_effect = RuntimeError("固定可选第三季集数失败")

        overview = resolver.overview(CURRENT)

        self.assertEqual([row["season"] for row in overview["seasons"]], [1, 2])
        self.assertFalse(overview["complete"])
        self.assertLessEqual(resolver.values[CURRENT][0], now[0] + 2)
        self.assertNotIn(THIRD, resolver.values)
        self.assertIsNone(resolver.resolve(NEXT)["next"])

    def test_partial_refresh_still_rejects_other_albums_and_explicitly_disabled_links(self):
        failing_id = "56789012"
        rows = [metadata(CURRENT, "合成验证", season=1, album=ALBUM, total_episode=12),
                metadata(NEXT, "合成验证2", season=2, album="111111111", total_episode=22),
                metadata(THIRD, "合成验证3", season=3, album=ALBUM, total_episode=32),
                metadata(OTHER, "合成验证2", season=2, album=ALBUM, total_episode=22),
                metadata(failing_id, "合成验证4", season=4, album=ALBUM, total_episode=42)]
        rows[3]["is_multi_season"] = False
        resolver, sdk, _ = self.resolver(rows)
        def partial(method, path, **options):
            result = sdk._api(method, path, **options)
            if method == "POST" and "," in options["body"]["series_id"]:
                result["data"].pop(failing_id)
            return result
        sdk.api.side_effect = partial
        overview = resolver.overview(CURRENT, refresh=True)
        self.assertEqual([row["series"]["id"] for row in overview["seasons"]], [CURRENT, THIRD])
        self.assertFalse(overview["complete"])
        self.assertIsNone(resolver.resolve(CURRENT)["next"])

    def test_later_discovery_failure_keeps_known_seasons_partial_and_does_not_invent_a_gap(self):
        rows = [metadata(CURRENT, "春风", season=1, album=ALBUM, total_episode=12),
                metadata(THIRD, "春风第三季", season=3, album=ALBUM, total_episode=31)]
        resolver, sdk, _ = self.resolver(rows)
        reads = [0]
        def interrupted(method, path, **options):
            if method == "GET":
                reads[0] += 1
                if reads[0] > 1:
                    raise SeasonLookupError("固定后页失败")
                return {"search_tabs": [{"tab_type": 29, "data": deepcopy(rows), "has_more": True, "next_offset": 2}]}
            return sdk._api(method, path, **options)
        sdk.api.side_effect = interrupted
        overview = resolver.overview(CURRENT)
        self.assertEqual([row["season"] for row in overview["seasons"]], [1, 3])
        self.assertFalse(overview["complete"])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")
        self.assertIsNone(resolver.resolve(CURRENT)["next"])
        sdk.api.side_effect = sdk._api
        self.assertTrue(resolver.overview(CURRENT, refresh=True)["complete"])

    def test_discovery_candidates_remain_bounded_and_a_cap_is_not_complete(self):
        resolver, sdk, _, _ = self.large_question_family()
        many = [metadata(str(42000000 + number), "春风第二季", total_episode=8) for number in range(200)]
        sdk.api.side_effect = lambda *args, **options: {"search_tabs": [{"tab_type": 29, "data": many, "has_more": True,
                                                                       "next_offset": 200}]}
        candidates = resolver._search_query("春风", family_base="春风")
        self.assertEqual(len(candidates), 128)
        self.assertFalse(candidates.complete)
        self.assertEqual(sdk.api.call_count, 1)

    def concurrent_season_calls(self, calls, *, fail=False):
        resolver, sdk, _ = self.resolver([
            metadata(CURRENT, "合成并发", season=1, album=ALBUM, total_episode=12,
                     video_list=[{"vid_index": 1, "vid": "11111111"}]),
            metadata(NEXT, "合成并发2", season=2, album=ALBUM, total_episode=22,
                     video_list=[{"vid_index": 1, "vid": "22222222"}])])
        started, waiting, release = threading.Event(), threading.Event(), threading.Event()
        resolver.condition = ObservedCondition(waiting)
        original = sdk._api
        failure = SeasonLookupError("固定并发搜索失败")
        def delayed(method, path, **options):
            if method == "GET":
                started.set()
                if not release.wait(timeout=3):
                    raise AssertionError("concurrent caller was not released")
                if fail:
                    raise failure
            return original(method, path, **options)
        sdk.api.side_effect = delayed
        results, errors = [], []
        def invoke(operation, refresh):
            try:
                results.append(getattr(resolver, operation)(CURRENT, refresh=refresh))
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=invoke, args=call) for call in calls]
        try:
            threads[0].start()
            self.assertTrue(started.wait(timeout=3))
            threads[1].start()
            self.assertTrue(waiting.wait(timeout=3))
        finally:
            release.set()
            for thread in threads:
                if thread.ident is not None:
                    thread.join(timeout=3)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        searches = [call for call in sdk.api.call_args_list if call.args[0] == "GET"]
        self.assertEqual(len(searches), 1)
        if fail:
            self.assertEqual(results, [])
            self.assertEqual(errors, [failure, failure])
            self.assertFalse(resolver.values)
            sdk.api.side_effect = sdk._api
            self.assertEqual(len(resolver.overview(CURRENT)["seasons"]), 2)
        else:
            self.assertEqual(errors, [])
            self.assertEqual(len(results), 2)
            self.assertEqual(sdk.api.call_count, 3)
        self.assertFalse(resolver.running)
        return results

    def test_parallel_refreshes_share_one_discovery_and_return_independent_results(self):
        results = self.concurrent_season_calls([("overview", True), ("overview", True)])
        results[0]["seasons"].clear()
        self.assertEqual(len(results[1]["seasons"]), 2)

    def test_refresh_and_ordinary_lookup_join_the_same_inflight_discovery(self):
        for calls in ([("overview", False), ("overview", True)],
                      [("overview", True), ("overview", False)],
                      [("resolve", False), ("overview", True)],
                      [("overview", True), ("resolve", True)]):
            with self.subTest(calls=calls):
                self.concurrent_season_calls(calls)

    def test_parallel_refresh_failure_is_shared_and_the_next_call_can_retry(self):
        self.concurrent_season_calls([("overview", True), ("overview", True)], fail=True)

    def test_older_family_lookup_cannot_restore_a_member_rejected_by_a_newer_alias_refresh(self):
        for capacity in (1, 128):
            for operation, refresh in (("overview", True), ("resolve", False)):
                with self.subTest(capacity=capacity, operation=operation):
                    rows = [metadata(CURRENT, "合成快照顺序", season=1, album=ALBUM, total_episode=12,
                                     video_list=[{"vid_index": 1, "vid": "11111111"}]),
                            metadata(NEXT, "合成快照顺序2", season=2, album=ALBUM, total_episode=22,
                                     video_list=[{"vid_index": 1, "vid": "22222222"}]),
                            metadata(THIRD, "合成快照顺序3", season=3, album=ALBUM, total_episode=32,
                                     video_list=[{"vid_index": 1, "vid": "33333333"}])]
                    resolver, sdk, _ = self.resolver(rows, capacity=capacity)
                    resolver.overview(CURRENT)
                    ready, release = threading.Event(), threading.Event()
                    results, errors = [], []
                    def delayed_read(_label, load):
                        result = load()
                        if threading.current_thread() is older:
                            ready.set()
                            if not release.wait(timeout=3):
                                raise AssertionError("older family lookup was not released")
                        return result
                    resolver.read = delayed_read
                    def lookup():
                        try:
                            results.append(getattr(resolver, operation)(CURRENT, refresh=refresh))
                        except Exception as error:
                            errors.append(error)
                    older = threading.Thread(target=lookup)
                    try:
                        older.start()
                        self.assertTrue(ready.wait(timeout=3))
                        sdk.values[NEXT]["is_multi_season"] = False
                        newer = resolver.overview(THIRD, refresh=True)
                        self.assertEqual([row["season"] for row in newer["seasons"]], [1, 3])
                    finally:
                        release.set()
                        older.join(timeout=3)
                    self.assertFalse(older.is_alive())
                    self.assertEqual(errors, [])
                    self.assertEqual(len(results), 1)
                    calls = sdk.api.call_count

                    cached = resolver.overview(THIRD)

                    self.assertEqual([row["season"] for row in cached["seasons"]], [1, 3])
                    self.assertEqual(sdk.api.call_count, calls)
                    self.assertNotIn(NEXT, resolver.values)
                    if capacity > 1:
                        self.assertIsNone(resolver.resolve(CURRENT)["next"])
                    self.assertFalse(resolver.running)

    def test_unidentified_older_family_read_cannot_publish_after_newer_family_is_evicted(self):
        rows = [metadata(CURRENT, "合成未知顺序", season=1, album=ALBUM, total_episode=12),
                metadata(NEXT, "合成未知顺序2", season=2, album=ALBUM, total_episode=22),
                metadata(THIRD, "合成未知顺序3", season=3, album=ALBUM, total_episode=32),
                metadata(OTHER, "另一合成家族", total_episode=9)]
        resolver, sdk, _ = self.resolver(rows, capacity=1)
        ready, release = threading.Event(), threading.Event()
        results, errors = [], []
        def delayed(method, path, **options):
            value = sdk._api(method, path, **options)
            if threading.current_thread() is older and method == "POST" and options["body"]["series_id"] == CURRENT:
                ready.set()
                if not release.wait(timeout=3):raise AssertionError("unidentified read was not released")
            return value
        sdk.api.side_effect = delayed
        def lookup():
            try:results.append(resolver.overview(CURRENT))
            except Exception as error:errors.append(error)
        older = threading.Thread(target=lookup)
        try:
            older.start();self.assertTrue(ready.wait(timeout=3))
            sdk.values[NEXT]["is_multi_season"] = False
            self.assertEqual([row["season"] for row in resolver.overview(THIRD, refresh=True)["seasons"]], [1, 3])
            resolver.overview(OTHER)
            self.assertEqual(list(resolver.values), [OTHER])
        finally:
            release.set();older.join(timeout=3)
        self.assertFalse(older.is_alive());self.assertEqual(errors,[])
        self.assertEqual(len(results),1)
        self.assertEqual(list(resolver.values),[OTHER])
        self.assertFalse(resolver.running)

    def test_unrelated_family_completion_does_not_suppress_pending_family_cache(self):
        resolver, sdk, _ = self.resolver([
            metadata(CURRENT, "合成并行家族", season=1, album=ALBUM, total_episode=12),
            metadata(NEXT, "合成并行家族2", season=2, album=ALBUM, total_episode=22),
            metadata(OTHER, "另一合成家族", total_episode=9)])
        ready, release = threading.Event(), threading.Event()
        errors=[]
        def delayed(method, path, **options):
            value=sdk._api(method,path,**options)
            if threading.current_thread() is older and method=="POST" and options["body"]["series_id"]==CURRENT:
                ready.set()
                if not release.wait(timeout=3):raise AssertionError("parallel read was not released")
            return value
        sdk.api.side_effect=delayed
        def lookup():
            try:resolver.overview(CURRENT)
            except Exception as error:errors.append(error)
        older=threading.Thread(target=lookup)
        try:
            older.start();self.assertTrue(ready.wait(timeout=3))
            resolver.overview(OTHER)
        finally:
            release.set();older.join(timeout=3)
        self.assertFalse(older.is_alive());self.assertEqual(errors,[])
        calls=sdk.api.call_count
        self.assertEqual(len(resolver.overview(CURRENT)["seasons"]),2)
        self.assertEqual(sdk.api.call_count,calls)
        self.assertIn(OTHER,resolver.values)
        self.assertFalse(resolver.running)

    def test_later_family_refresh_can_replace_an_older_published_snapshot(self):
        resolver,sdk,_=self.resolver([
            metadata(CURRENT,"合成先后刷新",season=1,album=ALBUM,total_episode=12),
            metadata(NEXT,"合成先后刷新2",season=2,album=ALBUM,total_episode=22),
            metadata(THIRD,"合成先后刷新3",season=3,album=ALBUM,total_episode=32)])
        self.assertEqual(len(resolver.overview(CURRENT)["seasons"]),3)
        sdk.values[NEXT]["is_multi_season"]=False
        self.assertEqual([row["season"] for row in resolver.overview(THIRD,refresh=True)["seasons"]],[1,3])
        sdk.values[NEXT]["is_multi_season"]=True
        self.assertEqual(len(resolver.overview(CURRENT,refresh=True)["seasons"]),3)
        calls=sdk.api.call_count
        self.assertEqual(len(resolver.overview(THIRD)["seasons"]),3)
        self.assertEqual(sdk.api.call_count,calls)

    def test_cleared_family_cache_cannot_be_repopulated_by_an_already_pending_read(self):
        resolver,sdk,_=self.resolver([
            metadata(CURRENT,"合成清理顺序",season=1,album=ALBUM,total_episode=12),
            metadata(NEXT,"合成清理顺序2",season=2,album=ALBUM,total_episode=22)])
        ready,release=threading.Event(),threading.Event()
        errors=[]
        def delayed_read(_label,load):
            result=load()
            if threading.current_thread() is older:
                ready.set()
                if not release.wait(timeout=3):raise AssertionError("cleared read was not released")
            return result
        resolver.read=delayed_read
        def lookup():
            try:resolver.overview(CURRENT)
            except Exception as error:errors.append(error)
        older=threading.Thread(target=lookup)
        try:
            older.start();self.assertTrue(ready.wait(timeout=3))
            resolver.clear()
        finally:
            release.set();older.join(timeout=3)
        self.assertFalse(older.is_alive());self.assertEqual(errors,[])
        self.assertFalse(resolver.values);self.assertFalse(resolver.running)
        resolver.overview(CURRENT)
        self.assertIn(CURRENT,resolver.values)

    def test_partial_refresh_retains_previously_verified_members_and_adds_new_ones(self):
        now = [100.0]
        rows = [metadata(CURRENT, "合成保留", season=1, album=ALBUM, total_episode=12),
                metadata(NEXT, "合成保留2", season=2, album=ALBUM, total_episode=22),
                metadata(THIRD, "合成保留3", season=3, album=ALBUM, total_episode=32),
                metadata(OTHER, "合成保留4", season=4, album=ALBUM, total_episode=42)]
        resolver, sdk, _ = self.resolver(rows, clock=lambda: now[0], empty_ttl=2)
        sdk.search_rows = rows[:3]
        first = resolver.overview(CURRENT)
        def partial(method, path, **options):
            if method == "GET":
                if options["extra_query"]["offset"] != "0":
                    raise SeasonLookupError("固定刷新后页失败")
                return {"search_tabs": [{"tab_type": 29, "data": [rows[0], rows[2], rows[3]],
                                         "has_more": True, "next_offset": 3}]}
            return sdk._api(method, path, **options)
        sdk.api.side_effect = partial

        refreshed = resolver.overview(CURRENT, refresh=True)

        self.assertEqual([row["season"] for row in refreshed["seasons"]], [1, 2, 3, 4])
        self.assertFalse(refreshed["complete"])
        self.assertLessEqual(resolver.values[CURRENT][0], now[0] + 2)
        self.assertEqual([row["season"] for row in first["seasons"]], [1, 2, 3])
        self.assertEqual(resolver.resolve(CURRENT)["next"]["id"], NEXT)
        sdk.api.side_effect = sdk._api
        self.assertTrue(resolver.overview(CURRENT, refresh=True)["complete"])

    def test_partial_refresh_does_not_restore_members_rejected_by_fresh_identity(self):
        rows = [metadata(CURRENT, "合成失效", season=1, album=ALBUM, total_episode=12),
                metadata(NEXT, "合成失效2", season=2, album=ALBUM, total_episode=22),
                metadata(THIRD, "合成失效3", season=3, album=ALBUM, total_episode=32)]
        resolver, sdk, _ = self.resolver(rows)
        resolver.overview(CURRENT)
        sdk.values[NEXT]["related_album_id"] = "111111111"
        def partial(method, path, **options):
            result = sdk._api(method, path, **options)
            if method == "POST" and "," in options["body"]["series_id"]:
                result["data"].pop(THIRD)
            return result
        sdk.api.side_effect = partial

        refreshed = resolver.overview(CURRENT, refresh=True)

        self.assertEqual([row["season"] for row in refreshed["seasons"]], [1, 3])
        self.assertFalse(refreshed["complete"])
        self.assertIsNone(resolver.resolve(CURRENT)["next"])
        self.assertNotIn(NEXT, resolver.values)

    def test_partial_refresh_does_not_merge_a_changed_current_album_or_title_family(self):
        for official in (True, False):
            with self.subTest(official=official):
                album = ALBUM if official else ""
                rows = [metadata(CURRENT, "合成旧族", season=1, album=album, total_episode=12),
                        metadata(NEXT, "合成旧族2", season=2, album=album, total_episode=22)]
                resolver, sdk, _ = self.resolver(rows)
                resolver.overview(CURRENT)
                sdk.values[CURRENT]["series_title"] = "合成新族"
                if official:
                    sdk.values[CURRENT]["related_album_id"] = "111111111"
                def partial(method, path, **options):
                    if method == "GET":
                        if options["extra_query"]["offset"] != "0":
                            raise SeasonLookupError("固定新族后页失败")
                        return {"search_tabs": [{"tab_type": 29, "data": [sdk.values[CURRENT]],
                                                 "has_more": True, "next_offset": 1}]}
                    return sdk._api(method, path, **options)
                sdk.api.side_effect = partial

                refreshed = resolver.overview(CURRENT, refresh=True)

                self.assertEqual([row["series"]["id"] for row in refreshed["seasons"]], [CURRENT])
                self.assertFalse(refreshed["complete"])

    def test_partial_refresh_keeps_same_title_cast_family_but_not_a_changed_cast(self):
        for actors in (("甲", "乙"), ("丙", "丁")):
            with self.subTest(actors=actors):
                rows = [metadata(CURRENT, "合成演员", total_episode=12),
                        metadata(NEXT, "合成演员2", total_episode=22)]
                resolver, sdk, _ = self.resolver(rows)
                resolver.overview(CURRENT)
                sdk.values[CURRENT]["celebrities"] = [{"nickname": name} for name in actors]
                def partial(method, path, **options):
                    if method == "GET":
                        if options["extra_query"]["offset"] != "0":
                            raise SeasonLookupError("固定演员后页失败")
                        return {"search_tabs": [{"tab_type": 29, "data": [sdk.values[CURRENT]],
                                                 "has_more": True, "next_offset": 1}]}
                    return sdk._api(method, path, **options)
                sdk.api.side_effect = partial

                refreshed = resolver.overview(CURRENT, refresh=True)

                expected = [CURRENT, NEXT] if actors == ("甲", "乙") else [CURRENT]
                self.assertEqual([row["series"]["id"] for row in refreshed["seasons"]], expected)
                self.assertFalse(refreshed["complete"])

    def test_repeated_partial_refresh_does_not_extend_missing_members_verification_ttl(self):
        now = [100.0]
        rows = [metadata(CURRENT, "合成期限", season=1, album=ALBUM, total_episode=12),
                metadata(NEXT, "合成期限2", season=2, album=ALBUM, total_episode=22),
                metadata(THIRD, "合成期限3", season=3, album=ALBUM, total_episode=32)]
        resolver, sdk, _ = self.resolver(rows, clock=lambda: now[0], ttl=10, empty_ttl=2)
        resolver.overview(CURRENT)
        def partial(method, path, **options):
            if method == "GET":
                if options["extra_query"]["offset"] != "0":
                    raise SeasonLookupError("固定期限后页失败")
                return {"search_tabs": [{"tab_type": 29, "data": [rows[0], rows[2]],
                                         "has_more": True, "next_offset": 2}]}
            return sdk._api(method, path, **options)
        sdk.api.side_effect = partial
        for instant in (101.0, 103.0, 105.0, 107.0, 109.0):
            now[0] = instant
            refreshed = resolver.overview(CURRENT, refresh=True)
            self.assertEqual([row["season"] for row in refreshed["seasons"]], [1, 2, 3])
            self.assertFalse(refreshed["complete"])
        self.assertLessEqual(resolver.values[CURRENT][0], 110.0)
        now[0] = 110.1
        self.assertEqual([row["season"] for row in resolver.overview(CURRENT)["seasons"]], [1, 3])

    def test_fresh_negative_metadata_invalidates_an_old_member_even_when_supplement_fails(self):
        for change in ({"is_multi_season": False}, {"related_album_id": "111111111"},
                       {"content_type": 2}):
            with self.subTest(change=change):
                rows = [metadata(CURRENT, "合成否定", season=1, album=ALBUM, total_episode=12),
                        metadata(NEXT, "合成否定2", season=2, album=ALBUM, total_episode=22),
                        metadata(THIRD, "合成否定3", season=3, album=ALBUM, total_episode=32)]
                resolver, sdk, _ = self.resolver(rows)
                resolver.overview(CURRENT)
                def changed(method, path, **options):
                    if method == "POST" and options["body"]["series_id"] == NEXT:
                        raise SeasonLookupError("固定否定补读失败")
                    result = sdk._api(method, path, **options)
                    if method == "POST" and "," in options["body"]["series_id"]:
                        result["data"][NEXT]["video_data"].pop("total_episode")
                        result["data"][NEXT]["video_data"].update(change)
                        # A separate unavailable candidate makes this refresh partial.
                        result["data"].pop(THIRD)
                    return result
                sdk.api.side_effect = changed

                refreshed = resolver.overview(CURRENT, refresh=True)

                self.assertEqual([row["season"] for row in refreshed["seasons"]], [1, 3])
                self.assertFalse(refreshed["complete"])
                self.assertIsNone(resolver.resolve(CURRENT)["next"])
                self.assertNotIn(NEXT, resolver.values)

    def test_invalid_video_identity_is_not_a_verified_current_or_candidate(self):
        for changes in ({"series_id": OTHER}, {"series_title": ""}):
            with self.subTest(changes=changes):
                rows = [metadata(CURRENT, "合成身份", season=1, album=ALBUM, total_episode=12),
                        metadata(NEXT, "合成身份2", season=2, album=ALBUM, total_episode=22),
                        metadata(THIRD, "合成身份3", season=3, album=ALBUM, total_episode=32)]
                resolver, sdk, _ = self.resolver(rows)
                def malformed(method, path, **options):
                    result = sdk._api(method, path, **options)
                    if method == "POST" and "," in options["body"]["series_id"]:
                        result["data"][NEXT]["video_data"].update(changes)
                    return result
                sdk.api.side_effect = malformed
                first = resolver.overview(CURRENT)
                self.assertEqual([row["season"] for row in first["seasons"]], [1, 3])
                self.assertFalse(first["complete"])
                self.assertIsNone(resolver.resolve(CURRENT)["next"])

    def test_failed_refresh_keeps_the_previous_successful_cache(self):
        resolver, sdk, _ = self.resolver([
            metadata(CURRENT, "合成失败保留", season=1, album=ALBUM, total_episode=12),
            metadata(NEXT, "合成失败保留2", season=2, album=ALBUM, total_episode=22)])
        first = resolver.overview(CURRENT)
        original_entry = deepcopy(resolver.values[CURRENT])
        sdk.api.side_effect = SeasonLookupError("固定刷新失败")
        with self.assertRaises(SeasonLookupError):
            resolver.overview(CURRENT, refresh=True)
        self.assertEqual(resolver.values[CURRENT], original_entry)
        count = sdk.api.call_count
        self.assertEqual(resolver.overview(CURRENT), first)
        self.assertEqual(sdk.api.call_count, count)

    def test_chinese_numeric_and_bracket_markers(self):
        for first, second in (("长相思第一季", "长相思第二季"), ("长相思第1季", "长相思第2季"),
                              ("长相思（第一季）", "长相思（第二季）"), ("长相思(1)", "长相思(2)"),
                              ("长相思1", "长相思2"), ("长相思 一季", "长相思 二季")):
            with self.subTest(first=first, second=second):
                resolver, _, _ = self.resolver([metadata(CURRENT, first), metadata(NEXT, second)])
                result = resolver.resolve(CURRENT)
                self.assertEqual((result["status"], result["next"]["id"], result["nextSeason"]), ("found", NEXT, 2))
                self.assertEqual(result["source"], "title")

    def test_unnumbered_first_season_to_explicit_second(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")])
        result = resolver.resolve(CURRENT)
        self.assertEqual((result["season"], result["nextSeason"], result["firstEpisode"]), (1, 2, 1))

    def test_subtitle_search_uses_one_main_title_query_and_lists_all_eight_official_seasons(self):
        title = "觉醒伪神：神明弃我我自为神"
        ids = [CURRENT, *[str(int(CURRENT) + index) for index in range(1, 8)]]
        rows = [metadata(sid, title + (str(index) if index > 1 else ""), season=index, album=ALBUM,
                         total_episode=index * 11, video_list=[{"vid_index": 1, "vid": "99999999"}])
                for index, sid in enumerate(ids, 1)]
        resolver, sdk, detail = self.resolver(rows)
        def search(method, path, **kwargs):
            if method == "GET":
                query = kwargs["extra_query"]["query"]
                candidates = [rows[0], rows[-1], *rows[1:-1]] if query == "觉醒伪神" else [rows[0]]
                return {"search_tabs": [{"tab_type": 29, "data": deepcopy(candidates), "has_more": False}]}
            return sdk._api(method, path, **kwargs)
        sdk.api.side_effect = search
        result = resolver.overview(CURRENT)
        self.assertEqual(result["status"], "found")
        self.assertEqual([row["series"]["id"] for row in result["seasons"]], ids)
        self.assertEqual([row["series"]["totalEpisodes"] for row in result["seasons"]],
                         [index * 11 for index in range(1, 9)])
        calls = [call for call in sdk.api.call_args_list if call.args[0] == "GET"]
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].kwargs["extra_query"]["query"], "觉醒伪神")
        self.assertEqual(calls[0].kwargs["extra_query"]["use_correct"], "false")
        count = sdk.api.call_count
        self.assertEqual(resolver.resolve(CURRENT)["next"]["id"], ids[1])
        self.assertEqual(sdk.api.call_count, count)
        detail.assert_not_called()

    def test_main_title_discovery_keeps_renamed_official_album_member(self):
        resolver, sdk, _ = self.resolver([
            metadata(CURRENT, "春风：第一段故事", season=1, album=ALBUM),
            metadata(NEXT, "夏雨：改名后续季", season=2, album=ALBUM),
            metadata(OTHER, "春风：第一段故事2", season=2, album="123456789")])
        result = resolver.overview(CURRENT)
        self.assertEqual(result["source"], "official")
        self.assertEqual([row["series"]["id"] for row in result["seasons"]], [CURRENT, NEXT])
        calls = [call for call in sdk.api.call_args_list if call.args[0] == "GET"]
        self.assertEqual(calls[0].kwargs["extra_query"]["query"], "春风")

    def test_main_title_search_failure_is_not_cached_as_single_season(self):
        resolver, sdk, _ = self.resolver([
            metadata(CURRENT, "春风：第一段故事", season=1, album=ALBUM),
            metadata(NEXT, "春风：第一段故事2", season=2, album=ALBUM)])
        attempts = [0]
        def search(method, path, **kwargs):
            if method == "GET":
                attempts[0] += 1
                if attempts[0] == 1:
                    raise SeasonLookupError("固定上游失败夹具")
            return sdk._api(method, path, **kwargs)
        sdk.api.side_effect = search
        with self.assertRaises(SeasonLookupError):
            resolver.overview(CURRENT)
        self.assertFalse(resolver.values)
        self.assertEqual(resolver.overview(CURRENT)["status"], "found")

    def test_one_two_three_are_sorted_by_season_not_search_order(self):
        resolver, _, _ = self.resolver([metadata(THIRD, "春风第三季"), metadata(NEXT, "春风第二季"),
                                       metadata(CURRENT, "春风第一季")])
        self.assertEqual(resolver.resolve(CURRENT)["next"]["id"], NEXT)
        self.assertEqual(resolver.resolve(NEXT)["next"]["id"], THIRD)
        self.assertEqual(resolver.resolve(THIRD)["status"], "none")

    def test_does_not_skip_missing_second_season(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风第一季"), metadata(THIRD, "春风第三季")])
        self.assertIsNone(resolver.resolve(CURRENT)["next"])

    def test_two_equally_valid_second_seasons_are_ambiguous(self):
        resolver, _, detail = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季"),
                                            metadata(OTHER, "春风2")])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "ambiguous")
        detail.assert_not_called()

    def test_no_fuzzy_matching(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风十里第二季")])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_different_cast_does_not_match_by_title(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季", actors=("丙", "丁"))])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_missing_live_action_cast_is_insufficient(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风", actors=()), metadata(NEXT, "春风第二季", actors=())])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_castless_comics_can_match_with_same_type(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风", kind=2, actors=()),
                                       metadata(NEXT, "春风第二季", kind=2, actors=())])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "found")

    def test_cross_type_and_ai_adaptation_do_not_jump(self):
        for extras in ({"kind": 2}, {"ai_usage_type": 1}):
            with self.subTest(extras=extras):
                resolver, _, _ = self.resolver([metadata(CURRENT, "春风", ai_usage_type=0),
                                               metadata(NEXT, "春风第二季", **extras)])
                self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_specials_remakes_and_compilations_are_excluded(self):
        for qualifier in ("番外", "合集", "新版", "重制", "翻拍", "花絮", "特别篇", "真人版"):
            with self.subTest(qualifier=qualifier):
                resolver, _, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风" + qualifier + "第二季")])
                self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_official_album_precedes_titles_and_cast(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风", season=1, album=ALBUM),
                                       metadata(NEXT, "夏雨", season=2, album=ALBUM, actors=("丙", "丁")),
                                       metadata(OTHER, "春风第二季", season=2, album="123456789")])
        result = resolver.resolve(CURRENT)
        self.assertEqual((result["source"], result["next"]["id"]), ("official", NEXT))

    def test_official_album_rejects_wrong_index_and_other_album(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风", season=1, album=ALBUM),
                                       metadata(NEXT, "春风第二季", season=2, album="123456789"),
                                       metadata(THIRD, "春风第三季", season=3, album=ALBUM)])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_official_relation_still_excludes_specials_and_cross_type(self):
        for title, kind in (("春风番外第二季", 1), ("春风第二季", 2)):
            resolver, _, _ = self.resolver([metadata(CURRENT, "春风", season=1, album=ALBUM),
                                           metadata(NEXT, title, season=2, album=ALBUM, kind=kind)])
            self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_numbered_remake_official_first_season_cannot_be_title_fallback(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风2", season=1, album=ALBUM)])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_year_and_nonseason_brackets_are_retained(self):
        for title in ("春风2024", "春风2024季", "春风第一百季", "春风（张三版）", "春风之二"):
            parsed = parse_season_title(title)
            self.assertFalse(parsed.explicit)
            self.assertEqual(parsed.base, title.replace("（", "(").replace("）", ")"))
        self.assertEqual(parse_season_title("春风第二十二季").index, 22)

    def test_unknown_content_type_cannot_use_title_fallback(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风", kind=None), metadata(NEXT, "春风第二季", kind=None)])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_duplicate_official_next_index_is_ambiguous(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风", season=1, album=ALBUM),
                                       metadata(NEXT, "夏雨", season=2, album=ALBUM),
                                       metadata(OTHER, "秋露", season=2, album=ALBUM)])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "ambiguous")

    def test_metadata_missing_is_failure_not_cached_absence(self):
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")])
        sdk.api.side_effect = lambda *args, **kwargs: {"data": {}}
        with self.assertRaises(SeasonLookupError):
            resolver.resolve(CURRENT)
        self.assertFalse(resolver.values)

    def test_search_pagination_stall_keeps_partial_information_without_complete_cache(self):
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风")], clock=lambda: 1000.0)
        def stuck(method, path, **kwargs):
            if method == "GET":
                return {"search_tabs": [{"tab_type": 29, "data": sdk.search_rows, "has_more": True, "next_offset": 0}]}
            return sdk._api(method, path, **kwargs)
        sdk.api.side_effect = stuck
        result = resolver.overview(CURRENT)
        self.assertFalse(result["complete"])
        self.assertEqual([row["season"] for row in result["seasons"]], [1])
        self.assertLessEqual(resolver.values[CURRENT][0] - resolver.clock(), resolver.empty_ttl)
        self.assertFalse(resolver.values[CURRENT][1]["complete"])
        sdk.api.side_effect = sdk._api
        self.assertTrue(resolver.overview(CURRENT, refresh=True)["complete"])

    def test_failure_is_not_cached_and_retry_can_recover(self):
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")])
        sdk.api.side_effect = RuntimeError("固定失败夹具")
        with self.assertRaises(RuntimeError):
            resolver.resolve(CURRENT)
        self.assertFalse(resolver.values)
        sdk.api.side_effect = sdk._api
        self.assertEqual(resolver.resolve(CURRENT)["status"], "found")

    def test_detail_failure_is_not_cached(self):
        resolver, _, detail = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")])
        detail.side_effect = RuntimeError("固定失败夹具")
        with self.assertRaises(RuntimeError):
            resolver.resolve(CURRENT)
        self.assertFalse(resolver.values)

    def test_malformed_search_is_failure_not_no_next(self):
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风")])
        def malformed(method, path, **kwargs):
            return {} if method == "GET" else sdk._api(method, path, **kwargs)
        sdk.api.side_effect = malformed
        with self.assertRaises(SeasonLookupError):
            resolver.resolve(CURRENT)
        self.assertFalse(resolver.values)

    def test_nonplayable_next_is_not_returned(self):
        resolver, _, detail = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")])
        detail.return_value = {"series": {"id": NEXT}, "episodes": []}
        detail.side_effect = None
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_success_cache_expires_refreshes_and_cannot_be_mutated_by_caller(self):
        now = [100.0]
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")],
                                       clock=lambda: now[0], ttl=10)
        first = resolver.resolve(CURRENT)
        count = sdk.api.call_count
        first["next"]["id"] = OTHER
        self.assertEqual(resolver.resolve(CURRENT)["next"]["id"], NEXT)
        self.assertEqual(sdk.api.call_count, count)
        now[0] += 11
        self.assertEqual(resolver.resolve(CURRENT)["status"], "found")
        self.assertGreater(sdk.api.call_count, count)
        count = sdk.api.call_count
        resolver.resolve(CURRENT, refresh=True)
        self.assertGreater(sdk.api.call_count, count)

    def test_empty_cache_has_short_ttl_and_capacity_is_bounded(self):
        now = [100.0]
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "夏雨")],
                                       clock=lambda: now[0], capacity=1, ttl=30, empty_ttl=2)
        resolver.resolve(CURRENT)
        count = sdk.api.call_count
        resolver.resolve(CURRENT)
        self.assertEqual(sdk.api.call_count, count)
        now[0] += 3
        resolver.resolve(CURRENT)
        self.assertGreater(sdk.api.call_count, count)
        resolver.resolve(NEXT)
        self.assertEqual(list(resolver.values), [NEXT])

    def test_parallel_lookups_share_one_fetch(self):
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")])
        started, release = threading.Event(), threading.Event()
        original = sdk._api
        def delayed(method, path, **kwargs):
            if not started.is_set():
                started.set()
                release.wait(timeout=5)
            return original(method, path, **kwargs)
        sdk.api.side_effect = delayed
        results = []
        first = threading.Thread(target=lambda: results.append(resolver.resolve(CURRENT)))
        second = threading.Thread(target=lambda: results.append(resolver.resolve(CURRENT)))
        first.start()
        self.assertTrue(started.wait(timeout=3))
        second.start()
        release.set()
        first.join(timeout=5)
        second.join(timeout=5)
        self.assertEqual(len(results), 2)
        self.assertEqual(sdk.api.call_count, 3)

    def test_overview_lists_all_official_seasons_in_order_with_real_totals(self):
        resolver, _, detail = self.resolver([
            metadata(THIRD, "秋露", season=3, album=ALBUM, total_episode="31"),
            metadata(NEXT, "夏雨", season=2, album=ALBUM, total_episode=22, episode_cnt=3),
            metadata(CURRENT, "春风", season=1, album=ALBUM, total_episode=12)])
        result = resolver.overview(NEXT)
        self.assertEqual((result["seriesId"], result["status"], result["source"], result["currentSeason"]),
                         (NEXT, "found", "official", 2))
        self.assertEqual([(row["season"], row["series"]["id"], row["series"]["totalEpisodes"])
                          for row in result["seasons"]], [(1, CURRENT, 12), (2, NEXT, 22), (3, THIRD, 31)])
        detail.assert_not_called()

    def test_overview_from_second_finds_unnumbered_first_and_third(self):
        resolver, _, _ = self.resolver([metadata(THIRD, "春风第三季"), metadata(NEXT, "春风第二季"),
                                       metadata(CURRENT, "春风")])
        result = resolver.overview(NEXT)
        self.assertEqual((result["status"], result["source"], result["currentSeason"]), ("found", "title", 2))
        self.assertEqual([row["season"] for row in result["seasons"]], [1, 2, 3])
        self.assertEqual([row["series"]["totalEpisodes"] for row in result["seasons"]], [2, 2, 2])

    def test_overview_can_show_later_season_without_resolve_skipping_missing_season(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风第一季"), metadata(THIRD, "春风第三季")])
        self.assertEqual([row["season"] for row in resolver.overview(CURRENT)["seasons"]], [1, 3])
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")

    def test_overview_title_fallback_rejects_cross_type_cast_and_remake(self):
        for extras in ({"kind": 2}, {"actors": ("丙", "丁")}, {"season": 1, "album": ALBUM}):
            resolver, _, _ = self.resolver([metadata(CURRENT, "春风"),
                                           metadata(NEXT, "春风第二季", **extras)])
            result = resolver.overview(CURRENT)
            self.assertEqual(result["status"], "single")
            self.assertEqual([row["series"]["id"] for row in result["seasons"]], [CURRENT])

    def test_overview_official_duplicates_are_ambiguous_without_guessing(self):
        resolver, _, _ = self.resolver([metadata(CURRENT, "春风", season=1, album=ALBUM),
                                       metadata(NEXT, "夏雨", season=2, album=ALBUM),
                                       metadata(OTHER, "秋露", season=2, album=ALBUM)])
        result = resolver.overview(CURRENT)
        self.assertEqual(result["status"], "ambiguous")
        self.assertEqual([row["series"]["id"] for row in result["seasons"]], [CURRENT])

    def test_overview_title_duplicates_at_current_or_later_season_are_ambiguous(self):
        for title in ("春风第一季", "春风2"):
            resolver, _, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季"),
                                           metadata(OTHER, title)])
            self.assertEqual(resolver.overview(CURRENT)["status"], "ambiguous")

    def test_overview_resolve_share_metadata_search_and_validated_detail(self):
        for first_operation in ("overview", "resolve"):
            resolver, sdk, detail = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")])
            getattr(resolver, first_operation)(CURRENT)
            calls = sdk.api.call_count
            second_operation = "resolve" if first_operation == "overview" else "overview"
            getattr(resolver, second_operation)(CURRENT)
            self.assertEqual(sdk.api.call_count, calls)
            self.assertEqual(sum(call.args == (NEXT,) for call in detail.call_args_list), 1)

    def test_overview_never_uses_search_episode_count_as_total(self):
        resolver, _, detail = self.resolver([metadata(CURRENT, "春风", episode_cnt=99)])
        result = resolver.overview(CURRENT)
        self.assertEqual(result["seasons"][0]["series"]["totalEpisodes"], 2)
        detail.assert_called_once_with(CURRENT)

    def test_overview_metadata_episode_list_is_real_count_and_needs_no_detail(self):
        resolver, _, detail = self.resolver([metadata(CURRENT, "春风", episode_cnt=99,
            video_list=[{"vid_index": 1}, {"vid_index": 2}, {"vid_index": 2}, {"vid_index": 3}])])
        self.assertEqual(resolver.overview(CURRENT)["seasons"][0]["series"]["totalEpisodes"], 3)
        detail.assert_not_called()

    def test_actual_schema_without_multiseason_flag_keeps_official_relation(self):
        rows = [metadata(CURRENT, "家里家外", season=1, album=ALBUM, actors=(), total_episode=79,
                         video_list=[{"vid_index": 1, "vid": "11111111"}]),
                metadata(NEXT, "家里家外2", season=2, album=ALBUM, actors=(), total_episode=111,
                         video_list=[{"vid_index": 1, "vid": "22222222"}])]
        for row in rows:
            row.pop("is_multi_season")
        resolver, _, detail = self.resolver(rows)
        result = resolver.overview(CURRENT)
        self.assertEqual((result["status"], result["source"]), ("found", "official"))
        self.assertEqual([row["series"]["totalEpisodes"] for row in result["seasons"]], [79, 111])
        self.assertEqual(resolver.resolve(CURRENT)["next"]["id"], NEXT)
        detail.assert_not_called()

    def test_metadata_only_batch_supplements_missing_identity_for_title_family_only(self):
        rows = [metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79,
                         video_list=[{"vid_index": 1, "vid": "11111111"}]),
                metadata(NEXT, "家里家外2", season=2, album=ALBUM, total_episode=111,
                         video_list=[{"vid_index": 1, "vid": "22222222"}]),
                metadata(OTHER, "无关作品", season=2, album="111111111", total_episode=8)]
        resolver, sdk, detail = self.resolver(rows)
        def partial(method, path, **kwargs):
            result = sdk._api(method, path, **kwargs)
            if method == "POST" and "," in kwargs["body"]["series_id"]:
                for entry in result["data"].values():
                    video = entry["video_data"]
                    for field in ("related_album_id", "season_index", "video_list", "total_episode"):
                        video.pop(field, None)
            return result
        sdk.api.side_effect = partial
        result = resolver.overview(CURRENT)
        self.assertEqual([row["series"]["id"] for row in result["seasons"]], [CURRENT, NEXT])
        self.assertEqual([row["series"]["totalEpisodes"] for row in result["seasons"]], [79, 111])
        self.assertEqual(resolver.resolve(CURRENT)["next"]["id"], NEXT)
        single_ids = [call.kwargs["body"]["series_id"] for call in sdk.api.call_args_list
                      if call.args[0] == "POST" and "," not in call.kwargs["body"]["series_id"]]
        self.assertEqual(single_ids, [CURRENT, NEXT])
        detail.assert_not_called()

    def test_missing_batch_total_does_not_use_one_playable_row_as_total(self):
        rows = [metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79),
                metadata(NEXT, "家里家外2", season=2, album=ALBUM, total_episode=111)]
        resolver, sdk, detail = self.resolver(rows)
        def partial(method, path, **kwargs):
            result = sdk._api(method, path, **kwargs)
            if method == "POST" and kwargs["body"]["series_id"] == NEXT:
                result["data"][NEXT]["video_data"]["video_list"] = [{"vid_index": 1, "vid": "22222222"}]
            elif method == "POST" and "," in kwargs["body"]["series_id"]:
                result["data"][NEXT]["video_data"].pop("total_episode")
            return result
        sdk.search_rows.append(metadata(OTHER, "无关作品"))
        sdk.values[OTHER] = sdk.search_rows[-1]
        sdk.api.side_effect = partial
        result = resolver.overview(CURRENT)
        self.assertEqual(result["seasons"][1]["series"]["totalEpisodes"], 111)
        detail.assert_not_called()

    def test_partial_batch_first_episode_is_not_cached_as_the_season_total(self):
        rows = [metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79),
                metadata(NEXT, "家里家外2", season=2, album=ALBUM, total_episode=111,
                         video_list=[{"vid_index": 1, "vid": "22222222"}]),
                metadata(OTHER, "无关作品", season=2, album="111111111", total_episode=8)]
        resolver, sdk, detail = self.resolver(rows)
        def partial(method, path, **kwargs):
            result = sdk._api(method, path, **kwargs)
            if method == "POST" and "," in kwargs["body"]["series_id"]:
                for entry in result["data"].values():
                    entry["video_data"].pop("total_episode", None)
                result["data"][NEXT]["video_data"]["video_list"] = [{"vid_index": 1, "vid": "22222222"}]
            return result
        sdk.api.side_effect = partial
        first = resolver.overview(CURRENT)
        self.assertEqual(first["seasons"][1]["series"]["totalEpisodes"], 111)
        self.assertEqual(resolver.resolve(CURRENT)["next"]["totalEpisodes"], 111)
        self.assertEqual(resolver.overview(CURRENT)["seasons"][1]["series"]["totalEpisodes"], 111)
        single_ids = [call.kwargs["body"]["series_id"] for call in sdk.api.call_args_list
                      if call.args[0] == "POST" and "," not in call.kwargs["body"]["series_id"]]
        self.assertEqual(single_ids, [CURRENT, NEXT])
        detail.assert_not_called()

    def test_partial_batch_can_use_complete_single_series_video_list_when_total_is_absent(self):
        complete_episodes = [{"vid_index": number, "vid": str(22000000 + number)} for number in range(1, 112)]
        rows = [metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79),
                metadata(NEXT, "家里家外2", season=2, album=ALBUM, video_list=complete_episodes),
                metadata(OTHER, "无关作品", total_episode=8)]
        resolver, sdk, detail = self.resolver(rows)
        def partial(method, path, **kwargs):
            result = sdk._api(method, path, **kwargs)
            if method == "POST" and "," in kwargs["body"]["series_id"]:
                result["data"][NEXT]["video_data"]["video_list"] = complete_episodes[:1]
            return result
        sdk.api.side_effect = partial
        result = resolver.overview(CURRENT)
        self.assertEqual(result["seasons"][1]["series"]["totalEpisodes"], 111)
        self.assertEqual(resolver.resolve(CURRENT)["firstEpisode"], 1)
        self.assertEqual(sum(call.args[0] == "POST" and call.kwargs["body"]["series_id"] == NEXT
                             for call in sdk.api.call_args_list), 1)
        detail.assert_not_called()

    def test_partial_batch_count_supplement_failure_is_retryable_and_not_cached(self):
        rows = [metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79),
                metadata(NEXT, "家里家外2", season=2, album=ALBUM, total_episode=111),
                metadata(OTHER, "无关作品", total_episode=8)]
        resolver, sdk, _ = self.resolver(rows)
        failing = [True]
        def partial(method, path, **kwargs):
            ids = kwargs.get("body", {}).get("series_id", "")
            if method == "POST" and ids == NEXT and failing[0]:
                raise SeasonLookupError("固定总集数补读失败")
            result = sdk._api(method, path, **kwargs)
            if method == "POST" and "," in ids:
                video = result["data"][NEXT]["video_data"]
                video.pop("total_episode")
                video["video_list"] = [{"vid_index": 1, "vid": "22222222"}]
            return result
        sdk.api.side_effect = partial
        with self.assertRaises(SeasonLookupError):
            resolver.overview(CURRENT)
        self.assertFalse(resolver.values)
        failing[0] = False
        self.assertEqual(resolver.overview(CURRENT)["seasons"][1]["series"]["totalEpisodes"], 111)

    def test_title_matched_season_also_supplements_partial_batch_count_without_reading_wrong_cast(self):
        complete_episodes = [{"vid_index": number, "vid": str(22000000 + number)} for number in range(1, 112)]
        rows = [metadata(CURRENT, "春风", total_episode=12),
                metadata(NEXT, "春风第二季", video_list=complete_episodes),
                metadata(OTHER, "春风第三季", actors=("丙", "丁"), total_episode=8)]
        resolver, sdk, detail = self.resolver(rows)
        def partial(method, path, **kwargs):
            result = sdk._api(method, path, **kwargs)
            if method == "POST" and "," in kwargs["body"]["series_id"]:
                result["data"][NEXT]["video_data"]["video_list"] = complete_episodes[:1]
            return result
        sdk.api.side_effect = partial
        result = resolver.overview(CURRENT)
        self.assertEqual(result["source"], "title")
        self.assertEqual([row["series"]["totalEpisodes"] for row in result["seasons"]], [12, 111])
        single_ids = [call.kwargs["body"]["series_id"] for call in sdk.api.call_args_list
                      if call.args[0] == "POST" and "," not in call.kwargs["body"]["series_id"]]
        self.assertEqual(single_ids, [CURRENT, NEXT])
        detail.assert_not_called()

    def test_unique_video_list_supplies_true_count_and_playable_first(self):
        resolver, _, detail = self.resolver([metadata(CURRENT, "家里家外", episode_cnt=99,
            video_list_unique=[{"vid_index": 1, "vid": "11111111"}, {"vid_index": 2, "vid": "22222222"},
                               {"vid_index": 2, "vid": "22222222"}, {"vid_index": 0, "vid": "33333333"}])])
        self.assertEqual(resolver.overview(CURRENT)["seasons"][0]["series"]["totalEpisodes"], 2)
        detail.assert_not_called()

    def test_identity_supplement_failure_is_not_cached_and_retry_recovers(self):
        rows = [metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79),
                metadata(NEXT, "家里家外2", season=2, album=ALBUM, total_episode=111),
                metadata(OTHER, "无关作品", season=2, album="111111111", total_episode=8)]
        resolver, sdk, _ = self.resolver(rows)
        failing = [True]
        def partial(method, path, **kwargs):
            if method == "POST" and kwargs["body"]["series_id"] == NEXT and failing[0]:
                raise SeasonLookupError("固定单剧补读失败")
            result = sdk._api(method, path, **kwargs)
            if method == "POST" and "," in kwargs["body"]["series_id"]:
                video = result["data"][NEXT]["video_data"]
                video.pop("related_album_id")
                video.pop("season_index")
            return result
        sdk.api.side_effect = partial
        with self.assertRaises(SeasonLookupError):
            resolver.overview(CURRENT)
        self.assertFalse(resolver.values)
        failing[0] = False
        self.assertEqual(resolver.overview(CURRENT)["status"], "found")

    def test_identity_supplement_still_requires_official_album_and_respects_disabled_flag(self):
        for disabled in (False, True):
            rows = [metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79),
                    metadata(NEXT, "家里家外2", season=2, album="111111111", total_episode=111),
                    metadata(OTHER, "无关作品", total_episode=8)]
            resolver, sdk, _ = self.resolver(rows)
            def partial(method, path, **kwargs):
                result = sdk._api(method, path, **kwargs)
                if method == "POST" and "," in kwargs["body"]["series_id"]:
                    video = result["data"][NEXT]["video_data"]
                    video.pop("related_album_id")
                    video.pop("season_index")
                    if disabled:
                        video["is_multi_season"] = False
                return result
            sdk.api.side_effect = partial
            self.assertEqual(resolver.overview(CURRENT)["status"], "single")
            self.assertIsNone(resolver.resolve(CURRENT)["next"])
            next_reads = [call for call in sdk.api.call_args_list if call.args[0] == "POST"
                          and call.kwargs["body"]["series_id"] == NEXT]
            self.assertEqual(len(next_reads), 0 if disabled else 1)

    def test_known_album_missing_index_supplements_renamed_candidate(self):
        rows = [metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79),
                metadata(NEXT, "改名的新季", season=2, album=ALBUM, total_episode=111),
                metadata(OTHER, "无关作品", total_episode=8)]
        resolver, sdk, _ = self.resolver(rows)
        def partial(method, path, **kwargs):
            result = sdk._api(method, path, **kwargs)
            if method == "POST" and "," in kwargs["body"]["series_id"]:
                result["data"][NEXT]["video_data"].pop("season_index")
            return result
        sdk.api.side_effect = partial
        result = resolver.overview(CURRENT)
        self.assertEqual([row["series"]["id"] for row in result["seasons"]], [CURRENT, NEXT])

    def test_null_primary_video_list_can_use_unique_list(self):
        resolver, _, detail = self.resolver([metadata(CURRENT, "家里家外", video_list=None,
            video_list_unique=[{"vid_index": 1, "vid": "11111111"}])])
        self.assertEqual(resolver.overview(CURRENT)["seasons"][0]["series"]["totalEpisodes"], 1)
        detail.assert_not_called()

    def test_overview_and_resolve_reuse_official_metadata_playability_without_second_detail(self):
        resolver, sdk, detail = self.resolver([
            metadata(CURRENT, "春风", video_list=[{"vid_index": 1, "vid": "11111111"}], total_episode=12),
            metadata(NEXT, "春风第二季", video_list=[{"vid_index": 1, "vid": "22222222"}], total_episode=22)])
        resolver.overview(CURRENT)
        count = sdk.api.call_count
        result = resolver.resolve(CURRENT)
        self.assertEqual((result["status"], result["firstEpisode"], result["next"]["totalEpisodes"]),
                         ("found", 1, 22))
        self.assertEqual(sdk.api.call_count, count)
        detail.assert_not_called()

    def test_metadata_indexes_without_video_identity_do_not_bypass_detail_validation(self):
        resolver, _, detail = self.resolver([
            metadata(CURRENT, "春风", total_episode=12),
            metadata(NEXT, "春风第二季", video_list=[{"vid_index": 1}], total_episode=22)])
        detail.side_effect = None
        detail.return_value = {"series": {"id": NEXT}, "episodes": []}
        resolver.overview(CURRENT)
        self.assertEqual(resolver.resolve(CURRENT)["status"], "none")
        detail.assert_called_once_with(NEXT)

    def test_overview_failures_are_not_cached_and_retry_recovers(self):
        resolver, _, detail = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")])
        original = detail.side_effect
        detail.side_effect = RuntimeError("固定失败夹具")
        with self.assertRaises(RuntimeError):
            resolver.overview(CURRENT)
        self.assertFalse(resolver.values)
        detail.side_effect = original
        self.assertEqual(resolver.overview(CURRENT)["status"], "found")

    def test_overview_cache_ttl_refresh_capacity_and_defensive_copy(self):
        now = [100.0]
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")],
                                       capacity=1, ttl=10, empty_ttl=2, clock=lambda: now[0])
        first = resolver.overview(CURRENT)
        calls = sdk.api.call_count
        first["seasons"][0]["series"]["totalEpisodes"] = 999
        self.assertEqual(resolver.overview(CURRENT)["seasons"][0]["series"]["totalEpisodes"], 2)
        self.assertEqual(sdk.api.call_count, calls)
        now[0] += 11
        resolver.overview(CURRENT)
        self.assertGreater(sdk.api.call_count, calls)
        calls = sdk.api.call_count
        resolver.overview(CURRENT, refresh=True)
        self.assertGreater(sdk.api.call_count, calls)
        resolver.overview(NEXT)
        self.assertEqual(list(resolver.values), [NEXT])

    def test_filling_other_view_does_not_extend_shared_candidate_ttl(self):
        now = [100.0]
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")],
                                       ttl=10, clock=lambda: now[0])
        resolver.resolve(CURRENT)
        count = sdk.api.call_count
        now[0] += 8
        resolver.overview(CURRENT)
        self.assertEqual(sdk.api.call_count, count)
        now[0] += 3
        resolver.resolve(CURRENT)
        self.assertGreater(sdk.api.call_count, count)

    def test_parallel_overview_and_resolve_share_discovery(self):
        resolver, sdk, _ = self.resolver([metadata(CURRENT, "春风"), metadata(NEXT, "春风第二季")])
        started, release = threading.Event(), threading.Event()
        original = sdk._api
        def delayed(method, path, **kwargs):
            if not started.is_set():
                started.set()
                self.assertTrue(release.wait(timeout=5))
            return original(method, path, **kwargs)
        sdk.api.side_effect = delayed
        results = []
        first = threading.Thread(target=lambda: results.append(resolver.overview(CURRENT)))
        second = threading.Thread(target=lambda: results.append(resolver.resolve(CURRENT)))
        first.start()
        self.assertTrue(started.wait(timeout=3))
        second.start()
        release.set()
        first.join(timeout=5)
        second.join(timeout=5)
        self.assertEqual(len(results), 2)
        self.assertEqual(sdk.api.call_count, 3)

    def test_summaries_reuses_complete_cached_overview_without_extra_requests(self):
        rows = [
            metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79,
                     video_list=[{"vid_index": 1, "vid": "11111111"}]),
            metadata(NEXT, "家里家外2", season=2, album=ALBUM, total_episode=111,
                     video_list=[{"vid_index": 1, "vid": "22222222"}]),
            metadata(THIRD, "家里家外3", season=3, album=ALBUM, total_episode=90,
                     video_list=[{"vid_index": 1, "vid": "33333333"}]),
        ]
        resolver, sdk, detail = self.resolver(rows)
        overview = resolver.overview(CURRENT)
        self.assertTrue(overview["complete"])
        calls_before = sdk.api.call_count

        summary = resolver.summaries([CURRENT, NEXT, THIRD])

        self.assertEqual(summary, {
            CURRENT: {"seasonCount": 3, "seasonVerified": True},
            NEXT: {"seasonCount": 3, "seasonVerified": True},
            THIRD: {"seasonCount": 3, "seasonVerified": True},
        })
        self.assertEqual(sdk.api.call_count, calls_before)
        detail.assert_not_called()
        summary[CURRENT]["seasonCount"] = 99
        self.assertEqual(resolver.summaries([CURRENT]), {CURRENT: {"seasonCount": 3, "seasonVerified": True}})

    def test_summaries_fetches_missed_ids_via_single_batch_detail_and_projects_variants(self):
        fifth = "56789012"
        plain = metadata(fifth, "普通无信号作品", total_episode=60)
        plain.pop("is_multi_season")
        rows = [
            metadata(CURRENT, "系列甲", sub_title_list=[{"content": "共4季", "data_type": 0}], total_episode=80),
            metadata(NEXT, "系列乙", season=1, album=ALBUM, total_episode=70),
            metadata(THIRD, "单季丙", total_episode=50),
            metadata(OTHER, "上新丁", sub_title_list=[{"content": "第11季上新"}], total_episode=40),
            plain,
        ]
        resolver, sdk, detail = self.resolver(rows)

        summary = resolver.summaries([CURRENT, NEXT, THIRD, OTHER, fifth])

        self.assertEqual(summary, {
            CURRENT: {"seasonLabel": "共4季"},
            NEXT: {"multiSeason": True},
            THIRD: {"seasonCount": 1},
            OTHER: {"seasonLabel": "第11季上新"},
        })
        self.assertNotIn(fifth, summary)
        self.assertEqual(sdk.api.call_count, 1)
        call = sdk.api.call_args_list[0]
        self.assertEqual(call.args[:2], ("POST", "/novel/player/multi_video_detail/v1/"))
        self.assertEqual(call.kwargs["body"]["series_id"], ",".join([CURRENT, NEXT, THIRD, OTHER, fifth]))
        detail.assert_not_called()

    def test_summaries_enforces_batch_limit_deduplicates_and_rejects_invalid_ids(self):
        ids = [str(61000000 + index) for index in range(21)]
        rows = [metadata(sid, f"作品{index}", season=1, album=ALBUM, total_episode=20)
                for index, sid in enumerate(ids)]
        resolver, sdk, detail = self.resolver(rows)

        # Exactly 20 IDs succeed in a single batch call.
        twenty = resolver.summaries(ids[:20])
        self.assertEqual(len(twenty), 20)
        self.assertEqual(sdk.api.call_count, 1)
        self.assertEqual(sdk.api.call_args_list[0].kwargs["body"]["series_id"], ",".join(ids[:20]))

        # Duplicate IDs are deduplicated in order before requesting upstream.
        sdk.api.reset_mock()
        deduped = resolver.summaries([ids[0], ids[1], ids[0], ids[1]])
        self.assertEqual(deduped, {ids[0]: {"multiSeason": True}, ids[1]: {"multiSeason": True}})
        self.assertEqual(sdk.api.call_count, 1)
        self.assertEqual(sdk.api.call_args_list[0].kwargs["body"]["series_id"], f"{ids[0]},{ids[1]}")

        # Empty, over-limit (even with duplicates), and invalid IDs raise without calling SDK.
        sdk.api.reset_mock()
        invalid_batches = (
            [],
            ids,
            [ids[0]] * 21,
            ["1234567"],
            ["1" * 25],
            ["1234567a"],
            [""],
            [12345678],
            [ids[0], "bad-id"],
        )
        for bad in invalid_batches:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    resolver.summaries(bad)
        sdk.api.assert_not_called()
        detail.assert_not_called()

    def test_summaries_does_not_pollute_full_series_cache_with_preview_batch(self):
        rows = [
            metadata(CURRENT, "家里家外", season=1, album=ALBUM, total_episode=79,
                     video_list=[{"vid_index": 1, "vid": "11111111"}]),
            metadata(NEXT, "家里家外2", season=2, album=ALBUM, total_episode=111,
                     video_list=[{"vid_index": 1, "vid": "22222222"}]),
        ]
        resolver, sdk, detail = self.resolver(rows)
        sdk.get_episodes_batch = Mock(side_effect=AssertionError("must not call get_episodes_batch"))
        def preview_only(method, path, **kwargs):
            result = sdk._api(method, path, **kwargs)
            if method == "POST" and "," in kwargs["body"]["series_id"]:
                for entry in result["data"].values():
                    entry["video_data"].pop("total_episode", None)
                    entry["video_data"]["video_list"] = [{"vid_index": 1, "vid": "99999999"}]
            return result
        sdk.api.side_effect = preview_only

        summary = resolver.summaries([CURRENT, NEXT])

        self.assertEqual(summary, {CURRENT: {"multiSeason": True}, NEXT: {"multiSeason": True, "seasonIndex": 2}})
        self.assertEqual(len(resolver.values), 0)
        sdk.get_episodes_batch.assert_not_called()
        detail.assert_not_called()

        # Subsequent overview still reads full totals rather than preview rows.
        overview = resolver.overview(CURRENT)
        self.assertEqual([row["series"]["totalEpisodes"] for row in overview["seasons"]], [79, 111])

    def test_summaries_handles_incomplete_ambiguous_expired_and_partial_error_cases(self):
        now = [100.0]
        # 1) Incomplete overview cache must not fabricate seasonCount from partial members;
        #    it falls back to cached current season_summary when present.
        resolver, sdk, _, fallback, rows, ids = self.web_family()
        sdk.search_rows = rows[:1]
        overview = resolver.overview(ids[0])
        self.assertFalse(overview["complete"])
        calls_before = sdk.api.call_count
        self.assertEqual(resolver.summaries([ids[0]]), {ids[0]: {"multiSeason": True, "seasonIndex": 6}})
        self.assertEqual(sdk.api.call_count, calls_before)

        # 2) Complete cache with a gap (seasons 1 and 3 only) must not report seasonCount=2.
        gapped_rows = [
            metadata(CURRENT, "断档剧", season=1, album=ALBUM, total_episode=40,
                     sub_title_list=[{"content": "更新至第3季"}]),
            metadata(THIRD, "断档剧3", season=3, album=ALBUM, total_episode=50),
        ]
        gap_resolver, gap_sdk, _ = self.resolver(gapped_rows, clock=lambda: now[0])
        gap_overview = gap_resolver.overview(CURRENT)
        self.assertTrue(gap_overview["complete"])
        calls_before = gap_sdk.api.call_count
        self.assertEqual(gap_resolver.summaries([CURRENT]), {CURRENT: {"seasonLabel": "更新至第3季"}})
        self.assertEqual(gap_sdk.api.call_count, calls_before)

        # 3) Expired cache entry falls back to batch detail fetch.
        now[0] += 1000
        self.assertEqual(gap_resolver.summaries([CURRENT]), {CURRENT: {"seasonLabel": "更新至第3季"}})
        self.assertEqual(gap_sdk.api.call_count, calls_before + 1)

        # 4) Incomplete cache whose current has no season_summary falls back to batch fetch.
        plain_one = metadata(CURRENT, "无标记剧", total_episode=20)
        plain_one.pop("is_multi_season")
        plain_two = metadata(NEXT, "无标记剧2", total_episode=30)
        plain_two.pop("is_multi_season")
        no_signal_resolver, no_signal_sdk, _ = self.resolver([plain_one, plain_two])
        no_signal_resolver.overview(CURRENT)
        # Force cached bundle incomplete with empty current season_summary.
        expires, bundle = no_signal_resolver.values[CURRENT]
        bundle["complete"] = False
        bundle["current"]["season_summary"] = {}
        no_signal_resolver.values[CURRENT] = (expires, bundle)
        calls_before = no_signal_sdk.api.call_count
        self.assertEqual(no_signal_resolver.summaries([CURRENT]), {CURRENT: {"multiSeason": True, "seasonIndex": 2}})
        self.assertEqual(no_signal_sdk.api.call_count, calls_before)

        # 5) Ambiguous cache is skipped and falls back to batch detail fetch.
        amb_rows = [
            metadata(CURRENT, "春风", season=1, album=ALBUM, total_episode=20),
            metadata(NEXT, "夏雨", season=2, album=ALBUM, total_episode=20),
            metadata(OTHER, "秋露", season=2, album=ALBUM, total_episode=20),
        ]
        amb_resolver, amb_sdk, _ = self.resolver(amb_rows)
        self.assertEqual(amb_resolver.overview(CURRENT)["status"], "ambiguous")
        calls_before = amb_sdk.api.call_count
        self.assertEqual(amb_resolver.summaries([CURRENT]), {CURRENT: {"multiSeason": True}})
        self.assertEqual(amb_sdk.api.call_count, calls_before + 1)

        # 6) Partial upstream row failure in a batch preserves successful rows.
        partial_resolver, partial_sdk, _ = self.resolver([
            metadata(CURRENT, "正常剧", sub_title_list=[{"content": "全3季"}], total_episode=20),
            metadata(NEXT, "缺损剧", total_episode=20),
        ])
        def missing_one(method, path, **kwargs):
            result = partial_sdk._api(method, path, **kwargs)
            result["data"][NEXT] = {"video_data": None}
            return result
        partial_sdk.api.side_effect = missing_one
        self.assertEqual(partial_resolver.summaries([CURRENT, NEXT]), {CURRENT: {"seasonLabel": "全3季"}})

    def test_upcoming_zero_episode_season_overview_succeeds_without_breaking_resolve(self):
        upcoming_id = "12900002"
        released_id = "12900001"
        upcoming = {
            "series_id": upcoming_id, "series_title": "合成漫剧第二季",
            "content_type": 1007, "ai_usage_type": 1, "is_multi_season": True,
            "season_index": 2, "total_episode": 0, "video_list": [],
        }
        released = {
            "series_id": released_id, "series_title": "合成漫剧第一季",
            "content_type": 1004, "ai_usage_type": 1, "is_multi_season": True,
            "season_index": 1, "total_episode": 60,
            "video_list": [{"vid": "v1", "vid_index": 1}],
        }
        resolver, _, _ = self.resolver([upcoming, released])
        original_detail = resolver.detail
        resolver.detail = lambda sid: {"series": {"id": sid}, "episodes": []} if sid == upcoming_id else original_detail(sid)
        self.assertEqual(resolver.summaries([upcoming_id]), {upcoming_id: {"multiSeason": True, "seasonIndex": 2}})
        overview = resolver.overview(upcoming_id)
        self.assertEqual(overview["status"], "found")
        self.assertEqual([item["season"] for item in overview["seasons"]], [1, 2])
        self.assertEqual(overview["seasons"][1]["series"]["totalEpisodes"], 0)
        # Next-season playback jump still rejects 0-episode upcoming entries.
        resolved = resolver.resolve(released_id)
        self.assertEqual(resolved["status"], "none")

    def test_released_season_with_only_upcoming_next_is_single_overview(self):
        released_id = "12900101"
        upcoming_id = "12900102"
        rows = [
            metadata(released_id, "合成漫剧第一季", season=1, album=ALBUM, kind=1004, total_episode=12),
            {**metadata(upcoming_id, "合成漫剧第二季", season=2, album="", kind=1007, total_episode=0),
             "is_multi_season": True},
        ]
        resolver, sdk, _ = self.resolver(rows)
        sdk.SUPPORTS_RELATED_PLAN = True
        base_api = sdk.api.side_effect
        def api(method, path, **kwargs):
            if method == "GET" and path == "/reading/bookapi/plan/v1/":
                return {"code": 0, "data": [{"show_type": 547, "cell_name": "相关作品", "has_more": False,
                    "video_data": [{
                        "series_id": upcoming_id, "title": "合成漫剧第二季", "episode_cnt": 0,
                        "season_index": 2, "content_type": 1007, "tag_info": {"text": "第2季"},
                    }]}]}
            return base_api(method, path, **kwargs)
        sdk.api.side_effect = api
        overview = resolver.overview(released_id)
        self.assertEqual(overview["status"], "single")
        self.assertEqual([item["season"] for item in overview["seasons"]], [1])
        self.assertTrue(overview["complete"])
        self.assertEqual(resolver.summaries([released_id]), {
            released_id: {"seasonCount": 1, "seasonVerified": True},
        })
        self.assertEqual(resolver.resolve(released_id)["status"], "none")

    def test_related_plan_resolves_complete_family_with_upcoming_and_persists_summary(self):
        upcoming_id = "12900002"
        third_id = "12900003"
        rows = [
            metadata(CURRENT, "合成漫剧第一季", season=1, album=ALBUM, kind=1004, total_episode=12),
            {**metadata(upcoming_id, "合成漫剧第二季", season=2, album="", kind=1007, total_episode=0),
             "is_multi_season": True},
            metadata(third_id, "合成漫剧之云州异客", season=3, album=ALBUM, kind=1004, total_episode=18),
        ]
        work = Path(__file__).resolve().parents[2] / "_work/season-summary-tests"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as directory:
            store_path = Path(directory) / "season-summary-cache.json"
            resolver, sdk, detail = self.resolver(rows, store_path=store_path)
            sdk.SUPPORTS_RELATED_PLAN = True
            base_api = sdk.api.side_effect
            plan_rows = [{
                "series_id": row["series_id"], "title": row["series_title"],
                "cover": "https://cdn.example/cover.jpg", "episode_cnt": row.get("total_episode", 0),
                "season_index": row["season_index"], "content_type": row["content_type"],
                "tag_info": {"text": "第" + str(row["season_index"]) + "季"},
            } for row in rows[1:]]
            def api(method, path, **kwargs):
                if method == "GET" and path == "/reading/bookapi/plan/v1/":
                    return {"code": 0, "data": [{"show_type": 547, "cell_name": "相关作品",
                                                 "has_more": False, "video_data": plan_rows}]}
                return base_api(method, path, **kwargs)
            sdk.api.side_effect = api

            summary = resolver.overview(CURRENT, summary_only=True)

            self.assertTrue(summary["complete"])
            self.assertEqual(summary["source"], "official")
            self.assertEqual([item["season"] for item in summary["seasons"]], [1, 3])
            self.assertEqual(summary["seasons"][1]["series"]["totalEpisodes"], 18)
            search_calls = [call for call in sdk.api.call_args_list
                            if call.args[0] == "GET" and call.args[1] == "/reading/bookapi/search/tab/v"]
            self.assertEqual(search_calls, [])
            self.assertEqual(sdk.api.call_count, 2)  # current detail + related plan only
            detail.assert_not_called()
            self.assertEqual(resolver.summaries([CURRENT, upcoming_id, third_id]), {
                CURRENT: {"seasonCount": 2, "seasonVerified": True},
                upcoming_id: {"seasonCount": 2, "seasonVerified": True},
                third_id: {"seasonCount": 2, "seasonVerified": True},
            })
            self.assertEqual(sdk.api.call_count, 2)
            self.assertEqual(resolver.resolve(CURRENT)["status"], "none")
            self.assertEqual([item["season"] for item in resolver.overview(CURRENT)["seasons"]], [1, 3])
            self.assertTrue(store_path.is_file())

            restarted, restarted_sdk, _ = self.resolver(rows, store_path=store_path)
            self.assertEqual(restarted.summaries([CURRENT, upcoming_id, third_id]), {
                CURRENT: {"seasonCount": 2}, upcoming_id: {"seasonCount": 2}, third_id: {"seasonCount": 2},
            })
            restarted_sdk.api.assert_not_called()

    def test_related_plan_accepts_non_first_current_season(self):
        current_id = "12900012"
        first_id = "12900011"
        third_id = "12900013"
        rows = [
            metadata(first_id, "合成漫剧第一季", season=1, album=ALBUM, kind=1004, total_episode=12),
            metadata(current_id, "合成漫剧第二季", season=2, album=ALBUM, kind=1004, total_episode=16),
            metadata(third_id, "合成漫剧第三季", season=3, album=ALBUM, kind=1004, total_episode=18),
        ]
        resolver, sdk, _ = self.resolver(rows)
        sdk.SUPPORTS_RELATED_PLAN = True
        base_api = sdk.api.side_effect
        plan_rows = [{
            "series_id": row["series_id"], "title": row["series_title"],
            "episode_cnt": row["total_episode"], "season_index": row["season_index"],
            "content_type": row["content_type"], "tag_info": {"text": "第" + str(row["season_index"]) + "季"},
        } for row in (rows[0], rows[2])]
        def api(method, path, **kwargs):
            if method == "GET" and path == "/reading/bookapi/plan/v1/":
                return {"code": 0, "data": [{"show_type": 547, "has_more": False, "video_data": plan_rows}]}
            return base_api(method, path, **kwargs)
        sdk.api.side_effect = api

        result = resolver.overview(current_id, summary_only=True)

        self.assertTrue(result["complete"])
        self.assertEqual(result["currentSeason"], 2)
        self.assertEqual([item["season"] for item in result["seasons"]], [1, 2, 3])
        self.assertEqual(resolver.summaries([first_id, current_id, third_id]), {
            first_id: {"seasonCount": 3, "seasonVerified": True},
            current_id: {"seasonCount": 3, "seasonVerified": True},
            third_id: {"seasonCount": 3, "seasonVerified": True},
        })

    def test_related_plan_rejects_unrelated_family_and_non_explicit_pagination_end(self):
        current = metadata("12900021", "甲剧第二季", season=2, album="", kind=1004, total_episode=12)
        current["is_multi_season"] = True
        unrelated = [
            {"series_id": "12900022", "title": "乙剧第二季", "season_index": 2, "content_type": 1004,
             "episode_cnt": 12, "tag_info": {"text": "第2季"}},
            {"series_id": "12900023", "title": "丙剧第三季", "season_index": 3, "content_type": 1004,
             "episode_cnt": 18, "tag_info": {"text": "第3季"}},
        ]
        resolver, sdk, _ = self.resolver([current])
        sdk.SUPPORTS_RELATED_PLAN = True
        sdk.api.side_effect = lambda method, path, **kwargs: (
            {"code": 0, "data": [{"show_type": 547, "has_more": False, "video_data": unrelated}]}
            if method == "GET" and path == "/reading/bookapi/plan/v1/" else
            {"search_tabs": [{"tab_type": 29, "data": [current], "has_more": False}]}
            if method == "GET" else
            {"data": {"12900021": {"video_data": deepcopy(current)}}}
        )
        rejected = resolver.overview("12900021", summary_only=True)
        self.assertEqual(rejected["status"], "single")
        self.assertEqual([item["season"] for item in rejected["seasons"]], [2])

        official = metadata("12900031", "合成分页第一季", season=1, album=ALBUM, kind=1004, total_episode=12)
        rows = [{"series_id": "12900032", "title": "合成分页第二季", "season_index": 2,
                 "content_type": 1004, "episode_cnt": 14, "tag_info": {"text": "第2季"}}]
        resolver, sdk, _ = self.resolver([official])
        sdk.SUPPORTS_RELATED_PLAN = True
        sdk.api.side_effect = lambda method, path, **kwargs: (
            {"code": 0, "data": [{"show_type": 547, "video_data": rows}]}
            if method == "GET" and path == "/reading/bookapi/plan/v1/" else
            {"search_tabs": [{"tab_type": 29, "data": [official], "has_more": False}]}
            if method == "GET" else
            {"data": {"12900031": {"video_data": deepcopy(official)}}}
        )
        incomplete = resolver.overview("12900031", summary_only=True)
        self.assertEqual(incomplete["status"], "single")

        labelled = metadata("12900041", "合成标签第一季", season=1, album=ALBUM, kind=1004,
                            total_episode=12, sub_title_list=[{"content": "共3季", "data_type": 0}])
        resolver, sdk, _ = self.resolver([labelled])
        sdk.SUPPORTS_RELATED_PLAN = True
        sdk.api.side_effect = lambda method, path, **kwargs: (
            {"code": 0, "data": [{"show_type": 547, "has_more": False, "video_data": [{
                "series_id": "12900042", "title": "合成标签第二季", "season_index": 2,
                "content_type": 1004, "episode_cnt": 14, "tag_info": {"text": "第2季"}}]}]}
            if method == "GET" and path == "/reading/bookapi/plan/v1/" else
            {"search_tabs": [{"tab_type": 29, "data": [labelled], "has_more": False}]}
            if method == "GET" else
            {"data": {"12900041": {"video_data": deepcopy(labelled)}}}
        )
        self.assertEqual(resolver.overview("12900041", summary_only=True)["status"], "single")

    def test_superseded_flight_cannot_persist_summary_after_clear(self):
        rows = [
            metadata(CURRENT, "合成并发持久化", season=1, album=ALBUM, total_episode=12),
            metadata(NEXT, "合成并发持久化第二季", season=2, album=ALBUM, total_episode=22),
        ]
        work = Path(__file__).resolve().parents[2] / "_work/season-summary-tests"
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as directory:
            store_path = Path(directory) / "season-summary-cache.json"
            resolver, _, _ = self.resolver(rows, store_path=store_path)
            ready, release, errors = threading.Event(), threading.Event(), []
            def delayed_read(_label, load):
                result = load()
                if threading.current_thread() is older:
                    ready.set()
                    if not release.wait(timeout=3):
                        raise AssertionError("superseded read was not released")
                return result
            resolver.read = delayed_read
            def lookup():
                try:
                    resolver.overview(CURRENT)
                except Exception as error:
                    errors.append(error)
            older = threading.Thread(target=lookup)
            try:
                older.start()
                self.assertTrue(ready.wait(timeout=3))
                resolver.clear()
            finally:
                release.set()
                older.join(timeout=3)
            self.assertFalse(older.is_alive())
            self.assertEqual(errors, [])
            self.assertFalse(store_path.exists())


if __name__ == "__main__":
    unittest.main()
