"""红果桌面片单元数据与季数摘要单测。

参考：service/rank_metadata.py 的 metadata()、tags() 与 season_summary() 公开契约。
流程：
1) 校验榜单/详情评分、热度、演职员、标签归一；
2) 校验 season_summary 的显式季数、官方上新/更新文案、多季信号、单季信号及防误判；
3) 校验 metadata(raw) 对 season_summary 结果的合入。
"""
import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rank_metadata


class RankMetadataTests(unittest.TestCase):
    def test_rank_card_metrics_keep_independent_score_and_real_texts(self):
        result = rank_metadata.metadata({
            "score": "8.4",
            "rec_text_item": {"RecommendText": "994万推荐"},
            "secondary_info_list": [
                {"rec_type": 21, "content": "评分8.6"},
                {"rec_type": 50, "content": "4535万热度"},
                {"rec_type": 0, "content": "193.1万次点赞"},
                {"rec_type": 5, "content": "566.9万收藏"},
            ],
        })
        self.assertEqual(result["score"], "8.4")
        self.assertEqual(result["recommendText"], "994万推荐")
        self.assertEqual(result["heatText"], "4535万热度")
        self.assertEqual(result["likeText"], "193.1万次点赞")
        self.assertEqual(result["favoriteText"], "566.9万收藏")

    def test_rank_card_uses_score_text_only_when_independent_score_is_missing(self):
        result = rank_metadata.metadata({
            "score": "",
            "secondary_info_list": [{"rec_type": 21, "content": "评分8.6"}],
        })
        self.assertEqual(result["score"], "8.6")

    def test_detail_tags_heat_fallback_premiere_and_cast_groups(self):
        raw = {
            "series_sub_title_list": ["全112集", "红果热度值4398万"],
            "secondary_infos": [
                {"data_type": 3, "content": "校园"},
                {"data_type": 33, "content": "演员·方洛"},
            ],
            "category_schema": json.dumps([{"name": "奇幻脑洞"}], ensure_ascii=False),
            "online_time": "2026-12-01 10:00:00",
            "celebrities": [
                {"nickname": "方洛", "sub_title": "饰 方洛", "role_type": 0,
                 "avatar": "https://example.invalid/a.jpg", "group_type": "主演"},
                {"nickname": "点燃剧场", "group_type": "出品方"},
            ],
        }
        tags = rank_metadata.tags(raw)
        self.assertEqual(tags, ["全112集", "校园", "奇幻脑洞"])
        result = rank_metadata.metadata(raw)
        self.assertEqual(result["heatText"], "红果热度值4398万")
        self.assertEqual(result["premiere"], "2026-12-01")
        self.assertEqual(result["cast"], [
            {"name": "方洛", "kind": "主演", "role": "饰 方洛",
             "avatar": "https://example.invalid/a.jpg"},
            {"name": "点燃剧场", "kind": "出品方"},
        ])
        self.assertEqual(result["producer"], "点燃剧场")

    def test_premiere_formats_unix_seconds_and_milliseconds_in_china_time(self):
        self.assertEqual(rank_metadata.metadata({"create_time": 1797206400})["premiere"], "2026-12-14")
        self.assertEqual(rank_metadata.metadata({"online_time": 1797206400000})["premiere"], "2026-12-14")

    def test_role_type_maps_only_documented_values_and_unknown_is_omitted(self):
        result = rank_metadata.metadata({"celebrities": [
            {"nickname": "甲", "role_type": 1},
            {"nickname": "乙", "role_type": 2},
            {"nickname": "丙", "role_type": 9},
        ]})
        self.assertEqual(result["cast"], [
            {"name": "甲", "kind": "配角"},
            {"name": "乙", "kind": "客串"},
            {"name": "丙"},
        ])

    def test_celebrity_description_is_not_treated_as_a_role(self):
        result = rank_metadata.metadata({"celebrities": [
            {"nickname": "甲", "description": "很长的个人简介，不是角色名"},
        ]})
        self.assertEqual(result["cast"], [{"name": "甲"}])

    def test_browse_hot_value_flame_metric_and_season_label(self):
        raw = {
            "category": ["奇幻", "奇幻脑洞"],
            "sub_title_list": [
                {"content": "第1季", "data_type": 0},
                {"content": "6667万", "data_type": 27,
                 "rec_icon_url": "https://example.invalid/hot_value_flame.png"},
                {"content": "爱情", "data_type": 3},
                {"content": "演员甲", "data_type": 23},
            ],
            "play_cnt": 39717586,
            "score": "8.1",
        }
        self.assertEqual(rank_metadata.tags(raw), ["奇幻", "奇幻脑洞", "爱情"])
        result = rank_metadata.metadata(raw)
        self.assertEqual(result["heatText"], "6667万热度")
        self.assertEqual(result["playCount"], 39717586)
        self.assertEqual(result["score"], "8.1")

    def test_subscribe_metrics_map_expectation_reservation_and_keep_shares_out_of_likes(self):
        subscribe = rank_metadata.metadata({
            "rec_text_item": {"RecommendText": "1452万期待", "RecommendType": 12},
            "secondary_info_list": [
                {"content": "预告"},
                {"content": "454.2万人预约"},
                {"content": "预计12月26日上线"},
            ],
            "sub_title_list": [{"content": "奇幻脑洞", "data_type": 3}],
        })
        self.assertEqual(subscribe["expectText"], "1452万期待")
        self.assertEqual(subscribe["reserveText"], "454.2万人预约")
        self.assertNotIn("likeText", subscribe)
        self.assertNotIn("recommendText", subscribe)

        shared = rank_metadata.metadata({
            "rec_text_item": {"RecommendText": "799万收藏"},
            "secondary_info_list": [
                {"rec_type": 0, "content": "78.6万分享"},
                {"rec_type": 0, "content": "418.5万次点赞"},
            ],
        })
        self.assertEqual(shared["favoriteText"], "799万收藏")
        self.assertEqual(shared["likeText"], "418.5万次点赞")
        self.assertNotIn("78.6万分享", json.dumps(shared, ensure_ascii=False))

        hot_search = rank_metadata.metadata({
            "rec_text_item": {"RecommendText": "411万热搜"},
            "secondary_info_list": [{"rec_type": 50, "content": "4813万热度"}],
        })
        self.assertEqual(hot_search["recommendText"], "411万热搜")
        self.assertEqual(hot_search["heatText"], "4813万热度")

    def test_season_summary_explicit_counts_and_aliases(self):
        for field, raw_value, expected in (
            ("seasonCount", 19, 19),
            ("season_count", "3", 3),
            ("season_cnt", 4, 4),
            ("total_seasons", 12, 12),
            ("total_season", "1", 1),
            ("season_total", 999, 999),
        ):
            with self.subTest(field=field, raw_value=raw_value):
                self.assertEqual(rank_metadata.season_summary({field: raw_value}), {"seasonCount": expected})

        # Explicit numeric season count takes precedence over labels and flags.
        self.assertEqual(
            rank_metadata.season_summary({
                "season_count": 4,
                "sub_title_list": [{"content": "更新至第6季"}],
                "is_multi_season": True,
            }),
            {"seasonCount": 4},
        )
        # Invalid or out-of-range numeric counts fall through cleanly.
        for bad in (0, -2, 1000, True, "abc", ""):
            with self.subTest(bad=bad):
                self.assertEqual(rank_metadata.season_summary({"seasonCount": bad}), {})

    def test_season_summary_official_total_and_update_labels(self):
        cases = (
            ({"sub_title_list": [{"content": "共19季", "data_type": 0}]}, "共19季"),
            ({"series_sub_title_list": ["全3季"]}, "全3季"),
            ({"secondary_infos": [{"content": "共4季"}]}, "共4季"),
            ({"secondary_info_list": [{"content": "总计十二季"}]}, "总计十二季"),
            ({"sub_title": "更新至第6季"}, "更新至第6季"),
            ({"tags": [{"name": "已更新到第8季"}]}, "已更新到第8季"),
            ({"cover_tags": ["第11季上新"]}, "第11季上新"),
            ({"tag_info": {"text": "全 ３ 季"}}, "全3季"),
            ({"seasonLabel": "更新至 15 季"}, "更新至15季"),
        )
        for payload, expected_label in cases:
            with self.subTest(expected_label=expected_label):
                self.assertEqual(rank_metadata.season_summary(payload), {"seasonLabel": expected_label})

        # Explicit official label takes precedence over bare multi/single flags.
        self.assertEqual(
            rank_metadata.season_summary({
                "sub_title_list": [{"content": "第11季上新"}],
                "is_multi_season": False,
            }),
            {"seasonLabel": "第11季上新"},
        )

    def test_season_summary_multi_season_and_single_season_signals(self):
        for payload, expected in (
            ({"multiSeason": True}, {"multiSeason": True}),
            ({"is_multi_season": True}, {"multiSeason": True}),
            ({"is_multi_season": 1}, {"multiSeason": True}),
            ({"is_multi_season": "1"}, {"multiSeason": True}),
            ({"is_multi_season": "true"}, {"multiSeason": True}),
            ({"season_index": 2}, {"multiSeason": True, "seasonIndex": 2}),
            ({"season_index": 3, "is_multi_season": False}, {"multiSeason": True, "seasonIndex": 3}),
            ({"is_multi_season": True, "season_index": 17}, {"multiSeason": True, "seasonIndex": 17}),
            ({"related_album_id": "987654321", "season_index": 1}, {"multiSeason": True}),
        ):
            with self.subTest(multi=payload):
                self.assertEqual(rank_metadata.season_summary(payload), expected)

        for flag in (False, 0, "0", "false"):
            with self.subTest(single_flag=flag):
                self.assertEqual(
                    rank_metadata.season_summary({"is_multi_season": flag, "season_index": 1}),
                    {"seasonCount": 1},
                )

        # A linked album prevents claiming 1 season: with a season index it reports multiSeason,
        # and without a season index it stays unknown.
        self.assertEqual(
            rank_metadata.season_summary({"is_multi_season": False, "related_album_id": "987654321", "season_index": 1}),
            {"multiSeason": True},
        )
        self.assertEqual(
            rank_metadata.season_summary({"is_multi_season": False, "related_album_id": "987654321"}),
            {},
        )

    def test_season_summary_does_not_misclassify_titles_years_or_episode_labels(self):
        negatives = (
            None,
            "共3季",
            [],
            {"series_title": "重回1998第二季", "title": "共19季大合集"},
            {"series_title": "2026全家福第3季", "sub_title_list": [{"content": "全112集"}, {"content": "第1季", "data_type": 0}]},
            {"sub_title_list": [{"content": "更新至第30集"}, {"content": "共80集"}, {"content": "2026年"}]},
            {"tags": ["第2季", "第1季花絮", "共1000季", "4K超清", "1999"]},
            {"season_index": 1},
            {"related_album_id": "987654321"},
            {"related_album_id": "12345", "season_index": 1},
        )
        for payload in negatives:
            with self.subTest(payload=payload):
                self.assertEqual(rank_metadata.season_summary(payload), {})

    def test_metadata_merges_season_summary_fields_without_polluting_absent_rows(self):
        merged_count = rank_metadata.metadata({
            "season_count": 19,
            "score": "8.9",
            "play_cnt": 12345,
        })
        self.assertEqual(merged_count["seasonCount"], 19)
        self.assertEqual(merged_count["score"], "8.9")
        self.assertEqual(merged_count["playCount"], 12345)

        merged_label = rank_metadata.metadata({
            "sub_title_list": [{"content": "更新至第6季", "data_type": 0}, {"content": "6667万", "data_type": 27}],
        })
        self.assertEqual(merged_label["seasonLabel"], "更新至第6季")
        self.assertEqual(merged_label["heatText"], "6667万热度")

        merged_multi = rank_metadata.metadata({"is_multi_season": True, "score": "8.2"})
        self.assertTrue(merged_multi["multiSeason"])
        self.assertEqual(merged_multi["score"], "8.2")

        plain = rank_metadata.metadata({
            "series_title": "2026第3季风云",
            "sub_title_list": [{"content": "第1季", "data_type": 0}, {"content": "全80集"}],
            "score": "7.8",
        })
        self.assertEqual(plain, {"score": "7.8"})


if __name__ == "__main__":
    unittest.main()
