"""Persistent catalog response and cursor-state cache contracts."""
from pathlib import Path
import hashlib
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from catalog_store import CatalogResponseCache, CatalogStateStore, response_key

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "_work" / "catalog-store-tests"


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class CatalogStoreTests(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix="case-", dir=WORK)
        self.addCleanup(self.directory.cleanup)
        self.clock = Clock()

    def response_cache(self, **kwargs):
        cache = CatalogResponseCache(Path(self.directory.name) / "responses",
                                     clock=self.clock, **kwargs)
        self.addCleanup(cache.close)
        return cache

    def state_store(self, **kwargs):
        return CatalogStateStore(Path(self.directory.name) / "state", clock=self.clock, **kwargs)

    def test_public_catalog_response_survives_restart_without_loader(self):
        key = response_key("rank", "series", "recommend", "", 10, "", "", "all")
        first = self.response_cache()
        loaded = first.get(key, lambda: {"items": [{"id": "12345678"}], "hasMore": False})
        self.assertFalse(loaded["cached"])
        second = self.response_cache()
        calls = []
        again = second.get(key, lambda: calls.append(1) or {"items": []})
        self.assertTrue(again["cached"])
        self.assertFalse(again["stale"])
        self.assertEqual(again["items"][0]["id"], "12345678")
        self.assertEqual(calls, [])
        self.assertEqual(len(list((Path(self.directory.name) / "responses").glob("*.json"))), 1)

    def test_stale_response_revalidates_once_in_background_and_manual_refresh_replaces(self):
        key = response_key("browse", "short_play")
        cache = self.response_cache(fresh_age=5)
        first = cache.get(key, lambda: {"items": [{"id": "12345678"}], "title": "旧片单"})
        self.assertFalse(first["stale"])
        self.clock.now += 6
        entered, release, done = threading.Event(), threading.Event(), threading.Event()

        def loader():
            entered.set()
            release.wait(3)
            done.set()
            return {"items": [{"id": "12345678"}], "title": "新片单"}

        stale = cache.get(key, loader)
        self.assertTrue(stale["cached"])
        self.assertTrue(stale["stale"])
        self.assertTrue(entered.wait(1))
        self.assertTrue(stale["updating"])
        second = cache.get(key, loader)
        self.assertTrue(second["cached"])
        release.set()
        self.assertTrue(done.wait(2))
        deadline = time.monotonic() + 2
        fresh = stale
        while time.monotonic() < deadline:
            fresh = cache.get(key, lambda: {"items": [], "title": "不应调用"})
            if fresh.get("title") == "新片单":
                break
            time.sleep(0.02)
        self.assertEqual(fresh["title"], "新片单")
        manual = cache.get(key, lambda: {"items": [{"id": "23456789"}], "title": "手动刷新"}, refresh=True)
        self.assertFalse(manual["cached"])
        self.assertEqual(manual["title"], "手动刷新")

    def test_lru_capacity_and_oversize_entries_are_bounded(self):
        cache = self.response_cache(capacity=2, max_entry_bytes=2048)
        keys = [response_key("rank", "g", str(index)) for index in range(3)]
        for index, key in enumerate(keys):
            cache.get(key, lambda key=key, index=index: {"items": [{"id": str(12345678 + index)}], "blob": "x" * 100})
            self.clock.now += 1
        files = list((Path(self.directory.name) / "responses").glob("*.json"))
        self.assertLessEqual(len(files), 2)
        huge = response_key("rank", "huge")
        result = cache.get(huge, lambda: {"items": [], "blob": "x" * 4096})
        self.assertFalse(result["cached"])
        self.assertFalse((cache.root / (hashlib.sha256(huge.encode()).hexdigest() + ".json")).exists())

    def test_corrupt_disk_entry_is_discarded_and_loader_runs(self):
        key = response_key("rank", "series", "recommend")
        cache = self.response_cache()
        cache.get(key, lambda: {"items": [{"id": "12345678"}]})
        file = next(cache.root.glob("*.json"))
        file.write_text("broken-json", encoding="utf-8")
        restarted = self.response_cache()
        calls = []
        result = restarted.get(key, lambda: calls.append(1) or {"items": [{"id": "23456789"}]})
        self.assertEqual(calls, [1])
        self.assertEqual(result["items"][0]["id"], "23456789")

    def test_cursor_state_survives_restart_and_expires_after_ttl(self):
        store = self.state_store()
        key = ("rank-cursor", "token-one")
        self.assertTrue(store.set(key, {"offset": 10, "shown": ["12345678"]}, ttl=60))
        restarted = self.state_store()
        self.assertEqual(restarted.get(key), {"offset": 10, "shown": ["12345678"]})
        self.clock.now += 61
        self.assertIsNone(restarted.get(key))
        self.assertFalse(restarted.exists(key))
        third = self.state_store()
        self.assertIsNone(third.get(key))

    def test_detail_response_cache_skips_empty_shell_and_survives_restart(self):
        key = response_key("detail", "12345678")
        cacheable = lambda value: value.get("series") is not None
        cache = self.response_cache()
        empty = cache.get(key, lambda: {"series": None, "episodes": []}, cacheable=cacheable)
        self.assertFalse(empty["cached"])
        self.assertIsNone(empty["series"])
        self.assertEqual(list(cache.root.glob("*.json")), [])
        loaded = cache.get(key, lambda: {"series": {"id": "12345678", "title": "剧"},
                                         "episodes": [{"index": 1, "vid": "23456789"}]},
                           cacheable=cacheable)
        self.assertFalse(loaded["cached"])
        restarted = self.response_cache()
        calls = []
        again = restarted.get(key, lambda: calls.append(1) or {"series": None, "episodes": []},
                              cacheable=cacheable)
        self.assertTrue(again["cached"])
        self.assertEqual(calls, [])
        self.assertEqual(again["episodes"][0]["vid"], "23456789")


if __name__ == "__main__":
    unittest.main()
