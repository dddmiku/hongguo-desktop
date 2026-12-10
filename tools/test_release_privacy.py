"""Public release descriptions contain functional changes, not personal playback cases."""
from pathlib import Path
import json
import re
import sys
import unittest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tools'))
from publish import current_release_notes

class ReleasePrivacyTests(unittest.TestCase):
    def assert_generic(self,text):
        labels={'全部季','发现','观看历史','检查更新','立即播放','返回播放','正在准备下一集'}
        quoted=[left or right for left,right in re.findall(r'“([^”]+)”|《([^》]+)》',text)]
        self.assertTrue(all(label in labels for label in quoted),
                        '公开说明只能描述通用功能，不复制具名案例')
        self.assertFalse(bool(re.search(r'第\s*\d+\s*集|\b\d{16,24}\b',text)),
                         '公开说明不能包含具体观看编号或作品标识')

    def test_current_release_body_is_generic(self):
        version=json.loads((ROOT/'package.json').read_text(encoding='utf-8'))['version']
        self.assert_generic(current_release_notes(ROOT/'docs/release-notes.md',version))

    def test_current_changelog_is_generic(self):
        version=json.loads((ROOT/'package.json').read_text(encoding='utf-8'))['version']
        text=(ROOT/'CHANGELOG.md').read_text(encoding='utf-8')
        start=re.search(r'(?m)^## '+re.escape(version)+r'\s*·',text)
        self.assertIsNotNone(start)
        following=re.search(r'(?m)^## ',text[start.end():])
        end=start.end()+following.start() if following else len(text)
        self.assert_generic(text[start.start():end])

    def test_identifier_and_case_examples_are_rejected(self):
        for text in ('修复“示例作品”的播放问题','修复第123集','作品ID：123456789012345678'):
            with self.subTest(),self.assertRaises(AssertionError):self.assert_generic(text)

if __name__=='__main__':unittest.main()

