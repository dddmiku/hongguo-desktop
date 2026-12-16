"""Ranking/detail metadata normalization contracts."""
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


if __name__ == "__main__":
    unittest.main()
