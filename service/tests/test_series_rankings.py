"""Series ranking protocol fixtures contain only synthetic public catalog data."""
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from series_rankings import BOARDS, CELL_ID, RANK_GENRES, _entry, read_rank_page, read_series_rank_page


def video(sid="12345678", **fields):
    return {"series_id": sid, "title": "测试系列", "episode_cnt": 207, "score": "8.4", **fields}


def page(videos, more=False, offset=10):
    return {"code": 0, "data": {"cell_view": {"cell_data": [{"video_data": [row]} for row in videos],
                                                "has_more": more, "next_offset": offset}}}


class SeriesRankingsTests(unittest.TestCase):
    def test_each_board_uses_its_official_selector_with_signing(self):
        for board, selector in BOARDS.items():
            with self.subTest(board=board):
                sdk = types.SimpleNamespace(api=Mock(return_value=page([video()])))
                self.assertEqual(read_series_rank_page(sdk, board)["items"][0]["series_id"], "12345678")
                args, kwargs = sdk.api.call_args
                self.assertEqual(args, ("GET", "/reading/bookapi/bookmall/cell/change/v"))
                self.assertTrue(kwargs["signed"])
                self.assertEqual(kwargs["extra_query"]["cell_id"], CELL_ID)
                self.assertEqual(kwargs["extra_query"]["selected_items"], "series_album")
                self.assertEqual(kwargs["extra_query"]["sub_selected_items"], selector)

    def test_series_entry_follows_official_destination_and_drops_other_season_counts(self):
        source = video(jump_schema="dragon8662://videoDetail?video_series_id=23456789&source=4",
                       sub_title_list=[{"content": "漫剧"}, {"content": "更新至第3季"}],
                       rec_text_item={"RecommendText": "994万推荐"})
        result = _entry(source)
        self.assertEqual(result["series_id"], "23456789")
        self.assertEqual(result["episode_cnt"], 0)
        self.assertNotIn("score", result)
        self.assertEqual(result["tags"], ["漫剧", "更新至第3季"])
        self.assertEqual(result["recommendText"], "994万推荐")
        self.assertEqual(source["episode_cnt"], 207)

    def test_all_catalog_genres_map_to_the_confirmed_official_boards(self):
        expected = {
            "series": {"series_album": {"recommend": "series_album_hot_sc",
                                         "new": "series_album_new_rank"}},
            "comic_series": {"comic_series_rank": {
                "recommend": "comic_series_hot_rank", "hot": "comic_series_hot_play",
                "new": "comic_series_new_rank", "subscribe": "comic_series_subscribe",
                "hot_search": "comic_series_hot_search"}},
            "short_play": {"human": {
                "recommend": "human_hot_sc", "hot": "human_hot_play",
                "new": "human_new_rank", "subscribe": "human_subscribe",
                "hot_search": "human_hot_search", "must_watch": "human_must_watch",
                "followed": "human_followed"}},
            "ai_series": {"ai_playlet": {
                "recommend": "ai_playlet_hot_sc", "hot": "ai_playlet_hot_play",
                "new": "ai_playlet_new_rank", "subscribe": "ai_playlet_subscribe",
                "hot_search": "ai_playlet_hot_search", "must_watch": "ai_playlet_must_watch",
                "followed": "ai_playlet_followed"}},
        }
        for genre, selected in expected.items():
            with self.subTest(genre=genre):
                self.assertEqual(RANK_GENRES[genre]["selected_items"], next(iter(selected)))
                self.assertEqual(RANK_GENRES[genre]["boards"], next(iter(selected.values())))
        for genre, config in RANK_GENRES.items():
            for board in config["boards"]:
                with self.subTest(genre=genre, board=board):
                    sdk = types.SimpleNamespace(api=Mock(return_value=page([video()])))
                    read_rank_page(sdk, genre, board)
                    query = sdk.api.call_args.kwargs["extra_query"]
                    self.assertEqual(query["selected_items"], config["selected_items"])
                    self.assertEqual(query["sub_selected_items"], config["boards"][board])

    def test_panel_background_and_continuation_are_preserved_while_paging(self):
        first_response = page([video()], more=True, offset=10)
        first_response["data"]["cell_view"].update(session_id="s-1", rank_version="rv-1")
        second_response = page([video("23456789")], more=True, offset=20)
        second_response["data"]["cell_view"].update(session_id="s-2", rank_version="rv-2")
        sdk = types.SimpleNamespace(api=Mock(side_effect=[first_response, second_response]))
        first = read_rank_page(sdk, "short_play", "hot", panel="gender_male,cate_739",
                               background="date_all/date_202611")
        second = read_rank_page(sdk, "short_play", "hot", continuation=first["continuation"],
                                panel="gender_male,cate_739", background="date_all/date_202611")
        initial, continued = [call.kwargs["extra_query"] for call in sdk.api.call_args_list]
        self.assertEqual(initial["panel_selected_items"], "gender_male,cate_739")
        self.assertEqual(initial["background_selected_items"], "date_all/date_202611")
        self.assertEqual(continued, {
            **initial, "offset": "10", "session_id": "s-1", "rank_version": "rv-1",
        })
        self.assertEqual(second["continuation"]["panel"], "gender_male,cate_739")
        self.assertEqual(second["continuation"]["background"], "date_all/date_202611")
        with self.assertRaises(ValueError):
            read_rank_page(sdk, "short_play", "hot", continuation=first["continuation"],
                           panel="gender_female,cate_739", background="date_all/date_202611")

    def test_ranking_card_metadata_maps_real_metrics_actors_and_score(self):
        row = video(
            sub_title_list=[{"content": "都市"}, {"content": "李知白", "data_type": 23},
                            {"content": "林清鸢", "data_type": 23}],
            rec_text_item={"RecommendText": "4373万热度", "RecommendType": 50},
            secondary_info_list=[{"content": "评分8.6", "rec_type": 21},
                                 {"content": "387.2万点赞", "rec_type": 0},
                                 {"content": "61.3万收藏", "rec_type": 5}],
            play_cnt=43800000, copyright="点燃剧场", score="")
        result = _entry(row, "short_play")
        self.assertEqual(result["score"], "8.6")
        self.assertEqual(result["heatText"], "4373万热度")
        self.assertEqual(result["likeText"], "387.2万点赞")
        self.assertEqual(result["favoriteText"], "61.3万收藏")
        self.assertEqual(result["playCount"], 43800000)
        self.assertEqual(result["copyright"], "点燃剧场")
        self.assertEqual([entry["name"] for entry in result["cast"]], ["李知白", "林清鸢"])
        self.assertEqual(result["tags"], ["都市"])

    def test_subscribe_ranking_cards_keep_expectation_and_reservation_metrics(self):
        row = video(
            sub_title_list=[{"content": "第1季", "data_type": 0}, {"content": "奇幻脑洞", "data_type": 3}],
            rec_text_item={"RecommendText": "1452万期待", "RecommendType": 12},
            secondary_info_list=[{"content": "预告"}, {"content": "454.2万人预约"},
                                 {"content": "预计12月26日上线"}],
            play_cnt=0, score="")
        result = _entry(row, "comic_series")
        self.assertEqual(result["expectText"], "1452万期待")
        self.assertEqual(result["reserveText"], "454.2万人预约")
        self.assertEqual(result["tags"], ["奇幻脑洞"])
        self.assertNotIn("likeText", result)

    def test_selector_returns_panel_and_background_filter_groups(self):
        response = page([video()])
        response["data"]["cell_view"]["cell_selector"] = {
            "outer_row": {"type": "outer_row", "items": [{
                "selector_item_id": "human", "show_name": "真人剧",
                "sub_cell_selector": {"outer_row": {"items": [{
                    "selector_item_id": "human_hot_play", "show_name": "热播榜",
                    "panel_selector": {"inner_rows": [
                        {"row_name": "综合", "type": "other", "items": [
                            {"selector_item_id": "", "show_name": "总榜"},
                            {"selector_item_id": "gender_male", "show_name": "男频"},
                        ]},
                        {"row_name": "角色设定", "type": "character_setting", "items": [
                            {"selector_item_id": "cate_739", "show_name": "逆袭"}]},
                    ]},
                    "background_selector": {"inner_rows": [
                        {"row_name": "综合", "type": "month", "items": [
                            {"selector_item_id": "date_all", "show_name": "总榜"}]},
                        {"row_name": "11月", "type": "month", "items": [
                            {"selector_item_id": "date_202611", "show_name": "11月"}]},
                    ]},
                }]}},
            }]},
        }
        sdk = types.SimpleNamespace(api=Mock(return_value=response))
        result = read_rank_page(sdk, "short_play", "hot")
        self.assertEqual(result["filters"], {"groups": [
            {"type": "other", "name": "综合", "items": [
                {"id": "", "name": "总榜"}, {"id": "gender_male", "name": "男频"}]},
            {"type": "character_setting", "name": "角色设定",
             "items": [{"id": "cate_739", "name": "逆袭"}]},
            {"type": "rank_background", "name": "综合",
             "items": [{"id": "date_all", "name": "总榜"}]},
            {"type": "rank_background", "name": "11月",
             "items": [{"id": "date_202611", "name": "11月"}]},
        ]})

    def test_unknown_or_ambiguous_schema_keeps_valid_original_target(self):
        for schema in ("https://catalog.example/?video_series_id=23456789",
                       "dragon8662://other?video_series_id=23456789",
                       "dragon8662://videoDetail?video_series_id=bad",
                       "dragon8662://videoDetail?video_series_id=23456789&video_series_id=34567890",
                       "http://[", ""):
            with self.subTest(schema=schema):
                row = _entry(video(jump_schema=schema))
                self.assertEqual(row["series_id"], "12345678")
                self.assertEqual(row["episode_cnt"], 207)

    def test_page_filters_invalid_and_duplicate_work_ids(self):
        sdk = types.SimpleNamespace(api=Mock(return_value=page([video(), video(), video("invalid")], more=True)))
        result = read_series_rank_page(sdk, "new")
        self.assertEqual([row["series_id"] for row in result["items"]], ["12345678"])
        self.assertTrue(result["hasMore"])
        self.assertEqual(result["continuation"]["offset"], 10)

    def test_page_continuation_reuses_client_uuid_and_updates_server_fields(self):
        first_response = page([video()], more=True, offset=10)
        first_response["data"].update(session_id="server-session-one", rank_version=2601)
        second_response = page([video("23456789")], more=True, offset=20)
        second_response["data"]["cell_view"].update(session_id="server-session-two", rank_version="2602")
        sdk = types.SimpleNamespace(api=Mock(side_effect=[first_response, second_response,
                                                           page([video("34567890")], offset=30)]))

        first = read_series_rank_page(sdk)
        second = read_series_rank_page(sdk, continuation=first["continuation"])
        third = read_series_rank_page(sdk, continuation=second["continuation"])

        initial, continued, renewed = [call.kwargs["extra_query"] for call in sdk.api.call_args_list]
        self.assertNotIn("offset", initial)
        self.assertNotIn("session_id", initial)
        self.assertNotIn("rank_version", initial)
        self.assertEqual(continued, {**initial, "offset": "10", "session_id": "server-session-one", "rank_version": "2601"})
        self.assertEqual(renewed, {**initial, "offset": "20", "session_id": "server-session-two", "rank_version": "2602"})
        self.assertEqual(first["continuation"]["session_id"], "server-session-one")
        self.assertTrue(second["hasMore"])
        self.assertFalse(third["hasMore"])
        self.assertEqual(third["warning"], "")

    def test_repeated_offset_reports_incomplete_pagination(self):
        sdk = types.SimpleNamespace(api=Mock(return_value=page([video()], more=True, offset=0)))
        result = read_series_rank_page(sdk)
        self.assertEqual(len(result["items"]), 1)
        self.assertFalse(result["hasMore"])
        self.assertTrue(result["warning"])

    def test_business_failure_or_missing_cells_is_not_an_empty_success(self):
        for response in ({"code": 1, "data": {}}, {"code": 0, "data": {}}, None):
            with self.subTest(response=response):
                sdk = types.SimpleNamespace(api=Mock(return_value=response))
                with self.assertRaises(ValueError):
                    read_series_rank_page(sdk)

    def test_unsupported_board_never_calls_upstream(self):
        sdk = types.SimpleNamespace(api=Mock())
        with self.assertRaises(ValueError):
            read_series_rank_page(sdk, "hot")
        sdk.api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
