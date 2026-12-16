"""Public main-creator parser contracts without network or account state."""
import ast
from pathlib import Path
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]


def main_creators_reader(api):
    tree = ast.parse((ROOT / "vendor" / "hongguo.py").read_text(encoding="utf-8"))
    node = next(item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == "main_creators")
    namespace = {"api": api}
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(ROOT / "vendor" / "hongguo.py"), "exec"), namespace)
    return namespace["main_creators"]


class RankCreatorTests(unittest.TestCase):
    def test_producer_is_kept_when_actor_groups_exceed_cast_limit(self):
        groups = [
            {"group_type": "主演", "ugc_user_infos": [
                {"base_info": {"user_name": f"演员{i}", "description": "个人简介"}} for i in range(25)]},
            {"group_type": "出品方", "ugc_user_infos": [
                {"base_info": {"user_name": "出品甲", "description": "公司简介"}}]},
        ]
        reader = main_creators_reader(Mock(return_value={"code": 0, "data": {"main_creator_user_list": groups}}))
        result = reader("12345678")
        self.assertEqual(len(result["cast"]), 20)
        self.assertEqual(result["producer"], "出品甲")
        self.assertEqual(set(result["cast"][0]), {"name", "kind"})

    def test_malformed_or_failed_response_degrades_to_empty_metadata(self):
        self.assertEqual(main_creators_reader(Mock(return_value={"code": 101003}))("12345678"), {})
        self.assertEqual(main_creators_reader(Mock(side_effect=RuntimeError("offline")))("12345678"), {})


if __name__ == "__main__":
    unittest.main()
