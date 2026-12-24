"""Offline gateway/provider contracts; all account fixtures are synthetic."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import threading
import time
import types
import json
import tempfile
import ast
import unittest
import uuid
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from gateway import create_app
from provider import CatalogCache, Provider, ProviderError, RequestCache, SessionVault, normalize_series
from device_identity import DeviceIdentityStore, IdentityError, RegistrationResult


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(__file__).resolve().parent / ".work" / self._testMethodName
        import shutil
        shutil.rmtree(self.work, ignore_errors=True)
        self.work.mkdir(parents=True, exist_ok=True)
        self.sdk = types.SimpleNamespace(
            get_episodes=Mock(return_value=({"series_id": "12345678", "title": "测试短剧", "episode_cnt": 2},
                 [{"index": 1, "vid": "23456789", "title": "第一集", "duration": 60},
                  {"index": 2, "vid": "23456790", "title": "第二集", "duration": 60}])),
            search=Mock(return_value=[{"series_id": "12345678", "title": "测试短剧", "episode_cnt": 2}]),
            browse=Mock(return_value=[{"series_id": "12345678", "title": "测试真人剧", "episode_cnt": 2}]),
            feed=Mock(return_value={"items": [{"seriesId": "34567890", "title": "推荐剧"}], "session": "test-feed", "offset": 1}),
            filters=Mock(return_value=[{"type": "category_dim_theme", "items": [{"id": "all", "name": "全部"},
                       {"id": "cate_plot", "name": "剧情"}]}]))
        self.account = types.SimpleNamespace(
            public_session=Mock(return_value={"loggedIn": True, "uid": "synthetic-user", "userName": "测试", "mobile": "138****0000"}),
            load_session=Mock(return_value={"uid": "synthetic-user", "token": "synthetic-only"}),
            save_session=Mock(), set_favorite=Mock(return_value={"ok": True}),
            _history_all_cached=Mock(return_value=([], 0, True, "", False)),
            remote_progress=Mock(return_value={"ok": True, "episode": 0, "updatedAt": 0, "reason": "absent"}),
            remote_favorites=Mock(return_value={"ok": True, "items": []}),
            _session_identity=Mock(return_value="synthetic-identity"), _account_changed=Mock(return_value=False),
            remote_history_page=Mock(return_value={"ok": True, "items": [], "total": 0, "nextOffset": 0, "hasMore": False}),
            _call=Mock(return_value={"code": 0, "data": {}, "video_data": []}), _json=lambda response: response)
        self.mfa_context = {}
        def save_mfa(value):
            self.mfa_context = {**value, "at": value.get("at") or time.time()}
        self.account.load_mfa = Mock(side_effect=lambda: dict(self.mfa_context))
        self.account.save_mfa = Mock(side_effect=save_mfa)
        self.account.mask_mobile = lambda value: str(value)[:3] + "****" + str(value)[-4:]
        self.account.send_code = Mock(return_value={"ok": True})
        self.account.verify_mfa = Mock(return_value={"ok": False, "pending": True})
        self.account.sms_login = Mock(return_value={"ok": False, "mfaRequired": True, "mfa": {
            "cookie": "synthetic-cookie-fixture", "encryptUid": "synthetic-private-context", "smsCodeKey": "synthetic-key",
            "verifyWays": [{"way": "mobile_up_sms_verify", "channelMobile": "10690000", "smsContent": "测试验证"}],
            "at": time.time()}})
        self.provider = Provider(self.work, self.sdk, self.account)
        self.addCleanup(self.provider.close)

    def test_model_normalization_matches_typescript_contract(self):
        model = normalize_series({"series_id": "12345678", "title": "剧", "episode_cnt": 6,
                                  "category": "剧情 / 科幻", "celebrities": [{"演员": "演员甲"}]})
        self.assertEqual(model["id"], "12345678")
        self.assertEqual(model["totalEpisodes"], 6)
        self.assertEqual(model["tags"], ["剧情", "科幻"])
        self.assertEqual(model["actors"], ["演员甲"])

    def test_cached_detail_only_fetches_sdk_once(self):
        self.assertEqual(self.provider.detail("12345678")["episodes"][1]["vid"], "23456790")
        self.provider.detail("12345678")
        self.sdk.get_episodes.assert_called_once()

    def test_logout_clears_playback_route_preferences_and_fallback_state(self):
        reset = Mock()
        self.provider.web_search = types.SimpleNamespace(reset_fallback_state=reset)
        self.provider._mobile_empty_until = time.monotonic() + 60
        self.provider._prefer_website_until = time.time() + 3600
        self.provider._playback_preferences["preferWebsiteUntil"] = self.provider._prefer_website_until
        self.provider._save_playback_preferences()
        self.account.clear_session = Mock()

        self.provider.logout()

        reset.assert_called_once_with()
        self.assertEqual(self.provider._mobile_empty_until, 0.0)
        self.assertEqual(self.provider._prefer_website_until, 0.0)
        self.assertEqual(json.loads((self.work / "playback-preference.json").read_text(encoding="utf-8")), {})

    def test_detail_fast_skips_enrichment_and_persists_core_across_restart(self):
        self.sdk.book_stats = Mock(return_value={"score": "8.6", "scoreCount": 9})
        self.sdk.main_creators = Mock(return_value={"cast": [{"name": "主演甲"}], "producer": "出品甲"})
        started = time.monotonic()
        fast = self.provider.detail_fast("12345678")
        elapsed = time.monotonic() - started
        self.assertLess(elapsed, 0.5)
        self.assertEqual(fast["series"]["title"], "测试短剧")
        self.assertEqual(len(fast["episodes"]), 2)
        self.assertFalse(fast["series"].get("score"))
        self.assertNotIn("producer", fast["series"])
        self.sdk.book_stats.assert_not_called()
        self.sdk.main_creators.assert_not_called()
        self.provider.close()
        restarted = Provider(self.work, self.sdk, self.account)
        self.addCleanup(restarted.close)
        again = restarted.detail_core("12345678")
        self.assertEqual(again["episodes"][0]["vid"], "23456789")
        self.sdk.get_episodes.assert_called_once()
        enrichment = restarted.detail_enrichment("12345678")
        self.assertEqual(enrichment["score"], "8.6")
        self.assertEqual(enrichment["producer"], "出品甲")
        self.sdk.book_stats.assert_called_once_with("12345678")

    def test_detail_fast_unknown_empty_shell_still_reports_not_found(self):
        self.sdk.get_episodes.return_value = (
            {"series_id": "12345678", "title": "12345678", "episode_cnt": 0}, [])
        self.sdk.book_stats = Mock(return_value={})
        self.sdk.main_creators = Mock(return_value={})
        with self.assertRaises(ProviderError) as caught:
            self.provider.detail_fast("12345678")
        self.assertEqual(caught.exception.code, "SERIES_NOT_FOUND")

    def test_initial_content_read_waits_for_device_identity_then_retries(self):
        calls = []
        def loader():
            calls.append(1)
            if len(calls) == 1:
                raise IdentityError("IDENTITY_NOT_COMMITTED")
            return {"ok": True}
        waited = []
        self.provider.device_identity_worker = types.SimpleNamespace(wait=lambda timeout: waited.append(timeout) or True, close=Mock())
        self.assertEqual(self.provider._read("读取筛选条件", loader), {"ok": True})
        self.assertEqual(len(calls), 2)
        self.assertEqual(waited, [15.0])

    def test_identity_wait_timeout_keeps_safe_provider_error(self):
        calls = []
        def loader():
            calls.append(1)
            raise IdentityError("IDENTITY_NOT_COMMITTED")
        self.provider.device_identity_worker = types.SimpleNamespace(wait=lambda timeout: False, close=Mock())
        with self.assertRaises(ProviderError) as caught:
            self.provider._read("读取筛选条件", loader)
        self.assertEqual(caught.exception.code, "UPSTREAM_UNAVAILABLE")
        self.assertEqual(len(calls), 1)

    def pending_search_provider(self):
        directory = self.work / ("search-identity-" + uuid.uuid4().hex)
        directory.mkdir(parents=True, exist_ok=True)
        legacy = {"device_id": "401", "iid": "501", "cdid": str(uuid.uuid4()),
                  "registered": True, "source": "bundled",
                  "normal_session_id": str(uuid.uuid4()) + "#1",
                  "cold_start_session_id": str(uuid.uuid4())}
        (directory / "desktop-device.json").write_text(json.dumps(legacy), encoding="utf-8")
        store = DeviceIdentityStore(directory, profile={"version_code": "74732", "version_name": "7.4.7.32"})
        store.prepare(require_session_validation=False)
        attempts, used = [], []
        def search_page(query, **_options):
            attempts.append(query)
            identity = store.committed_identity()
            used.append(identity["device_id"])
            return {"items": [{"id": "12345678", "title": "提交后的搜索", "cover": "",
                               "intro": "", "totalEpisodes": 1, "tags": [], "actors": [], "score": ""}],
                    "hasMore": False, "offset": 1, "passback": "", "search_id": "fixture", "complete": True}
        sdk = types.SimpleNamespace(search_page=search_page)
        provider = Provider(self.work / ("search-provider-" + uuid.uuid4().hex), sdk, self.account)
        self.addCleanup(provider.close)
        return store, legacy, attempts, used, provider

    def test_search_waits_for_committed_identity_and_retries_after_commit(self):
        store, legacy, attempts, used, provider = self.pending_search_provider()
        self.assertEqual(store.active_identity()["device_id"], legacy["device_id"])
        with self.assertRaises(IdentityError) as pending:
            store.committed_identity()
        self.assertEqual(pending.exception.code, "IDENTITY_NOT_COMMITTED")
        waits, committed = [], []
        def wait(timeout):
            waits.append(timeout)
            committed.append(store.ensure_identity(lambda seed: RegistrationResult.from_response(
                {"device_id": "7011", "install_id": "7101"}, http_status=200)))
            return True
        provider.device_identity_worker = types.SimpleNamespace(wait=wait, close=Mock())
        result = provider.search("迁移窗口")
        self.assertEqual(result["items"][0]["title"], "提交后的搜索")
        self.assertEqual(result["source"], "mobile-drama")
        self.assertEqual(attempts, ["迁移窗口", "迁移窗口"])
        self.assertEqual(used, ["7011"])
        self.assertNotIn(legacy["device_id"], used)
        self.assertEqual(waits, [15.0])
        self.assertEqual(committed[0]["device_id"], "7011")
        self.assertEqual(store.committed_identity(), committed[0])

    def test_search_pending_identity_timeout_is_error_not_empty_results(self):
        _store, legacy, attempts, used, provider = self.pending_search_provider()
        provider.device_identity_worker = types.SimpleNamespace(
            wait=Mock(return_value=False), close=Mock())
        with self.assertRaises(ProviderError) as caught:
            provider.search("迁移窗口")
        self.assertEqual(caught.exception.code, "UPSTREAM_UNAVAILABLE")
        self.assertEqual(attempts, ["迁移窗口"])
        self.assertEqual(used, [])
        self.assertNotIn(legacy["device_id"], used)

    @staticmethod
    def raw_history(start, count, updated_at=1790000000000):
        return [{"book_id_str": str(12345678 + index), "book_name": "测试剧", "vid_index": 3,
                 "read_timestamp_ms": updated_at - index * 1000, "episode_cnt": 40,
                 "current_play_position": 12000} for index in range(start, start + count)]

    def test_history_returns_entire_server_page_and_advances_by_consumed_rows(self):
        # The server ignores requested limit=100 and returns 500; none are cut away.
        self.account.remote_history_page.side_effect = [
            {"ok": True, "items": self.raw_history(0, 500), "total": 650, "nextOffset": 500, "hasMore": True},
            {"ok": True, "items": self.raw_history(500, 150), "total": 650, "nextOffset": 650, "hasMore": False}]
        first = self.provider.history(limit=100)
        self.assertEqual(len(first["items"]), 500)
        self.assertTrue(first["hasMore"])
        self.assertFalse(first["complete"])
        second = self.provider.history(first["nextCursor"], limit=100)
        self.assertEqual(len(second["items"]), 150)
        self.assertTrue(second["complete"])
        self.assertFalse(second["hasMore"])
        self.assertEqual(self.account.remote_history_page.call_args.kwargs["offset"], 500)
        self.assertEqual(len({item["series"]["id"] for item in first["items"] + second["items"]}), 650)
        self.account._call.assert_not_called()

    def test_history_original_timestamp_is_seconds_and_zero_stays_unknown(self):
        raw = self.raw_history(0, 1)
        raw += [{**raw[0], "book_id_str": "23456789", "read_timestamp_ms": 0}]
        self.account.remote_history_page.return_value = {"ok": True, "items": raw, "hasMore": False}
        items = self.provider.history()["items"]
        self.assertEqual(items[0]["watchedAt"], 1790000000)
        self.assertEqual(items[1]["watchedAt"], 0)
        self.assertEqual(items[0]["position"], 12)

    def test_history_deduplicates_by_actual_latest_time_not_larger_episode(self):
        raw = self.raw_history(0, 1)
        raw[0]["vid_index"] = 30
        raw += [{**raw[0], "vid_index": 2, "read_timestamp_ms": raw[0]["read_timestamp_ms"] + 1000}]
        self.account.remote_history_page.return_value = {"ok": True, "items": raw, "hasMore": False}
        items = self.provider.history()["items"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["episode"], 2)

    def test_history_failed_later_page_is_retryable_without_discarding_previous_records(self):
        self.account.remote_history_page.side_effect = [
            {"ok": True, "items": self.raw_history(0, 100), "total": 200, "nextOffset": 100, "hasMore": True},
            {"ok": False},
            {"ok": True, "items": self.raw_history(100, 100), "total": 200, "nextOffset": 200, "hasMore": False}]
        first = self.provider.history()
        failed = self.provider.history(first["nextCursor"])
        self.assertEqual(failed["items"], [])
        self.assertTrue(failed["hasMore"])
        self.assertEqual(failed["nextCursor"], first["nextCursor"])
        self.assertIn("保留", failed["warning"])
        recovered = self.provider.history(failed["nextCursor"])
        self.assertEqual(len(first["items"] + recovered["items"]), 200)
        self.assertTrue(recovered["complete"])

    def test_history_cursor_cannot_cross_accounts_or_be_forged(self):
        self.account.remote_history_page.return_value = {"ok": True, "items": self.raw_history(0, 100), "total": 300,
                                                        "nextOffset": 100, "hasMore": True}
        first = self.provider.history()
        with self.assertRaises(ProviderError) as error:
            self.provider.history(first["nextCursor"] + "tampered")
        self.assertEqual(error.exception.code, "HISTORY_CURSOR_INVALID")
        self.account.public_session.return_value = {"loggedIn": True, "uid": "another-user"}
        with self.assertRaises(ProviderError) as error:
            self.provider.history(first["nextCursor"])
        self.assertEqual(error.exception.code, "ACCOUNT_CHANGED")
        self.account.remote_history_page.assert_called_once()

    def test_history_repeated_page_stops_with_warning_instead_of_false_completion(self):
        self.account.remote_history_page.return_value = {"ok": True, "items": self.raw_history(0, 100), "total": 300,
                                                        "nextOffset": 100, "hasMore": True}
        first = self.provider.history()
        second = self.provider.history(first["nextCursor"])
        self.assertEqual(second["items"], [])
        self.assertFalse(second["complete"])
        self.assertFalse(second["hasMore"])
        self.assertIn("重复", second["warning"])

    def test_history_page_cache_reuses_one_read_and_refresh_reloads(self):
        self.provider.history()
        self.provider.history()
        self.account.remote_history_page.assert_called_once()
        self.provider.history(refresh=True)
        self.assertEqual(self.account.remote_history_page.call_count, 2)

    def test_history_account_change_during_page_fetch_discards_old_results(self):
        self.account._account_changed.return_value = True
        with self.assertRaises(ProviderError) as error:
            self.provider.history()
        self.assertEqual(error.exception.code, "ACCOUNT_CHANGED")

    def test_library_reads_use_the_requested_account_snapshot(self):
        self.account.public_session.side_effect = lambda credentials=None: {
            "loggedIn": True,
            "uid": (credentials if credentials is not None else self.account.load_session())["uid"],
        }
        self.provider.history(expected_uid="synthetic-user")
        self.provider.favorites(expected_uid="synthetic-user")
        self.assertEqual(self.account.remote_history_page.call_args.kwargs["session"]["uid"], "synthetic-user")
        self.assertEqual(self.account.remote_favorites.call_args.kwargs["session"]["uid"], "synthetic-user")
        self.account.load_session.return_value = {"uid": "other-account"}
        for read in (self.provider.history, self.provider.favorites):
            with self.assertRaises(ProviderError) as result:
                read(expected_uid="synthetic-user")
            self.assertEqual(result.exception.code, "ACCOUNT_CHANGED")
        self.assertEqual(self.account.remote_history_page.call_count, 1)
        self.assertEqual(self.account.remote_favorites.call_count, 1)

    def test_library_routes_accept_opaque_uids_supported_by_session_migration(self):
        uid = "#fixture_" + "Q" * 499 + "+/=="
        self.account.load_session.return_value = {"uid": uid}
        self.account.public_session.return_value = {"loggedIn": True, "uid": uid}
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            for route in ("/account/history", "/account/favorites"):
                with self.subTest(route=route):
                    response = client.get(route, params={"expectedUid": uid}, headers={"Authorization": "Bearer " + "a" * 64})
                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.json()["items"], [])

    def test_discover_respects_selected_genre_and_recommend_uses_feed(self):
        self.assertEqual(self.provider.home("short_play")["items"][0]["title"], "测试真人剧")
        self.sdk.browse.assert_called_once_with("short_play", sort="hot_score", max_items=30)
        self.sdk.feed.assert_not_called()
        self.assertEqual(self.provider.home("short_play", mode="recommend")["items"][0]["id"], "34567890")
        self.sdk.feed.assert_called_once()

    def test_content_gender_reaches_discover_and_rank_with_separate_caches(self):
        self.sdk.browse.side_effect = lambda *args, **kwargs: [{
            "series_id": "12345678" if kwargs.get("gender") == "1" else "23456789",
            "title": "男频剧" if kwargs.get("gender") == "1" else "女频剧"}]
        male = self.provider.home("short_play", gender="1")
        female = self.provider.home("short_play", gender="0")
        self.assertEqual(male["items"][0]["title"], "男频剧")
        self.assertEqual(female["items"][0]["title"], "女频剧")
        self.assertEqual(self.sdk.browse.call_args_list[0].kwargs["gender"], "1")
        self.assertEqual(self.sdk.browse.call_args_list[1].kwargs["gender"], "0")
        short_selector = self.rank_selector("human", "human_hot_play")
        comic_selector = self.rank_selector("comic_series_rank", "comic_series_new_rank")
        self.sdk.api = Mock(side_effect=[
            self.ranking_page(11111111, selector=short_selector),
            self.ranking_page(12345678, selector=short_selector),
            self.ranking_page(11111111, selector=short_selector),
            self.ranking_page(23456789, selector=short_selector),
            self.ranking_page(11111111, selector=comic_selector),
            self.ranking_page(34567890, selector=comic_selector),
        ])
        female_rank = self.provider.rank("hot", "short_play", gender="0")
        male_rank = self.provider.rank("hot", "short_play", gender="1")
        self.assertEqual(female_rank["items"][0]["id"], "12345678")
        self.assertEqual(male_rank["items"][0]["id"], "23456789")
        self.assertEqual(female_rank["filters"]["groups"][0],
                         {"type": "other", "name": "综合", "items": [
                             {"id": "", "name": "总榜"},
                             {"id": "gender_female", "name": "女频"},
                             {"id": "gender_male", "name": "男频"}]})
        calls = [call.kwargs["extra_query"] for call in self.sdk.api.call_args_list]
        female = [query for query in calls if query["selected_items"] == "human"
                  and query.get("panel_selected_items") == "gender_female"]
        male = [query for query in calls if query["selected_items"] == "human"
                and query.get("panel_selected_items") == "gender_male"]
        self.assertEqual(len(female), 1)
        self.assertEqual(len(male), 1)
        self.assertEqual(female[0]["sub_selected_items"], "human_hot_play")
        self.assertNotEqual(female[0]["session_uuid"], male[0]["session_uuid"])
        self.assertTrue(any("panel_selected_items" not in query for query in calls[:2]))
        self.sdk.rank = Mock(return_value=[{"series_id": "23456789", "title": "女频漫剧"}])
        ranked = self.provider.rank("new", "comic_series", gender="0")
        self.assertEqual(ranked["items"][0]["id"], "34567890")
        self.sdk.rank.assert_not_called()
        comic_query = self.sdk.api.call_args.kwargs["extra_query"]
        self.assertEqual(comic_query["selected_items"], "comic_series_rank")
        self.assertEqual(comic_query["sub_selected_items"], "comic_series_new_rank")
        self.assertEqual(comic_query["panel_selected_items"], "gender_female")
        calls = self.sdk.api.call_count
        with self.assertRaises(ProviderError):
            self.provider.home("short_play", gender="2")
        with self.assertRaises(ProviderError):
            self.provider.rank("hot", "short_play", gender="all")
        self.assertEqual(self.sdk.api.call_count, calls)

    def test_gendered_recommendation_uses_category_pages_instead_of_unfiltered_feed(self):
        self.sdk.browse_page = Mock(return_value={
            "items": [{"series_id": "12345678", "title": "女频推荐"}],
            "offset": 18, "shown": ["12345678"], "hasMore": True})
        first = self.provider.home("short_play", mode="recommend", gender="0")
        self.assertEqual(first["items"][0]["title"], "女频推荐")
        self.assertTrue(first["hasMore"])
        self.assertTrue(first["cursor"])
        self.sdk.feed.assert_not_called()
        self.assertEqual(self.sdk.browse_page.call_args.kwargs,
                         {"sort": "hot_score", "offset": 0, "shown": [], "gender": "0"})
        self.provider.home("short_play", mode="recommend", gender="0", cursor=first["cursor"])
        self.assertEqual(self.sdk.browse_page.call_args.kwargs["offset"], 18)
        self.assertEqual(self.sdk.browse_page.call_args.kwargs["shown"], ["12345678"])
        self.assertEqual(self.sdk.browse_page.call_args.kwargs["gender"], "0")
        calls = self.sdk.browse_page.call_count
        with self.assertRaises(ProviderError) as error:
            self.provider.home("short_play", mode="recommend", gender="1", cursor=first["cursor"])
        self.assertEqual(error.exception.code, "CURSOR_EXPIRED")
        self.assertEqual(self.sdk.browse_page.call_count, calls)

    def test_gendered_recommendation_falls_back_to_one_shot_browse_for_legacy_sdk(self):
        self.provider.home("short_play", mode="recommend", gender="1")
        self.sdk.feed.assert_not_called()
        self.sdk.browse.assert_called_once_with("short_play", sort="hot_score", gender="1", max_items=30)

    def test_recommend_feed_refresh_rotates_to_next_batch(self):
        self.sdk.feed = Mock(side_effect=[
            {"items": [{"seriesId": "11111111", "title": "第一批"}], "session": "s1", "offset": 1, "has_more": True},
            {"items": [{"seriesId": "22222222", "title": "第二批"}], "session": "s2", "offset": 2, "has_more": True},
        ])
        first = self.provider.home("short_play", mode="recommend")
        self.assertEqual([item["id"] for item in first["items"]], ["11111111"])
        same = self.provider.home("short_play", mode="recommend")
        self.assertEqual([item["id"] for item in same["items"]], ["11111111"])
        self.assertEqual(self.sdk.feed.call_count, 1)
        second = self.provider.home("short_play", mode="recommend", refresh=True)
        self.assertEqual([item["id"] for item in second["items"]], ["22222222"])
        self.assertEqual(self.sdk.feed.call_count, 2)
        self.assertEqual(self.sdk.feed.call_args.kwargs, {"session": "s1", "offset": 1, "limit": 18})

    def test_recommend_feed_restarts_after_stream_end(self):
        self.sdk.feed = Mock(side_effect=[
            {"items": [{"seriesId": "11111111", "title": "第一批"}], "session": "s1", "offset": 1, "has_more": False},
            {"items": [{"seriesId": "11111111", "title": "第一批"}], "session": "s1", "offset": 1, "has_more": False},
        ])
        self.provider.home("short_play", mode="recommend")
        again = self.provider.home("short_play", mode="recommend", refresh=True)
        self.assertEqual(again["items"][0]["id"], "11111111")
        self.assertEqual(self.sdk.feed.call_args.kwargs["session"], "")
        self.assertEqual(self.sdk.feed.call_args.kwargs["offset"], 0)

    def test_recommend_browse_refresh_rotates_comic_batches_without_overlap(self):
        def page(start):
            ids = [str(51000000 + start + index) for index in range(18)]
            return {"items": [{"series_id": sid, "title": f"漫剧 {sid}"} for sid in ids],
                    "offset": start + 18, "shown": ids, "hasMore": start < 60}
        self.sdk.browse_page = Mock(side_effect=[page(0), page(18), page(36), page(54)])
        first = self.provider.home("comic_series", mode="recommend")
        first_ids = [item["id"] for item in first["items"]]
        self.assertEqual(len(first_ids), 30)
        self.assertEqual(first_ids[0], "51000000")
        self.assertEqual(first_ids[-1], "51000029")
        self.assertFalse(first["hasMore"])
        self.assertEqual(self.sdk.browse_page.call_count, 2)
        same = self.provider.home("comic_series", mode="recommend")
        self.assertEqual([item["id"] for item in same["items"]], first_ids)
        self.assertEqual(self.sdk.browse_page.call_count, 2)
        second = self.provider.home("comic_series", mode="recommend", refresh=True)
        second_ids = [item["id"] for item in second["items"]]
        self.assertEqual(len(second_ids), 30)
        self.assertTrue(set(second_ids).isdisjoint(first_ids))
        self.assertEqual(second_ids[0], "51000030")
        self.assertEqual(second_ids[-1], "51000059")
        self.sdk.browse.assert_not_called()

    def test_gendered_recommend_refresh_advances_category_page(self):
        self.sdk.browse_page = Mock(side_effect=[
            {"items": [{"series_id": "12345678", "title": "女频第一页"}],
             "offset": 18, "shown": ["12345678"], "hasMore": True},
            {"items": [{"series_id": "23456789", "title": "女频第二页"}],
             "offset": 36, "shown": ["12345678", "23456789"], "hasMore": True},
        ])
        first = self.provider.home("short_play", mode="recommend", gender="0")
        self.assertEqual(first["items"][0]["id"], "12345678")
        same = self.provider.home("short_play", mode="recommend", gender="0")
        self.assertEqual(same["items"][0]["id"], "12345678")
        self.assertEqual(self.sdk.browse_page.call_count, 1)
        second = self.provider.home("short_play", mode="recommend", gender="0", refresh=True)
        self.assertEqual(second["items"][0]["id"], "23456789")
        self.assertEqual(self.sdk.browse_page.call_args.kwargs["offset"], 18)
        self.assertEqual(self.sdk.browse_page.call_args.kwargs["shown"], ["12345678"])

    def test_recommend_rotation_survives_provider_restart(self):
        self.sdk.browse_page = Mock(side_effect=[
            {"items": [{"series_id": "61000000", "title": "批次一"}],
             "offset": 18, "shown": ["61000000"], "hasMore": True},
            {"items": [{"series_id": "62000000", "title": "批次二"}],
             "offset": 36, "shown": ["61000000", "62000000"], "hasMore": True},
            {"items": [{"series_id": "63000000", "title": "批次三"}],
             "offset": 54, "shown": ["61000000", "62000000", "63000000"], "hasMore": True},
        ])
        first = self.provider.home("short_play", mode="recommend", gender="0")
        self.assertEqual(first["items"][0]["id"], "61000000")
        self.provider.close()
        restarted = Provider(self.work, self.sdk, self.account)
        self.addCleanup(restarted.close)
        second = restarted.home("short_play", mode="recommend", gender="0", refresh=True)
        self.assertEqual(second["items"][0]["id"], "62000000")
        third = restarted.home("short_play", mode="recommend", gender="0", refresh=True)
        self.assertEqual(third["items"][0]["id"], "63000000")

    def test_series_ranking_is_a_rank_only_official_category(self):
        self.sdk.api = Mock(return_value={"code": 0, "data": {"cell_view": {
            "cell_data": [{"video_data": [{"series_id": "12345678", "title": "测试系列",
                "jump_schema": "dragon8662://videoDetail?video_series_id=23456789",
                "sub_title_list": [{"content": "更新至第3季"}], "episode_cnt": 207}]}], "has_more": False}}})
        result = self.provider.rank("recommend", "series")
        self.assertEqual(result["items"][0]["id"], "23456789")
        self.assertEqual(result["items"][0]["tags"], ["更新至第3季"])
        self.assertEqual(result["items"][0]["totalEpisodes"], 0)
        self.sdk.browse.assert_not_called()
        with self.assertRaises(ProviderError):
            self.provider.home("series")
        with self.assertRaises(ProviderError):
            self.provider.rank("hot", "series")

    def test_series_ranking_route_and_board_caches_stay_separate(self):
        self.sdk.api = Mock(side_effect=[
            {"code": 0, "data": {"cell_view": {"cell_data": [{"video_data": [{"series_id": "12345678", "title": "推荐系列"}]}], "has_more": False}}},
            {"code": 0, "data": {"cell_view": {"cell_data": [{"video_data": [{"series_id": "23456789", "title": "新季系列"}]}], "has_more": False}}}])
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            headers = {"Authorization": "Bearer " + "a" * 64}
            for board, expected in (("recommend", "12345678"), ("new", "23456789"), ("recommend", "12345678")):
                response = client.get("/catalog/rank", params={"genre": "series", "board": board}, headers=headers)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["items"][0]["id"], expected)
        self.assertEqual(self.sdk.api.call_count, 2)

    def test_series_ranking_exposes_continuation_instead_of_ending_at_first_screen(self):
        self.sdk.api = Mock(side_effect=[self.ranking_page(
            *(12345678 + index for index in range(start, start + 16)),
            more=start < 64, next_offset=start + 16) for start in range(0, 80, 16)])
        first = self.provider.rank("recommend", "series")
        self.assertTrue(first.get("hasMore"), "官方仍有后续系列时必须展示加载更多入口")
        self.assertTrue(first.get("cursor"))
        self.assertEqual(len(first["items"]), 16)
        self.assertEqual(self.sdk.api.call_count, 1)

    @staticmethod
    def ranking_page(*ids, more=False, next_offset=0, selector=None, **continuation):
        view = {
            "cell_data": [{"video_data": [{"series_id": str(sid), "title": "测试系列"}]} for sid in ids],
            "has_more": more, "next_offset": next_offset,
        }
        if selector is not None:
            view["cell_selector"] = selector
        return {"code": 0, "data": {**continuation, "cell_view": view}}

    @staticmethod
    def rank_selector(selected, sub, *, gender=True, background=False):
        board = {
            "selector_item_id": sub, "show_name": "榜单",
            "panel_selector": {"inner_rows": [
                {"row_name": "综合", "type": "other", "items": [
                    {"selector_item_id": "", "show_name": "总榜"},
                    *([{"selector_item_id": "gender_female", "show_name": "女频"},
                       {"selector_item_id": "gender_male", "show_name": "男频"}] if gender else []),
                ]},
                {"row_name": "主题情节", "type": "theme_plot", "items": [
                    {"selector_item_id": "cate_739", "show_name": "逆袭"}]},
            ]},
        }
        if background:
            board["background_selector"] = {"inner_rows": [
                {"row_name": "综合", "type": "month", "items": [
                    {"selector_item_id": "date_all", "show_name": "总榜"}]},
                {"row_name": "11月", "type": "month", "items": [
                    {"selector_item_id": "date_202611", "show_name": "11月"}]},
            ]}
        return {"outer_row": {"type": "outer_row", "items": [{
            "selector_item_id": selected, "show_name": "分类",
            "sub_cell_selector": {"outer_row": {"items": [board]}},
        }]}}

    def test_series_ranking_route_loads_distinct_pages_until_the_upstream_end(self):
        page = self.ranking_page
        self.sdk.api = Mock(side_effect=[
            page(12345678, 23456789, more=True, next_offset=10,
                 session_id="fixture-server-session", rank_version=42),
            page(23456789, 34567890, 34567890, more=True, next_offset=20),
            page(12345678, 45678901, next_offset=30),
        ])
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            headers = {"Authorization": "Bearer " + "a" * 64}
            params = {"genre": "series", "board": "recommend"}
            ids, cursor = [], ""
            for expected, more in [(2, True), (1, True), (1, False)]:
                result = client.get("/catalog/rank", params={**params, "cursor": cursor}, headers=headers)
                self.assertEqual(result.status_code, 200)
                body = result.json()
                self.assertEqual(len(body["items"]), expected)
                self.assertEqual(body["hasMore"], more)
                self.assertEqual(bool(body["cursor"]), more)
                self.assertNotIn("warning", body)
                if more:
                    self.assertNotEqual(body["cursor"], cursor)
                cursor = body["cursor"]
                ids.extend(item["id"] for item in body["items"])
        self.assertEqual(ids, ["12345678", "23456789", "34567890", "45678901"])
        first, second, third = [call.kwargs["extra_query"] for call in self.sdk.api.call_args_list]
        self.assertEqual(second, {**first, "offset": "10", "session_id": "fixture-server-session", "rank_version": "42"})
        self.assertEqual(third, {**second, "offset": "20"})

    def test_series_ranking_limit_batches_50_and_preserves_page_overflow(self):
        page = self.ranking_page
        rows = [range(12345678 + offset, 12345678 + offset + 18) for offset in (0, 18, 36, 54)]
        self.sdk.api = Mock(side_effect=[
            page(*rows[0], more=True, next_offset=10),
            page(*rows[1], more=True, next_offset=20),
            page(*rows[2], more=True, next_offset=30),
            page(*rows[3], next_offset=40),
        ])
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            headers = {"Authorization": "Bearer " + "a" * 64}
            params = {"genre": "series", "board": "recommend", "limit": 50}
            first = client.get("/catalog/rank", params=params, headers=headers)
            self.assertEqual(first.status_code, 200)
            first_page = first.json()
            self.assertEqual(len(first_page["items"]), 50)
            self.assertTrue(first_page["hasMore"])
            self.assertTrue(first_page["cursor"])
            second = client.get("/catalog/rank", params={**params, "cursor": first_page["cursor"]}, headers=headers)
            self.assertEqual(second.status_code, 200)
            second_page = second.json()
            self.assertEqual(len(second_page["items"]), 22)
            self.assertFalse(second_page["hasMore"])
            ids = [item["id"] for item in first_page["items"] + second_page["items"]]
            self.assertEqual(ids, [str(value) for batch in rows for value in batch])
        self.assertEqual(self.sdk.api.call_count, 4)

    def test_ranking_limit_accepts_99_and_rejects_values_over_99(self):
        self.sdk.api = Mock(return_value=self.ranking_page(12345678, more=False))
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            headers = {"Authorization": "Bearer " + "a" * 64}
            accepted = client.get("/catalog/rank",
                                  params={"genre": "series", "board": "recommend", "limit": 99},
                                  headers=headers)
            rejected = client.get("/catalog/rank",
                                  params={"genre": "series", "board": "recommend", "limit": 100},
                                  headers=headers)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(rejected.status_code, 422)
        self.assertEqual(self.sdk.api.call_count, 1)

    def test_ranking_limit_99_aggregates_real_pages_and_preserves_overflow(self):
        page = self.ranking_page
        pages = []
        for index in range(6):
            start = 12345678 + index * 17
            pages.append(page(*(start + offset for offset in range(17)),
                              more=index < 5, next_offset=(index + 1) * 17))
        self.sdk.api = Mock(side_effect=pages)
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            headers = {"Authorization": "Bearer " + "a" * 64}
            params = {"genre": "series", "board": "recommend", "limit": 99}
            first = client.get("/catalog/rank", params=params, headers=headers)
            self.assertEqual(first.status_code, 200)
            first_body = first.json()
            self.assertEqual(len(first_body["items"]), 99)
            self.assertTrue(first_body["hasMore"])
            self.assertTrue(first_body["cursor"])
            second = client.get("/catalog/rank",
                                params={**params, "cursor": first_body["cursor"]}, headers=headers)
            self.assertEqual(second.status_code, 200)
            second_body = second.json()
            self.assertEqual(len(second_body["items"]), 3)
            self.assertFalse(second_body["hasMore"])
            self.assertEqual(second_body["cursor"], "")
            ids = [row["id"] for row in first_body["items"] + second_body["items"]]
            expected = [str(12345678 + index) for index in range(102)]
            self.assertEqual(ids, expected)
        self.assertEqual(self.sdk.api.call_count, 6)

    def test_ranking_limit_99_stops_at_the_real_end_of_a_short_board(self):
        page = self.ranking_page
        pages = []
        for index in range(5):
            start = 22345678 + index * 10
            pages.append(page(*(start + offset for offset in range(10)),
                              more=index < 4, next_offset=(index + 1) * 10))
        self.sdk.api = Mock(side_effect=pages)
        result = self.provider.rank("must_watch", "short_play", limit=99)
        self.assertEqual(len(result["items"]), 50)
        self.assertFalse(result["hasMore"])
        self.assertEqual(result["cursor"], "")
        self.assertEqual(self.sdk.api.call_count, 5)

    def test_series_ranking_continuation_survives_a_normal_reading_pause(self):
        self.sdk.api = Mock(side_effect=[self.ranking_page(12345678, more=True, next_offset=10),
                                          self.ranking_page(23456789, next_offset=20)])
        first = self.provider.rank("recommend", "series")
        self.assertTrue(first["cursor"])
        # A pause longer than the old 15-minute token lifetime must not turn a
        # valid next-page click into "ranking updated, refresh to continue".
        import provider as provider_module
        self.assertGreaterEqual(provider_module.PAGINATION_TTL_SECONDS, 3600)
        continued = self.provider.rank("recommend", "series", first["cursor"])
        self.assertEqual([row["id"] for row in continued["items"]], ["23456789"])
        self.assertFalse(continued["hasMore"])

    def test_series_ranking_route_rejects_cross_board_and_forged_cursors(self):
        self.sdk.api = Mock(return_value=self.ranking_page(12345678, more=True, next_offset=10))
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            headers = {"Authorization": "Bearer " + "a" * 64}
            params = {"genre": "series", "board": "recommend"}
            first = client.get("/catalog/rank", params=params, headers=headers)
            self.assertEqual(first.status_code, 200)
            cursor = first.json()["cursor"]
            self.assertTrue(cursor)
            for board, invalid in (("new", cursor), ("recommend", cursor + "tampered")):
                with self.subTest(board=board):
                    response = client.get("/catalog/rank",
                        params={**params, "board": board, "cursor": invalid}, headers=headers)
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["error"]["code"], "CURSOR_EXPIRED")
        self.sdk.api.assert_called_once()

    def test_series_ranking_failed_followup_can_retry_the_same_cursor(self):
        page = self.ranking_page
        self.sdk.api = Mock(side_effect=[
            page(12345678, more=True, next_offset=10, session_id="fixture-server-session", rank_version=42),
            RuntimeError("fixture upstream failure"), page(12345678, 23456789, next_offset=20),
        ])
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            headers = {"Authorization": "Bearer " + "a" * 64}
            params = {"genre": "series", "board": "recommend"}
            first = client.get("/catalog/rank", params=params, headers=headers)
            self.assertEqual(first.status_code, 200)
            cursor = first.json()["cursor"]
            self.assertTrue(cursor)
            continued = {**params, "cursor": cursor}
            failed = client.get("/catalog/rank", params=continued, headers=headers)
            self.assertEqual(failed.status_code, 502)
            self.assertEqual(failed.json()["error"]["code"], "UPSTREAM_UNAVAILABLE")
            retried = client.get("/catalog/rank", params=continued, headers=headers)
            self.assertEqual(retried.status_code, 200)
            self.assertEqual([entry["id"] for entry in retried.json()["items"]], ["23456789"])
            self.assertFalse(retried.json()["hasMore"])
        self.assertEqual(self.sdk.api.call_args_list[1], self.sdk.api.call_args_list[2])

    def test_series_ranking_refresh_replaces_first_page_and_creates_a_new_session(self):
        page = self.ranking_page
        self.sdk.api = Mock(side_effect=[
            page(12345678, more=True, next_offset=10, session_id="fixture-old-session", rank_version=42),
            page(23456789, more=True, next_offset=10, session_id="fixture-new-session", rank_version=43),
            page(34567890, next_offset=20),
        ])
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            headers = {"Authorization": "Bearer " + "a" * 64}
            params = {"genre": "series", "board": "recommend"}
            first = client.get("/catalog/rank", params=params, headers=headers).json()
            repeat = client.get("/catalog/rank", params=params, headers=headers).json()
            self.assertEqual(repeat["items"], first["items"])
            self.assertEqual(repeat["cursor"], first["cursor"])
            self.assertTrue(repeat["cached"])
            fresh = client.get("/catalog/rank", params={**params, "refresh": "true"}, headers=headers).json()
            self.assertEqual([item["id"] for item in fresh["items"]], ["23456789"])
            self.assertNotEqual(first["cursor"], fresh["cursor"])
            after = client.get("/catalog/rank", params=params, headers=headers).json()
            self.assertEqual(after["items"], fresh["items"])
            self.assertEqual(after["cursor"], fresh["cursor"])
            self.assertTrue(after["cached"])
            continued = client.get("/catalog/rank", params={**params, "cursor": fresh["cursor"]}, headers=headers)
            self.assertEqual(continued.status_code, 200)
        old, new, continued = [call.kwargs["extra_query"] for call in self.sdk.api.call_args_list]
        self.assertNotEqual(old["session_uuid"], new["session_uuid"])
        for name in ("session_id", "rank_version", "offset"):
            self.assertNotIn(name, new)
        self.assertEqual(continued, {**new, "offset": "10", "session_id": "fixture-new-session", "rank_version": "43"})

    def test_series_ranking_skips_at_most_three_pages_without_new_works(self):
        page = self.ranking_page
        self.sdk.api = Mock(side_effect=[
            page(12345678, more=True, next_offset=10),
            page("invalid", more=True, next_offset=20),
            page(12345678, more=True, next_offset=30),
            page(12345678, more=True, next_offset=40),
        ])
        first = self.provider.rank("recommend", "series")
        result = self.provider.rank("recommend", "series", first["cursor"])
        self.assertEqual(result["items"], [])
        self.assertFalse(result["hasMore"])
        self.assertEqual(result["cursor"], "")
        self.assertIn("已保留片单", result["warning"])
        self.assertEqual([call.kwargs["extra_query"].get("offset") for call in self.sdk.api.call_args_list],
                         [None, "10", "20", "30"])

    def test_non_series_rank_routes_use_official_ranking_cell_and_refresh(self):
        self.sdk.api = Mock(return_value=self.ranking_page(23456789))
        self.sdk.browse = Mock()
        self.sdk.rank = Mock()
        expected = {
            "short_play": ("human", "human_new_rank"),
            "ai_series": ("ai_playlet", "ai_playlet_new_rank"),
            "comic_series": ("comic_series_rank", "comic_series_new_rank"),
        }
        with TestClient(create_app(self.provider, "a" * 64)) as client:
            headers = {"Authorization": "Bearer " + "a" * 64}
            for genre, (selected, sub) in expected.items():
                with self.subTest(genre=genre):
                    params = {"genre": genre, "board": "new"}
                    first = client.get("/catalog/rank", params=params, headers=headers)
                    self.assertEqual(first.status_code, 200)
                    body = first.json()
                    self.assertEqual(body["items"][0]["id"], "23456789")
                    self.assertFalse(body["hasMore"])
                    self.assertEqual(body["cursor"], "")
                    repeat = client.get("/catalog/rank", params=params, headers=headers).json()
                    self.assertEqual(repeat["items"], body["items"])
                    self.assertEqual(repeat["cursor"], body["cursor"])
                    self.assertTrue(repeat["cached"])
                    before = self.sdk.api.call_count
                    refreshed = client.get("/catalog/rank", params={**params, "refresh": "true"}, headers=headers)
                    self.assertEqual(refreshed.status_code, 200)
                    self.assertEqual(self.sdk.api.call_count, before + 1)
                    queries = [call.kwargs["extra_query"] for call in self.sdk.api.call_args_list
                               if call.kwargs["extra_query"]["selected_items"] == selected]
                    self.assertEqual(queries[0]["sub_selected_items"], sub)
                    self.assertNotEqual(queries[0]["session_uuid"], queries[-1]["session_uuid"])
        self.sdk.browse.assert_not_called()
        self.sdk.rank.assert_not_called()

    def test_rank_panel_background_and_gender_stay_in_cursor_scope_and_cache(self):
        page = self.ranking_page
        self.sdk.api = Mock(side_effect=[
            page(12345678, 23456789, more=True, next_offset=10, session_id="s-1", rank_version=1),
            page(34567890, next_offset=20),
            page(45678901),
            page(56789012),
        ])
        first = self.provider.rank("hot", "short_play", gender="1", panel="cate_739",
                                   background="date_all/date_202611")
        self.assertTrue(first["cursor"])
        initial = self.sdk.api.call_args_list[0].kwargs["extra_query"]
        self.assertEqual(initial["panel_selected_items"], "cate_739")
        self.assertEqual(initial["background_selected_items"], "date_all/date_202611")
        second = self.provider.rank("hot", "short_play", first["cursor"], gender="1",
                                    panel="cate_739", background="date_all/date_202611")
        self.assertEqual([row["id"] for row in second["items"]], ["34567890"])
        continued = self.sdk.api.call_args_list[1].kwargs["extra_query"]
        self.assertEqual(continued, {
            **initial, "offset": "10", "session_id": "s-1", "rank_version": "1",
        })
        with self.assertRaises(ProviderError) as error:
            self.provider.rank("hot", "short_play", first["cursor"], gender="1",
                               panel="cate_652", background="date_all/date_202611")
        self.assertEqual(error.exception.code, "CURSOR_EXPIRED")
        self.provider.rank("hot", "short_play", gender="1",
                           panel="gender_female,cate_739")
        explicit = self.sdk.api.call_args_list[2].kwargs["extra_query"]
        self.assertEqual(explicit["panel_selected_items"], "gender_female,cate_739")
        self.provider.rank("hot", "short_play", gender="0",
                           panel="gender_female,cate_739")
        self.assertEqual(self.sdk.api.call_count, 4)
        self.assertEqual(self.sdk.api.call_args_list[3].kwargs["extra_query"]["panel_selected_items"],
                         "gender_female,cate_739")
        calls = self.sdk.api.call_count
        for invalid in ("bad panel", "cate_739,,cate_652", "x" * 513):
            with self.subTest(invalid=invalid[:12]):
                with self.assertRaises(ProviderError):
                    self.provider.rank("hot", "short_play", panel=invalid)
        self.assertEqual(self.sdk.api.call_count, calls)

    def test_rank_response_exposes_real_panel_and_background_selector_groups(self):
        selector = self.rank_selector("human", "human_hot_play", background=True)
        self.sdk.api = Mock(return_value=self.ranking_page(12345678, selector=selector))
        result = self.provider.rank("hot", "short_play", panel="cate_739")
        self.assertEqual(result["filters"], {"groups": [
            {"type": "other", "name": "综合", "items": [
                {"id": "", "name": "总榜"},
                {"id": "gender_female", "name": "女频"},
                {"id": "gender_male", "name": "男频"}]},
            {"type": "theme_plot", "name": "主题情节",
             "items": [{"id": "cate_739", "name": "逆袭"}]},
            {"type": "rank_background", "name": "综合",
             "items": [{"id": "date_all", "name": "总榜"}]},
            {"type": "rank_background", "name": "11月",
             "items": [{"id": "date_202611", "name": "11月"}]},
        ]})

    def test_rank_merges_gender_preference_with_non_gender_panel_and_keeps_cursor_scope(self):
        selector = self.rank_selector("human", "human_hot_play")
        page = self.ranking_page
        self.sdk.api = Mock(side_effect=[
            page(11111111, more=True, next_offset=10, selector=selector),
            page(12345678, more=True, next_offset=10, session_id="s-1", rank_version=1,
                 selector=selector),
            page(23456789, next_offset=20, selector=selector),
        ])
        first = self.provider.rank("hot", "short_play", gender="1", panel="cate_739", limit=1)
        self.assertEqual([row["id"] for row in first["items"]], ["12345678"])
        self.assertTrue(first["cursor"])
        queries = [call.kwargs["extra_query"] for call in self.sdk.api.call_args_list]
        self.assertEqual(queries[0]["panel_selected_items"], "cate_739")
        self.assertEqual(queries[1]["panel_selected_items"], "cate_739,gender_male")
        second = self.provider.rank("hot", "short_play", first["cursor"], gender="1",
                                    panel="cate_739", limit=1)
        self.assertEqual([row["id"] for row in second["items"]], ["23456789"])
        continued = self.sdk.api.call_args_list[2].kwargs["extra_query"]
        self.assertEqual(continued, {
            **queries[1], "offset": "10", "session_id": "s-1", "rank_version": "1",
        })
        self.assertEqual(self.sdk.api.call_count, 3)

    def test_gender_preference_is_not_injected_when_selector_has_no_gender_option(self):
        selector = self.rank_selector("ai_playlet", "ai_playlet_hot_sc", gender=False)
        self.sdk.api = Mock(return_value=self.ranking_page(12345678, selector=selector))
        result = self.provider.rank("recommend", "ai_series", gender="1")
        self.assertEqual(result["items"][0]["id"], "12345678")
        self.assertNotIn("panel_selected_items", self.sdk.api.call_args.kwargs["extra_query"])
        self.assertEqual(self.sdk.api.call_count, 1)

    def test_rank_metadata_and_detail_metadata_keep_only_real_values(self):
        model = normalize_series({
            "series_id": "12345678", "title": "数据校验",
            "sub_title_list": [{"content": "都市"}, {"content": "李知白", "data_type": 23}],
            "rec_text_item": {"RecommendText": "4373万热度"},
            "secondary_info_list": [
                {"content": "评分8.6", "rec_type": 21},
                {"content": "387.2万点赞", "rec_type": 0},
                {"content": "61.3万收藏", "rec_type": 5},
            ],
            "play_cnt": 43800000, "copyright": "点燃剧场",
        })
        self.assertEqual(model["score"], "8.6")
        self.assertEqual(model["heatText"], "4373万热度")
        self.assertEqual(model["likeText"], "387.2万点赞")
        self.assertEqual(model["favoriteText"], "61.3万收藏")
        self.assertEqual(model["playCount"], 43800000)
        self.assertEqual(model["copyright"], "点燃剧场")
        self.assertEqual(model["tags"], ["都市"])
        self.assertEqual(model["actors"], ["李知白"])
        self.assertEqual(model["cast"], [{"name": "李知白"}])

        meta = {
            "series_id": "12345678", "title": "数据校验", "episode_cnt": 2, "status": "完结",
            "play_cnt": 43800000, "followed_cnt": 613000, "digg_cnt": 3870000,
            "hot_score": 995, "copyright": "点燃剧场", "category": ["都市", "校园"],
            "sub_title_list": [{"content": "都市"}],
            "celebrities": [
                {"nickname": "方洛", "role_name": "角色方洛", "role_type": 0,
                 "avatar": "https://example.invalid/a.jpg"},
                {"nickname": "楚涵雅", "role_name": "角色楚涵雅", "celebrity_type": 2},
                {"nickname": "点燃剧场", "role_name": "出品方"},
            ],
        }
        rows = [
            {"index": 1, "vid": "23456789", "title": "第一集", "duration": 60, "comment_count": 300},
            {"index": 2, "vid": "23456790", "title": "第二集", "duration": 60, "comment_count": 398},
        ]
        self.sdk.get_episodes.return_value = (meta, rows)
        detail = self.provider.detail("12345678")["series"]
        self.assertEqual(detail["playCount"], 43800000)
        self.assertEqual(detail["followCount"], 613000)
        self.assertEqual(detail["diggCount"], 3870000)
        self.assertEqual(detail["hotScore"], 995)
        self.assertEqual(detail["copyright"], "点燃剧场")
        self.assertEqual(detail["producer"], "点燃剧场")
        self.assertEqual([entry["name"] for entry in detail["cast"]],
                         ["方洛", "楚涵雅", "点燃剧场"])
        self.assertEqual(detail["cast"][0]["kind"], "主演")
        self.assertEqual(detail["cast"][0]["role"], "角色方洛")
        self.assertEqual(detail["cast"][0]["avatar"], "https://example.invalid/a.jpg")
        self.assertNotIn("commentCount", detail)

        self.sdk.get_episodes.return_value = (
            {**meta, "series_id": "87654321", "book_comment_count": 698}, rows)
        explicit = self.provider.detail("87654321")["series"]
        self.assertEqual(explicit["commentCount"], 698)

    def test_detail_enrichment_merges_public_stats_and_main_creators(self):
        meta = {
            "series_id": "12345678", "title": "数据校验", "episode_cnt": 1, "status": "完结",
            "category": ["都市"], "online_time": 1797206400,
        }
        rows = [{"index": 1, "vid": "23456789", "title": "第一集", "duration": 60}]
        self.sdk.get_episodes.return_value = (meta, rows)
        self.sdk.book_stats = Mock(return_value={
            "score": "8.2", "scoreCount": 123, "commentCount": 122})
        self.sdk.main_creators = Mock(return_value={
            "cast": [
                {"name": "李知白", "kind": "主演", "role": "厨神", "avatar": "https://example.invalid/a.jpg"},
                {"name": "林清鸢", "kind": "配角"},
                {"name": "九州短剧官方", "kind": "出品方"},
            ],
            "producer": "九州短剧官方",
        })
        detail = self.provider.detail("12345678")["series"]
        self.assertEqual(detail["score"], "8.2")
        self.assertEqual(detail["scoreCount"], 123)
        self.assertEqual(detail["commentCount"], 122)
        self.assertEqual(detail["producer"], "九州短剧官方")
        self.assertEqual(detail["actors"], ["李知白", "林清鸢", "九州短剧官方"])
        self.assertEqual(detail["cast"][0], {
            "name": "李知白", "kind": "主演", "role": "厨神",
            "avatar": "https://example.invalid/a.jpg",
        })
        self.assertEqual(detail["premiere"], "2026-12-14")
        self.provider.detail("12345678")
        self.sdk.book_stats.assert_called_once_with("12345678")
        self.sdk.main_creators.assert_called_once_with("12345678")

    def test_detail_enrichment_failure_and_timeout_degrade_without_breaking_detail(self):
        from unittest.mock import patch
        meta = {"series_id": "12345678", "title": "降级", "episode_cnt": 1}
        rows = [{"index": 1, "vid": "23456789", "title": "第一集", "duration": 60}]
        self.sdk.get_episodes.return_value = (meta, rows)
        self.sdk.book_stats = Mock(side_effect=RuntimeError("stats unavailable"))
        self.sdk.main_creators = Mock(return_value={
            "cast": [{"name": "主演甲", "kind": "主演"}], "producer": "出品甲"})
        detail = self.provider.detail("12345678")["series"]
        self.assertEqual(detail["title"], "降级")
        self.assertNotIn("scoreCount", detail)
        self.assertNotIn("commentCount", detail)
        self.assertEqual(detail["cast"], [{"name": "主演甲", "kind": "主演"}])
        self.assertEqual(detail["producer"], "出品甲")

        self.sdk.get_episodes.return_value = (
            {**meta, "series_id": "23456789"}, rows)
        def slow(_sid):
            time.sleep(0.25)
            return {"score": "9.0", "scoreCount": 10}
        self.sdk.book_stats = Mock(side_effect=slow)
        self.sdk.main_creators = Mock(return_value={})
        with patch("provider.DETAIL_ENRICH_TIMEOUT", 0.05):
            started = time.monotonic()
            timed = self.provider.detail("23456789")["series"]
            elapsed = time.monotonic() - started
        self.assertEqual(timed["title"], "降级")
        self.assertLess(elapsed, 0.8)
        self.assertEqual(timed["score"], "")
        self.assertNotIn("scoreCount", timed)

    def test_browse_filters_are_normalized_for_renderer(self):
        result = self.provider.browse("short_play")
        self.assertEqual(result["filters"]["themes"], ["剧情"])
        self.assertEqual(result["filters"]["themeOptions"], [{"id": "cate_plot", "name": "剧情"}])

    def test_browse_carries_real_hot_value_and_counts_to_cards(self):
        self.sdk.browse_page = Mock(return_value={
            "items": [{"series_id": "12345678", "title": "片库测试", "score": "8.1",
                       "play_cnt": 39717586, "category": ["爱情"],
                       "sub_title_list": [
                           {"content": "第1季", "data_type": 0},
                           {"content": "6667万", "data_type": 27},
                           {"content": "爱情", "data_type": 3},
                       ]}],
            "offset": 18, "shown": ["12345678"], "hasMore": False})
        item = self.provider.browse("short_play")["items"][0]
        self.assertEqual(item["heatText"], "6667万热度")
        self.assertEqual(item["playCount"], 39717586)
        self.assertEqual(item["tags"], ["爱情"])

    def test_rank_response_and_cursor_survive_provider_restart(self):
        page = self.ranking_page
        self.sdk.api = Mock(side_effect=[
            page(*(12345678 + offset for offset in range(10)), more=True, next_offset=10,
                 session_id="s-1", rank_version=1),
            page(34567890, 45678901, next_offset=20),
        ])
        first = self.provider.rank("recommend", "series", limit=10)
        self.assertTrue(first["cursor"])
        self.assertEqual(len(first["items"]), 10)
        self.provider.close()
        restarted = Provider(self.work, self.sdk, self.account)
        self.addCleanup(restarted.close)
        again = restarted.rank("recommend", "series", limit=10)
        self.assertTrue(again["cached"])
        self.assertTrue(again["resumable"])
        self.assertEqual([item["id"] for item in again["items"]], [item["id"] for item in first["items"]])
        self.assertEqual(again["cursor"], first["cursor"])
        self.assertEqual(self.sdk.api.call_count, 1)
        continued = restarted.rank("recommend", "series", cursor=again["cursor"], limit=27)
        self.assertEqual([item["id"] for item in continued["items"]], ["34567890", "45678901"])
        self.assertFalse(continued["hasMore"])
        self.assertEqual(self.sdk.api.call_count, 2)

    def test_browse_response_survives_provider_restart_and_resumes(self):
        self.sdk.browse_page = Mock(side_effect=[
            {"items": [{"series_id": "12345678", "title": "第一页"}],
             "offset": 18, "shown": ["12345678"], "hasMore": True},
            {"items": [{"series_id": "23456789", "title": "第二页"}],
             "offset": 36, "shown": ["12345678", "23456789"], "hasMore": False},
        ])
        first = self.provider.browse("short_play")
        self.assertTrue(first["cursor"])
        self.provider.close()
        restarted = Provider(self.work, self.sdk, self.account)
        self.addCleanup(restarted.close)
        again = restarted.browse("short_play")
        self.assertTrue(again["cached"])
        self.assertTrue(again["resumable"])
        self.assertEqual(again["items"][0]["title"], "第一页")
        self.assertEqual(again["cursor"], first["cursor"])
        self.assertEqual(self.sdk.browse_page.call_count, 1)
        second = restarted.browse("short_play", cursor=again["cursor"])
        self.assertEqual(second["items"][0]["title"], "第二页")
        self.assertFalse(second["hasMore"])
        self.assertEqual(self.sdk.browse_page.call_count, 2)

    def test_upcoming_detail_without_episodes_keeps_metadata_and_disables_playback(self):
        self.sdk.get_episodes.return_value = (
            {"series_id": "12345678", "title": "预约新剧", "intro": "即将上线",
             "episode_cnt": 0, "category": ["都市"]}, [])
        self.sdk.book_stats = Mock(return_value={"score": "8.5", "scoreCount": 12})
        self.sdk.main_creators = Mock(return_value={
            "cast": [{"name": "主演甲", "kind": "主演"}], "producer": "出品甲"})
        detail = self.provider.detail("12345678")
        self.assertEqual(detail["series"]["title"], "预约新剧")
        self.assertEqual(detail["series"]["scoreCount"], 12)
        self.assertEqual(detail["series"]["producer"], "出品甲")
        self.assertEqual(detail["episodes"], [])

    def test_unknown_empty_detail_still_reports_not_found(self):
        self.sdk.get_episodes.return_value = (
            {"series_id": "12345678", "title": "12345678", "episode_cnt": 0}, [])
        self.sdk.book_stats = Mock(return_value={})
        self.sdk.main_creators = Mock(return_value={})
        with self.assertRaises(ProviderError) as caught:
            self.provider.detail("12345678")
        self.assertEqual(caught.exception.code, "SERIES_NOT_FOUND")

    def test_invalid_query_does_not_touch_sdk(self):
        with self.assertRaises(ProviderError):
            self.provider.search("\n")
        self.sdk.search.assert_not_called()

    def test_upstream_error_never_exposes_secret_text(self):
        self.sdk.search.side_effect = RuntimeError("token=very-private-fixture-value")
        with self.assertRaises(ProviderError) as error:
            self.provider.search("测试")
        self.assertNotIn("very-private", error.exception.message)

    def test_backfill_does_not_write_cloud_history(self):
        result = self.provider.progress({"series": {"id": "12345678"}, "episode": 1, "intent": "backfill", "expectedUid": "synthetic-user"})
        self.assertTrue(result["skipped"])
        self.account._call.assert_not_called()

    def test_playback_action_writes_and_duplicate_is_coalesced(self):
        progress = {"series": {"id": "12345678", "title": "测试"}, "episode": 2, "position": 10, "duration": 60, "intent": "active", "expectedUid": "synthetic-user"}
        self.assertTrue(self.provider.progress(progress)["synced"])
        self.assertTrue(self.provider.progress(progress)["skipped"])
        self.assertEqual(self.account._call.call_count, 2)
        history_call, playback_call = self.account._call.call_args_list
        self.assertEqual(history_call.args[1], "/reading/bookapi/read_history/update/v")
        self.assertEqual(playback_call.args[1], "/reading/bookapi/read_progress/upload/v")
        body = history_call.kwargs["body"]["update_datas"][0]
        self.assertEqual(body["vid_index"], 2)
        self.assertEqual(body["current_play_position"], 10000)
        playback = playback_call.kwargs["body"]
        self.assertEqual(playback["write_mode"], 1)
        self.assertEqual(playback["books"][0], {"book_id": "12345678", "book_type": 2, "item_id": "23456790",
                         "vid_index": 2, "read_timestamp_ms": body["read_timestamp_ms"], "current_play_time": 10000,
                         "player_cumulative_total_duration": 10000})
        self.assertEqual(history_call.kwargs["session"], playback_call.kwargs["session"])

    def test_account_change_cancels_progress_before_write(self):
        self.account._account_changed.return_value = True
        with self.assertRaises(ProviderError) as error:
            self.provider.progress({"series": {"id": "12345678"}, "episode": 1, "expectedUid": "synthetic-user"})
        self.assertEqual(error.exception.code, "ACCOUNT_CHANGED")
        self.account._call.assert_not_called()

    def test_wrong_expected_uid_does_not_write_to_current_account(self):
        with self.assertRaises(ProviderError) as error:
            self.provider.progress({"series": {"id": "12345678"}, "episode": 1, "expectedUid": "previous-user"})
        self.assertEqual(error.exception.status, 409)
        self.account._call.assert_not_called()
        with self.assertRaises(ProviderError):
            self.provider.favorite("12345678", True, "previous-user")
        self.account.set_favorite.assert_not_called()

    def test_invalid_progress_data_never_reaches_cloud_write(self):
        for values in ({"series": []}, {"series": {"id": "12345678"}, "episode": "invalid"},
                       {"series": {"id": "12345678"}, "episode": 1, "position": float("nan")}):
            with self.assertRaises(ProviderError) as error:
                self.provider.progress({**values, "expectedUid": "synthetic-user"})
            self.assertEqual(error.exception.status, 400)
        self.account._call.assert_not_called()

    def test_mfa_login_exposes_only_instructions_not_credentials(self):
        challenge = self.provider.login("13800000000", "123456")
        self.assertTrue(challenge["mfaRequired"])
        self.assertEqual(challenge["directions"][0]["recipient"], "10690000")
        self.assertNotIn("synthetic-cookie-fixture", str(challenge))
        self.assertNotIn("smsCodeKey", challenge)
        self.assertNotIn("encryptUid", challenge)
        self.account._call.assert_not_called()

    def test_mfa_send_never_falsely_claims_sim_sms_sent(self):
        challenge = self.provider.login("13800000000", "123456")
        response = self.provider.mfa_send("13800000000", "123456", challenge["challengeId"])
        self.assertFalse(response["sent"])
        self.assertTrue(response["requiresManualSms"])
        self.assertEqual(response["directions"], challenge["directions"])
        self.account.send_code.assert_not_called()
        self.account.verify_mfa.assert_not_called()

    def test_mfa_verify_pending_is_retryable_and_preserves_challenge(self):
        challenge = self.provider.login("13800000000", "123456")
        response = self.provider.mfa_verify("13800000000", "123456", challenge["challengeId"])
        self.assertTrue(response["pending"])
        self.assertEqual(response["challengeId"], challenge["challengeId"])
        self.assertIn("尚未确认", response["message"])
        self.account.verify_mfa.assert_called_once_with("13800000000", "123456")

    def test_mfa_verify_success_returns_session(self):
        challenge = self.provider.login("13800000000", "123456")
        self.account.verify_mfa.return_value = {"ok": True, "replayed": True}
        response = self.provider.mfa_verify("13800000000", "123456", challenge["challengeId"])
        self.assertTrue(response["loggedIn"])
        self.assertNotIn("mfaRequired", response)

    def test_mfa_wrong_phone_challenge_or_account_never_reaches_sdk_verify(self):
        challenge = self.provider.login("13800000000", "123456")
        for mobile, challenge_id in (("13900000000", challenge["challengeId"]), ("13800000000", "old-challenge")):
            with self.assertRaises(ProviderError) as error:
                self.provider.mfa_verify(mobile, "123456", challenge_id)
            self.assertEqual(error.exception.status, 409)
        self.account._session_identity.return_value = "new-account-identity"
        with self.assertRaises(ProviderError):
            self.provider.mfa_verify("13800000000", "123456", challenge["challengeId"])
        self.account.verify_mfa.assert_not_called()

    def test_mfa_expired_context_never_sends_or_verifies(self):
        challenge = self.provider.login("13800000000", "123456")
        self.mfa_context["at"] = time.time() - 901
        with self.assertRaises(ProviderError) as error:
            self.provider.mfa_send("13800000000", "123456", challenge["challengeId"])
        self.assertEqual(error.exception.code, "MFA_EXPIRED")
        self.account.send_code.assert_not_called()
        self.account.verify_mfa.assert_not_called()

    def test_replay_keeps_original_watch_time_and_ignores_newer_cloud(self):
        watched_at = 1790000000.25
        payload = {"series": {"id": "12345678"}, "episode": 1, "position": 5, "duration": 60,
                   "intent": "replay", "watchedAt": watched_at, "expectedUid": "synthetic-user"}
        self.account.remote_progress.return_value = {"ok": True, "episode": 2, "updatedAt": 1790000001250}
        result = self.provider.progress(payload)
        self.assertTrue(result["skipped"])
        self.account._call.assert_not_called()
        self.account.remote_progress.return_value = {"ok": True, "episode": 1, "updatedAt": 1789999999250, "position": 0}
        self.assertTrue(self.provider.progress(payload)["synced"])
        item = next(call.kwargs["body"]["update_datas"][0] for call in self.account._call.call_args_list
                    if call.args[1] == "/reading/bookapi/read_history/update/v")
        self.assertEqual(item["read_timestamp_ms"], 1790000000250)

    def test_live_fractional_position_is_sent_in_milliseconds_through_provider(self):
        payload = {"series": {"id": "12345678", "title": "测试"}, "episode": 2, "position": 27.25,
                   "duration": 60.5, "watchedAt": 1790000000.25, "intent": "active", "expectedUid": "synthetic-user"}
        self.assertTrue(self.provider.progress(payload)["synced"])
        item = self.account._call.call_args_list[0].kwargs["body"]["update_datas"][0]
        self.assertEqual(item["current_play_position"], 27250)
        self.assertEqual(item["duration"], 60500)
        self.assertEqual(item["read_timestamp_ms"], 1790000000250)

    def test_replay_compares_mobile_milliseconds_to_desktop_seconds(self):
        payload = {"series": {"id": "12345678"}, "episode": 1, "position": 27.25, "duration": 60.5,
                   "watchedAt": 1790000000.25, "intent": "replay", "expectedUid": "synthetic-user"}
        # Same episode but a newer phone time must prevent an old desktop retry.
        self.account.remote_progress.return_value = {"ok": True, "episode": 1, "updatedAt": 1790000001250, "position": 20000}
        self.assertTrue(self.provider.progress(payload)["skipped"])
        self.account._call.assert_not_called()
        # Same timestamp, further phone position also wins after unit conversion.
        self.account.remote_progress.return_value = {"ok": True, "episode": 1, "updatedAt": 1790000000250, "position": 30000}
        self.assertTrue(self.provider.progress(payload)["skipped"])
        self.account._call.assert_not_called()
        # Earlier timestamp and position permit the preserved desktop retry.
        self.account.remote_progress.return_value = {"ok": True, "episode": 1, "updatedAt": 1789999999250, "position": 20000}
        self.assertTrue(self.provider.progress(payload)["synced"])
        item = next(call.kwargs["body"]["update_datas"][0] for call in self.account._call.call_args_list
                    if call.args[1] == "/reading/bookapi/read_history/update/v")
        self.assertEqual(item["current_play_position"], 27250)

    def test_replay_cloud_read_failure_never_writes(self):
        self.account.remote_progress.return_value = {"ok": False, "reason": "read_failed"}
        with self.assertRaises(ProviderError) as error:
            self.provider.progress({"series": {"id": "12345678"}, "episode": 1, "intent": "replay",
                                    "watchedAt": 100000, "expectedUid": "synthetic-user"})
        self.assertEqual(error.exception.code, "CLOUD_READ_FAILED")
        self.account._call.assert_not_called()

    def test_failed_history_write_never_uploads_resume_or_acknowledges(self):
        self.account._call.return_value = {"code": 1}
        with self.assertRaises(ProviderError) as error:
            self.provider.progress({"series": {"id": "12345678"}, "episode": 2,
                                    "position": 10, "expectedUid": "synthetic-user"})
        self.assertEqual(error.exception.code, "SYNC_FAILED")
        self.assertEqual(self.account._call.call_count, 1)
        self.assertEqual(self.provider._last_progress, {})

    def test_partial_dual_write_replay_repairs_resume_with_original_action(self):
        watched_at = 1790000000.25
        payload = {"series": {"id": "12345678"}, "episode": 2, "position": 27.25, "duration": 60.5,
                   "watchedAt": watched_at, "intent": "active", "expectedUid": "synthetic-user"}
        uploads = []

        def upstream(method, path, **kwargs):
            if path.endswith("read_history/update/v"):
                item = kwargs["body"]["update_datas"][0]
                # A server rounds the same action up by one millisecond.
                self.account.remote_progress.return_value = {"ok": True, "episode": 2, "position": 27250,
                                                             "updatedAt": item["read_timestamp_ms"] + 1}
                return {"code": 0, "data": {}}
            if path.endswith("read_progress/get/v"):
                return {"code": 0, "video_data": [{"series_id": "12345678", "vid": "23456789", "vid_index": 1,
                        "last_watch_time": 1789999999250, "current_play_time": 5000}]}
            if path.endswith("read_progress/upload/v"):
                uploads.append(kwargs["body"])
                return {"code": 1 if len(uploads) == 1 else 0}
            raise AssertionError(path)

        self.account._call.side_effect = upstream
        with self.assertRaises(ProviderError) as error:
            self.provider.progress(payload)
        self.assertEqual(error.exception.code, "SYNC_FAILED")
        self.assertEqual(self.provider._last_progress, {})
        self.assertTrue(self.provider.progress({**payload, "intent": "replay"})["synced"])
        self.assertEqual(len(uploads), 2)
        self.assertEqual(uploads[0], uploads[1])
        self.assertEqual(uploads[1]["books"][0]["read_timestamp_ms"], 1790000000250)
        self.assertEqual([call.args[1] for call in self.account._call.call_args_list], [
            "/reading/bookapi/read_history/update/v", "/reading/bookapi/read_progress/upload/v",
            "/reading/bookapi/read_progress/get/v", "/reading/bookapi/read_history/update/v",
            "/reading/bookapi/read_progress/upload/v"])

    def test_account_change_between_writes_cancels_resume_and_ack(self):
        def history_write(*args, **kwargs):
            self.account._account_changed.return_value = True
            return {"code": 0, "data": {}}
        self.account._call.side_effect = history_write
        with self.assertRaises(ProviderError) as error:
            self.provider.progress({"series": {"id": "12345678"}, "episode": 2, "position": 10,
                                    "expectedUid": "synthetic-user"})
        self.assertEqual(error.exception.code, "ACCOUNT_CHANGED")
        self.assertEqual(self.account._call.call_count, 1)
        self.assertEqual(self.provider._last_progress, {})

    def test_uid_is_revalidated_before_second_progress_write(self):
        def history_write(*args, **kwargs):
            self.account.public_session.return_value = {"loggedIn": True, "uid": "another-user"}
            return {"code": 0, "data": {}}
        self.account._call.side_effect = history_write
        with self.assertRaises(ProviderError) as error:
            self.provider.progress({"series": {"id": "12345678"}, "episode": 2, "position": 10,
                                    "expectedUid": "synthetic-user"})
        self.assertEqual(error.exception.code, "ACCOUNT_CHANGED")
        self.assertEqual(self.account._call.call_count, 1)
        self.assertEqual(self.provider._last_progress, {})

    def test_account_change_after_resume_write_does_not_acknowledge_stale_session(self):
        def write(*args, **kwargs):
            if args[1].endswith("read_progress/upload/v"):
                self.account._account_changed.return_value = True
            return {"code": 0, "data": {}}
        self.account._call.side_effect = write
        with self.assertRaises(ProviderError) as error:
            self.provider.progress({"series": {"id": "12345678"}, "episode": 2, "position": 10,
                                    "expectedUid": "synthetic-user"})
        self.assertEqual(error.exception.code, "ACCOUNT_CHANGED")
        self.assertEqual(self.account._call.call_count, 2)
        self.assertEqual(self.provider._last_progress, {})

    def test_resume_write_throttle_preserves_retry_without_duplicate_coalescing(self):
        self.account._call.side_effect = [{"code": 0, "data": {}}, {"code": 100}]
        payload = {"series": {"id": "12345678"}, "episode": 2, "position": 10, "expectedUid": "synthetic-user"}
        for _ in range(2):
            with self.assertRaises(ProviderError) as error:
                self.provider.progress(payload)
            self.assertEqual(error.exception.code, "SYNC_COOLDOWN")
        self.assertEqual(self.account._call.call_count, 2)
        self.assertEqual(self.provider._last_progress, {})

    def test_newer_independent_resume_prevents_replay_even_when_history_is_older(self):
        self.account.remote_progress.return_value = {"ok": True, "episode": 1, "position": 1000,
                                                     "updatedAt": 1789999999250}
        self.account._call.return_value = {"code": 0, "video_data": [
            {"series_id": "12345678", "vid": "23456789", "vid_index": 1,
             "last_watch_time": 1790000001250, "current_play_time": 1000}]}
        result = self.provider.progress({"series": {"id": "12345678"}, "episode": 2, "position": 27.25,
                        "watchedAt": 1790000000.25, "intent": "replay", "expectedUid": "synthetic-user"})
        self.assertTrue(result["skipped"])
        self.account._call.assert_called_once_with("POST", "/reading/bookapi/read_progress/get/v",
            body={"book_ids": {"2": [12345678]}}, session={"uid": "synthetic-user", "token": "synthetic-only"})

    def test_replay_same_resume_time_with_changed_video_or_further_position_is_preserved(self):
        payload = {"series": {"id": "12345678"}, "episode": 2, "position": 27.25,
                   "watchedAt": 1790000000.25, "intent": "replay", "expectedUid": "synthetic-user"}
        for vid, position in (("34567890", 1000), ("23456790", 30000)):
            self.account._call.return_value = {"code": 0, "video_data": [{"series_id": "12345678",
                "vid": vid, "vid_index": 2, "last_watch_time": 1790000000250, "current_play_time": position}]}
            self.assertTrue(self.provider.progress(payload)["skipped"])
        self.assertEqual(self.account._call.call_count, 2)
        self.assertTrue(all(call.args[1].endswith("read_progress/get/v") for call in self.account._call.call_args_list))

    def test_replay_uses_viewing_time_instead_of_larger_old_episode(self):
        self.account.remote_progress.return_value = {"ok": True, "episode": 2, "position": 59000,
                                                     "updatedAt": 1789999999250}
        self.account._call.side_effect = [{"code": 0, "video_data": [{"series_id": "12345678", "vid": "23456790",
            "vid_index": 2, "last_watch_time": 1789999999250, "current_play_time": 59000}]}, {"code": 0}, {"code": 0}]
        result = self.provider.progress({"series": {"id": "12345678"}, "episode": 1, "position": 5,
                        "watchedAt": 1790000000.25, "intent": "replay", "expectedUid": "synthetic-user"})
        self.assertTrue(result["synced"])
        self.assertFalse(result.get("skipped", False))
        self.assertEqual(self.account._call.call_args_list[-1].kwargs["body"]["books"][0]["vid_index"], 1)

    def test_replay_untrusted_or_failed_resume_read_never_uploads(self):
        for response in ({"code": 1}, {"code": 0, "data": {"video_data": []}},
                         {"code": 0, "video_data": [{"series_id": "34567890", "vid": "23456789",
                           "vid_index": 1, "last_watch_time": 1790000000250, "current_play_time": 1000}]},
                         {"code": 0, "video_data": [{"series_id": "12345678", "vid": "23456789",
                           "vid_index": 0, "last_watch_time": 1790000000250, "current_play_time": 1000}]}):
            self.account._call.return_value = response
            with self.assertRaises(ProviderError) as error:
                self.provider.progress({"series": {"id": "12345678"}, "episode": 2,
                            "watchedAt": 1790000000.25, "intent": "replay", "expectedUid": "synthetic-user"})
            self.assertEqual(error.exception.code, "CLOUD_READ_FAILED")
        self.assertEqual(self.provider._last_progress, {})
        self.assertTrue(all(call.args[1].endswith("read_progress/get/v") for call in self.account._call.call_args_list))

    def test_replay_reads_resume_fresh_after_previous_read_failed(self):
        payload = {"series": {"id": "12345678"}, "episode": 2, "position": 10,
                   "watchedAt": 1790000000.25, "intent": "replay", "expectedUid": "synthetic-user"}
        self.account._call.side_effect = [{"code": 1}, {"code": 0, "video_data": []}, {"code": 0}, {"code": 0}]
        with self.assertRaises(ProviderError):
            self.provider.progress(payload)
        self.assertTrue(self.provider.progress(payload)["synced"])
        self.assertEqual(sum(call.args[1].endswith("read_progress/get/v") for call in self.account._call.call_args_list), 2)

    def test_migration_whitelists_session_without_cloud_calls(self):
        self.account.load_session.return_value = {}
        self.provider.import_session({"uid": "synthetic-user", "token": "synthetic-only", "extra_secret": "discard"})
        self.account.save_session.assert_called_once_with({"uid": "synthetic-user", "token": "synthetic-only"})
        self.account._call.assert_not_called()

    def test_migration_accepts_base64_opaque_uid_but_preserves_existing_login(self):
        opaque = "#c1967_" + "Q" * 58 + "+/=="
        self.account.load_session.return_value = {}
        self.provider.import_session({"uid": opaque, "token": "synthetic-only"})
        self.assertEqual(self.account.save_session.call_args.args[0]["uid"], opaque)
        self.account.load_session.return_value = {"uid": "current-user", "token": "synthetic-current"}
        self.account.save_session.reset_mock()
        with self.assertRaises(ProviderError) as error:
            self.provider.import_session({"uid": opaque, "token": "synthetic-only"})
        self.assertEqual(error.exception.status, 409)
        self.account.save_session.assert_not_called()
        self.account._call.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "DPAPI requires Windows")
    def test_dpapi_vault_roundtrip_never_writes_plaintext(self):
        path = self.work / "vault.dpapi"
        fixture = {"uid": "synthetic-user", "token": "synthetic-private-token-fixture"}
        vault = SessionVault(path)
        vault.save(fixture)
        self.assertNotIn(fixture["token"].encode(), path.read_bytes())
        self.assertEqual(SessionVault(path).load(), fixture)
        vault.clear()
        self.assertEqual(vault.load(), {})

    def test_source_url_rejects_local_or_credential_urls(self):
        for url in ("http://example.com/file", "https://localhost/file", "https://127.0.0.1/file", "https://u:p@example.com/file"):
            self.assertIsNone(self.provider._media_url(url))
        self.assertEqual(self.provider._media_url("https://cdn.example.com/video.mp4"), "https://cdn.example.com/video.mp4")

    def test_source_cache_retains_active_lease_and_bounds_count(self):
        paths = [self.provider.source_dir / f"test-{index}.mp4" for index in range(10)]
        for path in paths:
            path.write_bytes(b"owned-test-media")
        self.provider._leases[str(paths[0])] = 1
        self.provider._prune_sources()
        self.assertTrue(paths[0].exists())
        self.assertEqual(len(list(self.provider.source_dir.glob("*.mp4"))), 8)


class CacheTests(unittest.TestCase):
    def test_concurrent_calls_share_one_loader(self):
        cache = RequestCache()
        barrier = threading.Barrier(6)
        loader = Mock(side_effect=lambda: (time.sleep(.03), {"value": 1})[1])
        def read(_):
            barrier.wait(timeout=2)
            return cache.get("same", 60, loader)
        with ThreadPoolExecutor(max_workers=6) as pool:
            result = list(pool.map(read, range(6)))
        self.assertEqual(loader.call_count, 1)
        self.assertTrue(all(item == {"value": 1} for item in result))

    def test_failure_is_not_cached(self):
        cache = RequestCache()
        loader = Mock(side_effect=[RuntimeError("temporary"), "recovered"])
        with self.assertRaises(RuntimeError):
            cache.get("same", 60, loader)
        self.assertEqual(cache.get("same", 60, loader), "recovered")


class VendorHistoryPageTests(unittest.TestCase):
    def setUp(self):
        # Execute the real leaf with HTTP/session dependencies injected. Importing
        # the whole vendor SDK would require an unrelated signer/config runtime.
        source = Path(__file__).resolve().parents[1] / "vendor" / "desktop_account.py"
        parsed = ast.parse(source.read_text(encoding="utf-8"))
        function = next(node for node in parsed.body if isinstance(node, ast.FunctionDef) and node.name == "remote_history_page")
        self.call = Mock()
        self.changed = Mock(return_value=False)
        import hashlib
        namespace = {"_call": self.call, "_json": lambda value: value, "_account_changed": self.changed,
                     "load_session": lambda: {"uid": "fixture-user", "cookie": "fixture-cookie"}, "hashlib": hashlib}
        exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), namespace)
        self.page = namespace["remote_history_page"]

    def test_real_leaf_keeps_all_rows_and_advances_without_truncation(self):
        rows = ProviderTests.raw_history(0, 500)
        self.call.return_value = {"code": 0, "data": {"data_list": rows, "total": 650}}
        response = self.page(offset=0, limit=100)
        self.assertEqual(len(response["items"]), 500)
        self.assertEqual(response["nextOffset"], 500)
        self.assertTrue(response["hasMore"])
        self.call.assert_called_once()
        self.assertEqual(self.call.call_args.kwargs["extra"]["offset"], "0")
        self.assertEqual(self.call.call_args.kwargs["extra"]["limit"], "100")
        self.assertNotIn("fixture-cookie", str(response))

    def test_real_leaf_passes_following_offset_and_detects_server_end(self):
        self.call.return_value = {"code": 0, "data": {"data_list": ProviderTests.raw_history(500, 150), "total": 650}}
        response = self.page(offset=500, limit=100)
        self.assertEqual(response["nextOffset"], 650)
        self.assertFalse(response["hasMore"])
        self.assertEqual(self.call.call_args.kwargs["extra"]["offset"], "500")

    def test_real_leaf_rejects_changed_session_and_malformed_history(self):
        self.call.return_value = {"code": 0, "data": {"data_list": []}}
        self.changed.return_value = True
        self.assertTrue(self.page()["accountChanged"])
        self.changed.return_value = False
        self.call.return_value = {"code": 0, "data": {"data_list": "invalid"}}
        self.assertFalse(self.page()["ok"])

    def test_real_leaf_parameter_validation_precedes_upstream_request(self):
        self.assertFalse(self.page(offset=-1)["ok"])
        self.assertFalse(self.page(limit=0)["ok"])
        self.call.assert_not_called()


class CatalogCacheTests(unittest.TestCase):
    def setUp(self):
        root = Path(__file__).resolve().parent / ".work"
        root.mkdir(exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(dir=root, prefix="catalog-")
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "catalog-cache.json"
        self.row = {"id": "12345678", "title": "已加载的剧", "cover": "https://cdn.example.com/poster.jpg", "totalEpisodes": 10}

    def cache(self, **kwargs):
        cache = CatalogCache(self.path, **kwargs)
        self.addCleanup(cache.close)
        return cache

    def saved(self, at):
        self.path.write_text(json.dumps({"schema": 1, "entries": {"discover:short_play": {"at": at, "items": [self.row]}}}), encoding="utf-8")

    def test_restart_returns_validated_public_cache_without_network(self):
        first = self.cache()
        self.assertFalse(first.get("discover:short_play", lambda: [self.row])["cached"])
        loader = Mock(side_effect=RuntimeError("network disconnected"))
        second = self.cache()
        response = second.get("discover:short_play", loader)
        self.assertTrue(response["cached"])
        self.assertEqual(response["items"][0]["title"], self.row["title"])
        loader.assert_not_called()

    def test_stale_response_is_immediate_and_background_update_is_single(self):
        self.saved(time.time() - 180)
        cache = self.cache()
        entered, release, completed = threading.Event(), threading.Event(), threading.Event()
        def update():
            entered.set()
            release.wait(3)
            completed.set()
            return [{**self.row, "title": "新片单"}]
        loader = Mock(side_effect=update)
        try:
            first = cache.get("discover:short_play", loader)
            self.assertTrue(entered.wait(1))
            second = cache.get("discover:short_play", loader)
            self.assertEqual(first["items"][0]["title"], self.row["title"])
            self.assertTrue(first["stale"] and second["updating"])
            self.assertEqual(loader.call_count, 1)
        finally:
            release.set()
        self.assertTrue(completed.wait(2))
        # A manual refresh waits for the existing request and returns its result.
        response = cache.get("discover:short_play", loader, refresh=True)
        self.assertEqual(response["items"][0]["title"], "新片单")

    def test_force_refresh_failure_preserves_content_and_warns(self):
        cache = self.cache()
        cache.get("discover:short_play", lambda: [self.row])
        response = cache.get("discover:short_play", Mock(side_effect=RuntimeError("timeout")), refresh=True)
        self.assertEqual(response["items"][0]["title"], self.row["title"])
        self.assertTrue(response["cached"])
        self.assertIn("保留", response["warning"])

    def test_manual_refresh_replaces_previous_content(self):
        cache = self.cache()
        cache.get("discover:short_play", lambda: [self.row])
        response = cache.get("discover:short_play", lambda: [{**self.row, "title": "最新片单"}], refresh=True)
        self.assertFalse(response["cached"])
        self.assertEqual(response["items"][0]["title"], "最新片单")

    def test_corrupt_expired_or_private_cache_entries_are_discarded(self):
        self.path.write_text("broken-json", encoding="utf-8")
        self.assertFalse(self.cache().values)
        self.saved(time.time() - 4 * 86400)
        self.assertFalse(self.cache().values)
        self.path.write_text(json.dumps({"schema": 1, "entries": {"recommend:account-id": {"at": time.time(), "items": [self.row]}}}), encoding="utf-8")
        self.assertFalse(self.cache().values)
        self.path.write_text(json.dumps({"schema": 1, "entries": {"discover:short_play:2": {"at": time.time(), "items": [self.row]}}}), encoding="utf-8")
        self.assertFalse(self.cache().values)

    def test_gender_variant_is_restored_as_public_discovery_cache(self):
        self.path.write_text(json.dumps({"schema": 1, "entries": {
            "discover:short_play:1": {"at": time.time(), "items": [self.row]},
            "discover:comic_series:0": {"at": time.time(), "items": [{**self.row, "id": "23456789"}]},
        }}), encoding="utf-8")
        cache = self.cache()
        loader = Mock(side_effect=RuntimeError("network disconnected"))
        self.assertTrue(cache.get("discover:short_play:1", loader)["cached"])
        self.assertTrue(cache.get("discover:comic_series:0", loader)["cached"])
        loader.assert_not_called()

    def test_cache_omits_credentials_and_has_finite_capacity(self):
        cache = self.cache(capacity=2)
        for genre in ("short_play", "comic_series", "ai_series"):
            cache.get("discover:" + genre, lambda: [{**self.row, "cookie": "fixture-secret", "token": "fixture-secret"}])
        self.assertEqual(len(cache.values), 2)
        raw = self.path.read_text(encoding="utf-8")
        self.assertNotIn("fixture-secret", raw)
        self.assertNotIn('"cookie"', raw)
        self.assertNotIn('"token"', raw)

    def test_concurrent_initial_calls_fetch_once(self):
        cache = self.cache()
        entered, release = threading.Event(), threading.Event()
        def load():
            entered.set()
            release.wait(3)
            return [self.row]
        loader = Mock(side_effect=load)
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = [pool.submit(cache.get, "discover:short_play", loader) for _ in range(5)]
            try:
                self.assertTrue(entered.wait(1))
            finally:
                release.set()
            self.assertTrue(all(future.result(timeout=3)["items"] for future in futures))
        self.assertEqual(loader.call_count, 1)

    def test_empty_refresh_keeps_last_list(self):
        cache = self.cache()
        cache.get("discover:short_play", lambda: [self.row])
        response = cache.get("discover:short_play", lambda: [], refresh=True)
        self.assertTrue(response["items"])
        self.assertIn("warning", response)


class GatewayTests(unittest.TestCase):
    def setUp(self):
        self.token = "a" * 64
        provider = types.SimpleNamespace(session=lambda: {"loggedIn": False, "uid": "", "nickname": "", "avatar": "", "mobile": ""},
                                         search=lambda q: {"items": []})
        self.app = create_app(provider, self.token)
        self.client = TestClient(self.app, raise_server_exceptions=False)
        self.headers = {"Authorization": "Bearer " + self.token}

    def test_bearer_required_even_for_health(self):
        self.assertEqual(self.client.get("/health").status_code, 401)
        metadata = Path(__file__).resolve().parents[2] / "package.json"
        expected = json.loads(metadata.read_text(encoding="utf-8"))["version"]
        self.assertEqual(self.client.get("/health", headers=self.headers).json()["version"], expected)

    def test_query_token_is_only_allowed_for_media_routes(self):
        self.assertEqual(self.client.get("/health?token=" + self.token).status_code, 401)
        @self.app.get("/media/probe")
        def probe():
            return {"ok": True}
        self.assertEqual(self.client.get("/media/probe?token=" + self.token).status_code, 401)

    def test_media_url_capability_cannot_access_account_or_session_writes(self):
        media_token = "b" * 64
        manager = types.SimpleNamespace(token=media_token, read_file=Mock(return_value=b"media-file"))
        app = create_app(types.SimpleNamespace(session=lambda: {"loggedIn": False}), self.token, manager)
        client = TestClient(app, raise_server_exceptions=False)
        media_path = "/media/session/test-session/seg000001.m4s"
        response = client.get(media_path + "?token=" + media_token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"media-file")
        for route in ("/account/session", "/media/cache", "/media/session/test-session"):
            self.assertEqual(client.get(route + "?token=" + media_token).status_code, 401)
            self.assertEqual(client.get(route, headers={"Authorization": "Bearer " + media_token}).status_code, 401)
        for route in ("/account/import", "/media/session", "/media/cache/clear"):
            self.assertEqual(client.post(route + "?token=" + media_token, json={}).status_code, 401)
            self.assertEqual(client.post(route, headers={"Authorization": "Bearer " + media_token}, json={}).status_code, 401)
        self.assertEqual(client.delete("/media/session/test-session?token=" + media_token).status_code, 401)
        self.assertEqual(client.get(media_path + "?token=" + self.token).status_code, 401)

    def test_validation_has_uniform_error_without_input_echo(self):
        response = self.client.get("/catalog/comments?seriesId=12345678&episode=private-input", headers=self.headers)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "INPUT_INVALID")
        self.assertNotIn("private-input", response.text)

    def test_logout_requires_authorization(self):
        self.assertEqual(self.client.post("/account/logout").status_code, 401)

    def test_home_refresh_reaches_provider(self):
        provider = types.SimpleNamespace(home=Mock(return_value={"items": []}))
        client = TestClient(create_app(provider, self.token))
        self.assertEqual(client.get("/catalog/home?refresh=true", headers=self.headers).status_code, 200)
        provider.home.assert_called_once_with("short_play", "", "discover", refresh=True)

    def test_home_and_rank_forward_content_gender_only_when_supplied(self):
        provider = types.SimpleNamespace(home=Mock(return_value={"items": []}),
                                         rank=Mock(return_value={"items": []}))
        client = TestClient(create_app(provider, self.token))
        self.assertEqual(client.get("/catalog/home?gender=0", headers=self.headers).status_code, 200)
        provider.home.assert_called_once_with("short_play", "", "discover", refresh=False, gender="0")
        self.assertEqual(client.get("/catalog/rank?genre=short_play&board=hot&gender=1", headers=self.headers).status_code, 200)
        provider.rank.assert_called_once_with("hot", "short_play", "", refresh=False, limit=None, gender="1")


if __name__ == "__main__":
    unittest.main(verbosity=2)
