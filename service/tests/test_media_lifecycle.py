"""本机 HLS 任务生命周期回归，覆盖读取、取消、连续换集和异常退出后重启。

参考：service/media.py 的 MediaManager，以及 test_media_cache_performance.py 的并发门闩。
流程：创建隔离媒体 → 快速换集、取消、暂停编码或取源 → 校验活跃会话上限、并发读取、带锁淘汰和重启恢复。
运行：python -X utf8 -B tools/run-service-tests.py --pattern test_media_lifecycle.py；
依赖项目 Python/FastAPI，全部使用离线替身，无真实账号或外部媒体。
"""
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import subprocess
import sys
import threading
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "service"))
from media import MediaBusy, MediaManager, _OWNER


class MediaLifecycleTests(unittest.TestCase):
    def setUp(self):
        work = ROOT / "_work"
        work.mkdir(exist_ok=True)
        self.work = Path(self.enterContext(TemporaryDirectory(dir=work, prefix="media-lifecycle-")))
        self.source = self.work / "fixture.mp4"
        self.source.write_bytes(b"fixture")
        self.provider = Mock(source=Mock(return_value=self.source))

    def manager(self, **options):
        manager = MediaManager(self.provider, self.work, ROOT / "runtime/ffmpeg.exe", "fixture", **options)
        self.addCleanup(manager.close)
        manager._source_duration = lambda *_: 2
        manager._delivery_command = lambda *_: []
        manager._render = self.render
        return manager

    @staticmethod
    def render(job, command):
        (job.directory / "init.mp4").write_bytes(b"init")
        (job.directory / "seg000000.m4s").write_bytes(b"video")
        (job.directory / "index.m3u8").write_text(
            "#EXTM3U\n#EXT-X-PLAYLIST-TYPE:EVENT\n#EXTINF:2,\nseg000000.m4s\n#EXT-X-ENDLIST\n",
            encoding="utf-8")

    def test_finalizing_vod_never_serves_a_truncated_playlist(self):
        manager = self.manager()
        writing, release = threading.Event(), threading.Event()
        original = Path.write_text

        def paused_write(path, data, *args, **kwargs):
            if "#EXT-X-PLAYLIST-TYPE:VOD" in data:
                # Pause between open(O_TRUNC) and the first write.
                with path.open("w", encoding="utf-8") as stream:
                    writing.set()
                    if not release.wait(3):
                        raise AssertionError("VOD write not released")
                    return stream.write(data)
            return original(path, data, *args, **kwargs)

        with patch.object(Path, "write_text", paused_write):
            session = manager.create("12345678", 25)
            try:
                self.assertTrue(writing.wait(2))
                self.assertEqual(manager.get(session["id"])["phase"], "ready")
                playlist = manager.read_file(session["id"], "index.m3u8")
                self.assertIn(b"#EXTM3U", playlist)
                self.assertIn(b"#EXT-X-ENDLIST", playlist)
            finally:
                release.set()
            self.assertTrue(manager.sessions[session["id"]].job.done.wait(2))
        self.assertIn(b"#EXT-X-PLAYLIST-TYPE:VOD", manager.read_file(session["id"], "index.m3u8"))

    def test_cancelling_stalled_encoder_does_not_block_a_playing_episode(self):
        manager = self.manager()
        current = manager.create("12345678", 25)
        self.assertTrue(manager.sessions[current["id"]].job.done.wait(2))
        started, stopping, release = threading.Event(), threading.Event(), threading.Event()
        process = Mock(returncode=None)

        def poll():
            started.set()
            return process.returncode

        def wait(timeout):
            stopping.set()
            if not release.wait(timeout):
                raise AssertionError("encoder gate not released")
            process.returncode = 0
            return 0

        process.poll.side_effect = poll
        process.wait.side_effect = wait
        del manager._render  # Exercise the actual loop and process slot for the prewarm job.
        with patch("media.subprocess.Popen", return_value=process), ThreadPoolExecutor(2) as pool:
            prewarm = manager.create("12345678", 26, prefetch=True)
            job = manager.sessions[prewarm["id"]].job
            try:
                self.assertTrue(started.wait(2))
                cancellation = pool.submit(manager.cancel, prewarm["id"])
                self.assertTrue(stopping.wait(2))
                reading = pool.submit(manager.read_file, current["id"], "seg000000.m4s")
                self.assertEqual(reading.result(timeout=.5), b"video")
            finally:
                release.set()
            self.assertEqual(cancellation.result(timeout=2)["phase"], "cancelled")
            self.assertTrue(job.done.wait(2))
            self.assertEqual(process.returncode, 0)
            self.assertFalse(job.directory.exists())

    def test_close_reaps_shared_encoder_after_wait_timeout_and_drops_queued_job(self):
        manager = self.manager(max_workers=1)
        del manager._render
        running = threading.Event()
        process = Mock(returncode=None)

        def poll():
            running.set()
            return process.returncode

        def wait(timeout):
            if not process.kill.called:
                raise subprocess.TimeoutExpired("fixture", timeout)
            process.returncode = 1
            return 1

        process.poll.side_effect = poll
        process.wait.side_effect = wait
        with patch("media.subprocess.Popen", return_value=process) as launch:
            warm = manager.create("12345678", 25, prefetch=True)
            self.assertTrue(running.wait(2))
            live = manager.create("12345678", 25, start=1.5)
            job = manager.sessions[live["id"]].job
            self.assertIs(job, manager.sessions[warm["id"]].job)
            manager.cancel(warm["id"])
            self.assertFalse(job.stop.is_set())
            process.terminate.assert_not_called()
            queued = manager.create("12345678", 26, prefetch=True)
            manager.close()
            launch.assert_called_once()
            process.kill.assert_called_once()
            self.assertEqual(process.wait.call_count, 2)
            self.assertTrue(job.done.is_set())
            self.assertTrue(manager.sessions[queued["id"]].job.done.is_set())
            self.assertEqual(manager.pending, 0)
            self.assertEqual(self.provider.source.call_count, self.provider.release_source.call_count)
            self.assertFalse(list(manager.root.glob("*.part")))

    def test_final_wait_timeout_with_confirmed_exit_still_cleans_up_once(self):
        manager = self.manager()
        del manager._render
        started = threading.Event()
        process = Mock()

        def poll():
            started.set()
            return 1 if process.kill.called else None

        process.poll.side_effect = poll
        process.wait.side_effect = subprocess.TimeoutExpired("fixture", 3)
        with patch("media.subprocess.Popen", return_value=process):
            session = manager.create("12345678", 25)
            job = manager.sessions[session["id"]].job
            self.assertTrue(started.wait(2))
            manager.close()
            self.provider.release_source.assert_called_once_with(self.source)
            self.assertEqual(process.wait.call_count, 2)
            process.kill.assert_called_once()
            self.assertTrue(job.done.is_set())
            self.assertEqual(job.phase, "cancelled")
            self.assertIsNone(job.future.exception())
            self.assertFalse(job.directory.exists())

    def test_unconfirmed_kill_retains_files_slot_and_same_episode_barrier_until_exit(self):
        manager = self.manager()
        del manager._render
        started, waiting, exited = threading.Event(), threading.Event(), threading.Event()
        process = Mock()

        def poll():
            started.set()
            if process.kill.called and not waiting.is_set():
                waiting.set()
                raise OSError("transient status read failure")
            return 1 if exited.is_set() else None

        process.poll.side_effect = poll
        process.wait.side_effect = subprocess.TimeoutExpired("fixture", 3)
        with patch("media.subprocess.Popen", return_value=process) as launch, ThreadPoolExecutor(1) as pool:
            session = manager.create("12345678", 25)
            job = manager.sessions[session["id"]].job
            try:
                self.assertTrue(started.wait(2))
                manager.cancel(session["id"])
                self.assertTrue(waiting.wait(2))
                self.provider.release_source.assert_not_called()
                self.assertTrue(job.directory.is_dir())
                self.assertFalse(job.done.is_set())
                self.assertFalse(manager.process_slot.acquire(blocking=False))
                retry = manager.create("12345678", 25)
                self.assertIs(manager.sessions[retry["id"]].job.wait_for, job)
                pool.submit(manager.close).result(timeout=2)
                self.assertFalse(job.future.done(), "the original worker must retain ownership")
                self.provider.release_source.assert_not_called()
                launch.assert_called_once()
                segment = job.directory / "seg000000.m4s"
                segment.write_bytes(b"in use")
                restored = self.manager()
                self.assertEqual(segment.read_bytes(), b"in use")
                self.assertEqual((job.directory / "owner").read_text(), _OWNER)
                restored.close()
            finally:
                exited.set()
            self.assertTrue(job.done.wait(2))
            self.assertEqual(manager.pending, 0)
            self.provider.release_source.assert_called_once_with(self.source)
            process.terminate.assert_called_once()
            process.kill.assert_called_once()
            self.assertEqual(process.wait.call_count, 2)
            self.assertFalse(job.directory.exists())
            self.assertTrue(manager.process_slot.acquire(blocking=False))
            manager.process_slot.release()

    @unittest.skipUnless(sys.platform == "win32", "Windows 文件共享锁语义")
    def test_open_windows_playlist_handle_released_after_first_swap(self):
        manager = self.manager()
        held = []
        errors = []
        replace = Path.replace

        def render(job, command):
            self.render(job, command)
            held.append((job.directory / "index.m3u8").open("rb"))

        def swap(path, target):
            try:
                return replace(path, target)
            except PermissionError as error:
                errors.append(error.winerror)
                held[0].close()
                raise

        manager._render = render
        try:
            with patch.object(Path, "replace", swap):
                session = manager.create("12345678", 25)
                self.assertTrue(manager.sessions[session["id"]].job.done.wait(3))
                self.assertEqual(manager.get(session["id"])["phase"], "complete", errors)
                self.assertEqual(len(errors), 1)
                self.assertIn(errors[0], (5, 32, 33))
                self.assertIn(b"#EXT-X-PLAYLIST-TYPE:VOD", manager.read_file(session["id"], "index.m3u8"))
        finally:
            for stream in held:
                stream.close()

    def test_cancelled_middle_retry_does_not_lose_the_first_job_barrier(self):
        manager = self.manager()
        started, release, overlap = threading.Event(), threading.Event(), threading.Event()

        def source(*args, **kwargs):
            if not started.is_set():
                started.set()
                if not release.wait(3):
                    raise AssertionError("source gate not released")
            elif not release.is_set():
                overlap.set()
            return self.source

        self.provider.source.side_effect = source
        try:
            first = manager.create("12345678", 25)
            self.assertTrue(started.wait(2))
            manager.cancel(first["id"])
            middle = manager.create("12345678", 25)
            manager.cancel(middle["id"])
            self.assertTrue(manager.sessions[middle["id"]].job.done.wait(2))
            last = manager.create("12345678", 25)
            self.assertFalse(overlap.wait(.3), "two providers concurrently handling the same episode")
        finally:
            release.set()
        self.assertTrue(manager.sessions[last["id"]].job.done.wait(2))
        self.assertEqual(manager.get(last["id"])["phase"], "complete")
        self.assertEqual(self.provider.source.call_count, 2)

    def test_restart_with_locked_orphan_partial_can_still_play(self):
        first = self.manager()
        first._render = Mock(side_effect=OSError("encoder failed"))
        with patch.object(MediaManager, "_remove", side_effect=PermissionError("busy encoder")):
            initial = first.create("12345678", 25)
            failed = first.sessions[initial["id"]].job
            self.assertTrue(failed.done.wait(2))
            self.assertEqual(failed.phase, "error")
            self.assertIsNone(failed.future.exception())
            self.provider.release_source.assert_called_once_with(self.source)
            partial = failed.directory
            first.close()
            manager = self.manager()
        self.assertTrue(partial.exists())
        session = manager.create("12345678", 25)
        self.assertFalse(session["cached"])
        self.assertTrue(manager.sessions[session["id"]].job.done.wait(2))
        self.assertEqual(manager.get(session["id"])["phase"], "complete")
        manager.close()
        self.manager()
        self.assertFalse(partial.exists())

    def completed(self, manager, episode=25):
        session = manager.create("12345678", episode)
        job = manager.sessions[session["id"]].job
        self.assertTrue(job.done.wait(2))
        self.assertEqual(job.phase, "complete")
        return session, job

    def test_rapid_prewarm_cancellations_cannot_starve_active_playback(self):
        manager = self.manager(cache_bytes=1)
        current, job = self.completed(manager)
        for _ in range(320):
            warm = manager.create("12345678", 25, prefetch=True)
            self.assertIs(manager.sessions[warm["id"]].job, job)
            self.assertEqual(manager.cancel(warm["id"])["phase"], "cancelled")
            self.assertLessEqual(len(manager.sessions), 256)
        self.assertEqual(len(job.refs), 1)
        self.assertEqual(manager.read_file(current["id"], "seg000000.m4s"), b"video")
        self.assertEqual(self.provider.source.call_count, 1)

    def test_full_session_table_reclaims_only_oldest_cancelled_entry(self):
        manager = self.manager()
        current, job = self.completed(manager)
        newer = manager.create("12345678", 25)["id"]
        older = manager.create("12345678", 25)["id"]
        manager.cancel(older)
        manager.cancel(newer)
        for _ in range(253):
            manager.create("12345678", 25)
        self.assertEqual(len(manager.sessions), 256)
        self.assertEqual(manager.get(newer)["phase"], "cancelled")
        self.assertEqual(manager.get(older)["phase"], "cancelled")
        manager.sessions[older].accessed -= 10  # deterministic ordering even on coarse clocks
        manager.create("12345678", 25)
        self.assertNotIn(older, manager.sessions)
        self.assertEqual(manager.cancel(newer)["phase"], "cancelled")
        manager.create("12345678", 25)
        self.assertNotIn(newer, manager.sessions)
        with self.assertRaises(MediaBusy):
            manager.create("12345678", 25)
        self.assertEqual(len(job.refs), 256)
        self.assertEqual(len(manager.sessions), 256)
        self.assertEqual(manager.read_file(current["id"], "seg000000.m4s"), b"video")

    @unittest.skipUnless(sys.platform == "win32", "Windows 文件共享锁语义")
    def test_restart_over_budget_skips_locked_vod_and_evicts_other_idle_entries(self):
        first = self.manager()
        _, locked = self.completed(first)
        _, idle = self.completed(first, 26)
        first.close()
        with (locked.directory / "index.m3u8").open("rb"):
            restored = self.manager(cache_bytes=1)
            self.assertTrue((locked.directory / "complete.json").is_file())
            self.assertFalse(idle.directory.exists())
            claimed, current = self.completed(restored)
            self.assertTrue(claimed["cached"])
            self.assertEqual(restored.read_file(claimed["id"], "seg000000.m4s"), b"video")
        self.assertEqual(restored.cache_status()["bytes"], current.size_bytes)
        restored.cancel(claimed["id"])
        self.assertEqual(restored.cache_status()["bytes"], 0)
        restored.close()
        _, rebuilt = self.completed(self.manager())
        self.assertEqual(rebuilt.directory, locked.directory)

    def test_cleanup_failure_after_rename_keeps_ownership_and_charges_residual_bytes(self):
        first = self.manager()
        _, evicted = self.completed(first)
        _, idle = self.completed(first, 26)
        first.close()
        original = Path.unlink

        def locked_segment(path, *args, **kwargs):
            if path.parent.name.startswith(evicted.key) and path.name == "seg000000.m4s":
                raise PermissionError("reader holds a segment after isolation")
            return original(path, *args, **kwargs)

        with patch.object(Path, "unlink", locked_segment):
            restored = self.manager(cache_bytes=idle.size_bytes)
            leftovers = list(restored.root.glob(evicted.key + ".*.part"))
            self.assertEqual(len(leftovers), 1)
            orphan = leftovers[0]
            self.assertEqual((orphan / "owner").read_text(), _OWNER)
            self.assertFalse(evicted.directory.exists())
            self.assertFalse(idle.directory.exists(), "a locked partial must still count toward the cap")
            self.assertEqual(restored.cache_status()["bytes"], restored._size(orphan))
            active, replacement = self.completed(restored)
            self.assertFalse(active["cached"])
            self.assertEqual(replacement.directory, evicted.directory)
        self.assertEqual(restored.clear_cache()["bytes"], replacement.size_bytes)
        self.assertFalse(orphan.exists())
        self.assertEqual(restored.read_file(active["id"], "seg000000.m4s"), b"video")

    def test_restart_reclaims_interrupted_owned_cache_but_not_unmarked_partials(self):
        first = self.manager()
        _, orphan = self.completed(first)
        first.close()
        (orphan.directory / "complete.json").unlink()
        # Crashes between mkdir and writing the owner must not make this a
        # deletion candidate or block a new unique working directory.
        missing = first.root / (orphan.key + "." + "a" * 16 + ".part")
        missing.mkdir()
        foreign = first.root / (orphan.key + "." + "b" * 16 + ".part")
        foreign.mkdir()
        (foreign / "owner").write_text("unrelated")
        (foreign / "keep.txt").write_text("keep")
        restored = self.manager()
        self.assertFalse(orphan.directory.exists())
        _, replacement = self.completed(restored)
        self.assertEqual(replacement.directory, orphan.directory)
        self.assertTrue(missing.is_dir())
        self.assertEqual((foreign / "keep.txt").read_text(), "keep")

    def test_unmarked_destination_never_blocks_or_is_removed_by_playback(self):
        first = self.manager()
        _, old = self.completed(first)
        first.close()
        (old.directory / "owner").unlink()
        (old.directory / "complete.json").unlink()
        retained = old.directory / "keep.txt"
        retained.write_text("keep")
        restored = self.manager()
        active, replacement = self.completed(restored)
        self.assertNotEqual(replacement.directory, old.directory)
        self.assertEqual(restored.read_file(active["id"], "seg000000.m4s"), b"video")
        restored.cancel(active["id"])
        self.assertEqual(restored.clear_cache()["bytes"], 0)
        self.assertEqual(retained.read_text(), "keep")

    def test_a_deferred_orphan_must_not_delete_the_active_replacement_at_the_same_path(self):
        first = self.manager()
        _, old = self.completed(first)
        first.close()
        (old.directory / "complete.json").unlink()
        with patch.object(Path, "rename", side_effect=PermissionError("held orphan")):
            restored = self.manager()
        # The old handle was released, and the old directory has disappeared
        # before this process got a chance to retry retirement of the stale key.
        old.directory.rename(self.work / "moved-old")
        active, replacement = self.completed(restored)
        self.assertEqual(restored.clear_cache()["bytes"], replacement.size_bytes)
        self.assertEqual(restored.read_file(active["id"], "seg000000.m4s"), b"video")

    def test_locked_metadata_does_not_truncate_owner_and_manual_cleanup_can_retry(self):
        first = self.manager()
        session, unused = self.completed(first)
        first.cancel(session["id"])
        original = Path.rmdir

        def busy_directory(path, *args, **kwargs):
            if path.name.endswith(".part"):
                raise PermissionError("directory temporarily locked")
            return original(path, *args, **kwargs)

        with patch.object(Path, "rmdir", busy_directory):
            status = first.clear_cache()
            leftovers = list(first.root.glob(unused.key + ".*.part"))
            self.assertEqual(len(leftovers), 1)
            self.assertEqual((leftovers[0] / "owner").read_text(), _OWNER)
            self.assertEqual(status["bytes"], len(_OWNER))
        self.assertEqual(first.clear_cache()["bytes"], 0)
        self.assertFalse(leftovers[0].exists())

    def test_queued_cancel_prunes_outside_the_hls_read_lock(self):
        manager = self.manager(max_workers=1)
        active, _ = self.completed(manager)
        second, idle = self.completed(manager, 26)
        manager.cancel(second["id"])
        started, release = threading.Event(), threading.Event()
        clearing, unlock = threading.Event(), threading.Event()
        remove = manager._remove

        def hold_worker(*args, **kwargs):
            started.set()
            self.assertTrue(release.wait(3))
            return self.source

        def slow_remove(path):
            if path == idle.directory:
                clearing.set()
                self.assertTrue(unlock.wait(3))
            return remove(path)

        self.provider.source.side_effect = hold_worker
        running = manager.create("12345678", 27)
        with patch.object(manager, "_remove", side_effect=slow_remove), ThreadPoolExecutor(2) as pool:
            try:
                self.assertTrue(started.wait(2))
                queued = manager.create("12345678", 28)
                manager.limit = 1
                cancellation = pool.submit(manager.cancel, queued["id"])
                self.assertTrue(clearing.wait(2))
                reader = pool.submit(manager.read_file, active["id"], "seg000000.m4s")
                self.assertEqual(reader.result(timeout=.5), b"video")
            finally:
                unlock.set()
                release.set()
            self.assertEqual(cancellation.result(timeout=2)["phase"], "cancelled")
            self.assertTrue(manager.sessions[running["id"]].job.done.wait(2))
            self.assertFalse(idle.directory.exists())

    def _assert_close_handoff(self, automatic):
        old = self.manager()
        current, current_job = self.completed(old, 25)
        target, target_job = self.completed(old, 26)
        current_job.accessed, target_job.accessed = 1.0, 2.0
        original_remove = old._remove
        started, release, renamed = threading.Event(), threading.Event(), threading.Event()
        original_rename = Path.rename

        def paused_remove(path, **kwargs):
            if path == target_job.directory:
                started.set()
                if not release.wait(5):
                    raise AssertionError("close handoff gate was not released")
            return original_remove(path, **kwargs)

        def observed_rename(path, destination):
            if path == target_job.directory:
                renamed.set()
            return original_rename(path, destination)

        if automatic:
            old.limit = current_job.size_bytes
            trigger = lambda: old.cancel(target["id"])
        else:
            old.cancel(target["id"])
            trigger = old.clear_cache

        with patch.object(old, "_remove", side_effect=paused_remove), \
                patch.object(Path, "rename", observed_rename), ThreadPoolExecutor(2) as pool:
            operation = pool.submit(trigger)
            self.assertTrue(started.wait(2))
            self.assertTrue(target_job.evicting)
            pool.submit(old.close).result(timeout=2)
            restored = self.manager()
            adopted = restored.create("12345678", 26)
            self.assertTrue(adopted["cached"])
            self.assertEqual(restored.get(adopted["id"])["phase"], "complete")
            self.assertEqual(restored.read_file(adopted["id"], "seg000000.m4s"), b"video")
            release.set()
            operation.result(timeout=2)
        self.assertFalse(renamed.is_set())
        self.assertEqual(restored.read_file(adopted["id"], "seg000000.m4s"), b"video")

    def test_manual_cleanup_aborts_complete_directory_eviction_after_close_handoff(self):
        self._assert_close_handoff(automatic=False)

    def test_automatic_lru_aborts_complete_directory_eviction_after_close_handoff(self):
        self._assert_close_handoff(automatic=True)

    def _assert_close_waits_for_inflight_rename(self, automatic):
        old = self.manager()
        current, current_job = self.completed(old, 25)
        target, target_job = self.completed(old, 26)
        current_job.accessed, target_job.accessed = 1.0, 2.0
        rename_paused, rename_complete = threading.Event(), threading.Event()
        close_waiting, release = threading.Event(), threading.Event()
        original_rename = Path.rename
        underlying = old._eviction_handoff

        class TrackingHandoff:
            def __enter__(self):
                if rename_paused.is_set():
                    close_waiting.set()
                underlying.acquire()
                return self

            def __exit__(self, *_):
                underlying.release()

        def paused_rename(path, destination):
            target_path = path == target_job.directory
            if target_path:
                rename_paused.set()
                if not release.wait(5):
                    raise AssertionError("in-flight rename gate was not released")
            result = original_rename(path, destination)
            if target_path:
                rename_complete.set()
            return result

        if automatic:
            old.limit = current_job.size_bytes
            trigger = lambda: old.cancel(target["id"])
        else:
            old.cancel(target["id"])
            trigger = old.clear_cache

        with patch.object(old, "_eviction_handoff", TrackingHandoff()), \
                patch.object(Path, "rename", paused_rename), ThreadPoolExecutor(2) as pool:
            operation = pool.submit(trigger)
            try:
                self.assertTrue(rename_paused.wait(2))
                closing = pool.submit(old.close)
                self.assertTrue(close_waiting.wait(2))
                self.assertFalse(closing.done())
                self.assertFalse(rename_complete.is_set())
            finally:
                release.set()
            closing.result(timeout=2)
            operation.result(timeout=2)
        self.assertTrue(rename_complete.is_set())
        self.assertFalse(target_job.directory.exists())

    def test_close_waits_for_manual_eviction_rename_before_returning(self):
        self._assert_close_waits_for_inflight_rename(automatic=False)

    def test_close_waits_for_automatic_lru_rename_before_returning(self):
        self._assert_close_waits_for_inflight_rename(automatic=True)

    def test_close_does_not_wait_for_slow_isolated_part_cleanup(self):
        manager = self.manager()
        current, current_job = self.completed(manager, 25)
        unused, unused_job = self.completed(manager, 26)
        manager.cancel(unused["id"])
        entered, release = threading.Event(), threading.Event()
        original_unlink = Path.unlink

        def paused_unlink(path, *args, **kwargs):
            if path.parent.name.startswith(unused_job.key + ".") and path.name == "seg000000.m4s":
                entered.set()
                if not release.wait(5):
                    raise AssertionError("isolated cleanup gate was not released")
            return original_unlink(path, *args, **kwargs)

        with patch.object(Path, "unlink", paused_unlink), ThreadPoolExecutor(2) as pool:
            clearing = pool.submit(manager.clear_cache)
            self.assertTrue(entered.wait(2))
            try:
                pool.submit(manager.close).result(timeout=2)
            finally:
                release.set()
            clearing.result(timeout=2)
        self.assertTrue(current_job.directory.is_dir())
        self.assertFalse(unused_job.directory.exists())

    def test_completed_future_callback_runs_after_session_reference_is_attached(self):
        manager = self.manager(cache_bytes=1)

        def immediate(fn, *args, **kwargs):
            future = Future()
            try:
                future.set_result(fn(*args, **kwargs))
            except BaseException as error:
                future.set_exception(error)
            return future

        with patch.object(manager.pool, "submit", side_effect=immediate):
            session = manager.create("12345678", 25)
        job = manager.sessions[session["id"]].job
        self.assertEqual(manager.get(session["id"])["phase"], "complete")
        self.assertIs(manager.jobs.get(job.key), job)
        self.assertEqual(manager.read_file(session["id"], "seg000000.m4s"), b"video")

    def test_missing_complete_directory_leaves_index_and_clear_cache_succeeds(self):
        manager = self.manager()
        session, job = self.completed(manager, 25)
        manager.cancel(session["id"])
        for path in job.directory.iterdir():
            path.unlink()
        job.directory.rmdir()

        status = manager.cache_status()
        self.assertEqual((status["bytes"], status["entries"]), (0, 0))
        self.assertNotIn(job.key, manager.jobs)
        self.assertEqual(manager.clear_cache()["bytes"], 0)

        rebuilt = manager.create("12345678", 25)
        self.assertTrue(manager.sessions[rebuilt["id"]].job.done.wait(2))
        self.assertEqual(manager.get(rebuilt["id"])["phase"], "complete")
        self.assertEqual(manager.read_file(rebuilt["id"], "seg000000.m4s"), b"video")

    def test_unverifiable_complete_directory_is_not_deleted_or_counted(self):
        manager = self.manager()
        session, job = self.completed(manager, 25)
        manager.cancel(session["id"])
        (job.directory / "owner").unlink()
        retained = job.directory / "foreign-keep.txt"
        retained.write_bytes(b"keep")

        status = manager.cache_status()
        self.assertEqual((status["bytes"], status["entries"]), (0, 0))
        self.assertNotIn(job.key, manager.jobs)
        cleared = manager.clear_cache()
        self.assertEqual((cleared["bytes"], cleared["entries"]), (0, 0))
        self.assertTrue(job.directory.is_dir())
        self.assertEqual(retained.read_bytes(), b"keep")
