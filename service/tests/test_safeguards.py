"""播放端节流回归：优先级通道共享令牌桶，不放大全局请求速率。

参考 service/vendor/safeguards.py 的 Throttle 与 2026-12-24 起播优化。
流程：固定假时钟 → 消耗同一 burst → 验证 priority/normal 共用 token 与 refill →
      验证较低 HG_THROTTLE 配置不会被优先级通道覆盖。
参数：纯标准库与本地 mock，不访问网络或账号数据。
"""
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from vendor import safeguards


class ThrottlePriorityTests(unittest.TestCase):
    def test_priority_and_normal_waits_share_one_token_bucket(self):
        now = [100.0]
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds
        clock = types.SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0], sleep=sleep)
        with patch.object(safeguards, "time", clock), \
             patch.object(safeguards.random, "uniform", return_value=0.0):
            throttle = safeguards.Throttle(
                min_interval=0.6, jitter=0.4, burst=3, refill_per_sec=1.5)
            for _ in range(3):
                throttle.wait(priority=True)
            self.assertLess(throttle.tokens, 1)

            sleeps.clear()
            now[0] += 0.01
            throttle.wait(priority=True)
            self.assertTrue(sleeps)
            self.assertGreaterEqual(max(sleeps), 0.2)
            sleeps.clear()
            now[0] += 0.01
            throttle.wait(priority=False)
            self.assertTrue(sleeps)
            self.assertGreaterEqual(max(sleeps), 0.4)

    def test_priority_spacing_respects_lower_environment_interval(self):
        now = [100.0]
        sleeps = []
        def sleep(seconds):
            sleeps.append(seconds)
            now[0] += seconds
        clock = types.SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0], sleep=sleep)
        with patch.object(safeguards, "time", clock), \
             patch.object(safeguards.random, "uniform", return_value=0.0):
            throttle = safeguards.Throttle(
                min_interval=0.1, jitter=0.02, burst=3, refill_per_sec=10)
            throttle.wait(priority=True)
            now[0] += 0.04
            throttle.wait(priority=True)
        self.assertEqual(sleeps, [])


if __name__ == "__main__":
    unittest.main()
