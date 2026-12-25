"""红果桌面本机媒体任务、HLS 分发和有界缓存。

参考：本项目 MediaManager 会话与 FFmpeg EVENT/VOD 缓存约定。
流程：扫描可用缓存 → 满额优先回收已取消租约、同集共用任务 → 单编码槽输出 HLS → 原子发布 VOD 清单
→ 按引用取消与重试 → 只隔离带归属标记的闲置缓存，清理失败的残留继续计入限额。
原工作线程确认编码进程退出后再清理文件，关闭服务只短暂等候。
参数与依赖：服务传入 provider、数据目录、FFmpeg 路径与本机访问凭据；依赖 FastAPI、PyAV。
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import secrets
import stat
import struct
import subprocess
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from fastapi import Body, HTTPException, Query, Request
from fastapi.responses import Response

_FILE = re.compile(r"(?:index\.m3u8|init\.mp4|seg[0-9]{6}\.m4s)")
_KEY = re.compile(r"[0-9a-f]{64}(?:\.part|\.[0-9a-f]{16}\.part)?")
_OWNER = "hongguo-media-v1"
_CACHE_REVISION = 2
_OFFSET_THRESHOLD = 0.5
_QUALITIES = {"auto", "1080p", "720p", "540p", "480p", "360p"}


class MediaBusy(RuntimeError):
    pass


class MediaCancelled(RuntimeError):
    pass


@dataclass
class _Job:
    key: str
    series_id: str
    episode: int
    quality: str
    directory: Path
    duration: float = 0.0
    phase: str = "preparing"
    error: str = ""
    error_code: str = ""
    cached: bool = False
    accessed: float = field(default_factory=time.time)
    refs: set = field(default_factory=set)
    stop: threading.Event = field(default_factory=threading.Event)
    ready: threading.Event = field(default_factory=threading.Event)
    done: threading.Event = field(default_factory=threading.Event)
    process: object = None
    future: object = None
    accept_hevc: bool = False
    delivery: str = ""
    video_codec: str = ""
    size_bytes: int = 0
    evicting: bool = False
    wait_for: object = None
    av_delay: float = 0.0
    av_delayed_track: str = ""


def _mp4_boxes(data, start, end):
    offset = start
    while offset + 8 <= end:
        size, kind = struct.unpack_from(">I4s", data, offset)
        header = 8
        if size == 1:
            if offset + 16 > end:
                return
            size = struct.unpack_from(">Q", data, offset + 8)[0]
            header = 16
        elif size == 0:
            size = end - offset
        if size < header or offset + size > end:
            return
        yield kind, offset + header, offset + size
        offset += size


def _mp4_tracks(init_path):
    """Map MP4 handler type to (track id, media timescale) from an fMP4 init."""
    data = Path(init_path).read_bytes()
    tracks = {}
    for kind, start, end in _mp4_boxes(data, 0, len(data)):
        if kind != b"moov":
            continue
        for child, a, b in _mp4_boxes(data, start, end):
            if child != b"trak":
                continue
            track_id, timescale, handler = None, 0, ""
            for field, c, d in _mp4_boxes(data, a, b):
                if field == b"tkhd":
                    version = data[c]
                    offset = c + (20 if version == 1 else 12)
                    track_id = struct.unpack_from(">I", data, offset)[0]
                elif field == b"mdia":
                    for leaf, x, y in _mp4_boxes(data, c, d):
                        if leaf == b"hdlr":
                            handler = data[x + 8:x + 12].decode("ascii", "ignore")
                        elif leaf == b"mdhd":
                            version = data[x]
                            offset = x + (20 if version == 1 else 12)
                            timescale = struct.unpack_from(">I", data, offset)[0]
            if track_id and timescale and handler:
                tracks[handler] = (track_id, timescale)
    return tracks


def _shift_track_time(directory, handler, delay):
    """Bake an MP4 edit-list offset into fMP4 tfdt values for MSE clients.

    Chromium MSE ignores edit lists in initialization segments, which would
    otherwise drop a video/audio start offset and desynchronize the tracks.
    """
    if not math.isfinite(delay) or delay < _OFFSET_THRESHOLD:
        return False
    tracks = _mp4_tracks(directory / "init.mp4")
    if handler not in tracks:
        return False
    track_id, timescale = tracks[handler]
    delta = round(delay * timescale)
    if delta <= 0:
        return False
    changed_any = False
    for path in sorted(directory.glob("seg*.m4s")):
        data = bytearray(path.read_bytes())
        changed = False
        for kind, start, end in _mp4_boxes(data, 0, len(data)):
            if kind != b"moof":
                continue
            for child, a, b in _mp4_boxes(data, start, end):
                if child != b"traf":
                    continue
                target = False
                for field, c, d in _mp4_boxes(data, a, b):
                    if field == b"tfhd":
                        target = struct.unpack_from(">I", data, c + 4)[0] == track_id
                    elif field == b"tfdt" and target:
                        version = data[c]
                        if version == 1:
                            value = struct.unpack_from(">Q", data, c + 4)[0] + delta
                            struct.pack_into(">Q", data, c + 4, value)
                        else:
                            value = struct.unpack_from(">I", data, c + 4)[0] + delta
                            struct.pack_into(">I", data, c + 4, value)
                        changed = True
        if changed:
            path.write_bytes(bytes(data))
            changed_any = True
    return changed_any


@dataclass
class _Session:
    id: str
    job: _Job
    cancelled: bool = False
    accessed: float = field(default_factory=time.time)


class MediaManager:
    """一个源只处理一次；会话是引用，取消一个会话不会打断其它引用。"""

    def __init__(self, provider, data_dir, ffmpeg_path, token, *,
                 max_workers=4, max_pending=16, cache_bytes=4 * 1024**3):
        self.provider = provider
        self.root = Path(data_dir).resolve() / "media-cache"
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink():
            raise ValueError("媒体缓存目录不能是符号链接")
        self.ffmpeg_path = str(Path(ffmpeg_path).resolve())
        self.token = str(token)
        if not self.token:
            raise ValueError("媒体访问凭据不能为空")
        self.guard = threading.RLock()
        self._idle = threading.Condition(self.guard)
        self.cache_maintenance = threading.Lock()
        # Serializes only the short decision-and-rename step for a complete
        # cache directory. close() waits here so no old maintenance can move a
        # complete episode away after a replacement manager starts serving it.
        self._eviction_handoff = threading.Lock()
        self._deferred = {}  # Unindexed, owned residue: path -> (bytes, next cleanup attempt).
        self.jobs = {}
        self.sessions = {}
        self.closed = False
        self.pending = 0
        self.process_slot = threading.BoundedSemaphore(1)
        self.max_pending = max(1, int(max_pending))
        self.limit = max(1, int(cache_bytes))
        try:
            settings = json.loads((self.root / "settings.json").read_text(encoding="utf-8"))
            limit = int(settings.get("limit", self.limit)) if isinstance(settings, dict) else self.limit
            if 0 < limit <= 64 * 1024**3:
                self.limit = limit
        except (OSError, ValueError, TypeError):
            pass
        self.pool = ThreadPoolExecutor(max_workers=max(1, min(4, int(max_workers))),
                                       thread_name_prefix="hongguo-media")
        self._load_cache()

    def _ownership_state(self, path):
        """Classify a cache path without treating an unverifiable entry as ours."""
        if path.parent != self.root or not _KEY.fullmatch(path.name):
            return "foreign"
        try:
            directory = path.lstat()
        except FileNotFoundError:
            return "missing"
        except OSError:
            return "busy"
        if not stat.S_ISDIR(directory.st_mode) or (
                getattr(directory, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return "foreign"
        try:
            marker = path / "owner"
            info = marker.lstat()
        except FileNotFoundError:
            return "foreign"
        except OSError:
            return "busy"
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != len(_OWNER):
            return "foreign"
        try:
            return "owned" if marker.read_bytes() == _OWNER.encode("ascii") else "foreign"
        except FileNotFoundError:
            return "foreign"
        except OSError:
            return "busy"

    def _owned(self, path):
        try:
            return self._ownership_state(path) == "owned"
        except OSError:
            return False

    def _partial(self, key):
        return self.root / f"{key}.{uuid.uuid4().hex[:16]}.part"

    @staticmethod
    def _claim_owner(marker):
        # Windows denies renaming a parent directory while this file is
        # open without DELETE sharing. POSIX needs an explicit advisory lock.
        if os.name == "posix":
            import fcntl
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _defer_cleanup(self, path):
        size = self._size(path)
        with self.guard:
            self._deferred[path] = (size, time.monotonic() + 30)
        return size

    def _isolate(self, path, *, orphan=False):
        if not self._owned(path):
            raise PermissionError("无法确认媒体缓存的归属")
        # A locked Windows directory must either remain intact or cease to
        # be a cache hit before its first file is removed. Crashed workers may
        # still hold handles on their .part folders at the next startup.
        if orphan or not path.name.endswith(".part"):
            isolated = self._partial(path.name[:64])
            if os.name == "posix":
                with (path / "owner").open("rb") as owner:
                    self._claim_owner(owner)
                    path = path.rename(isolated)
            else:
                path = path.rename(isolated)
        return path

    def _delete_isolated(self, path):
        try:
            marker = path / "owner"
            # FFmpeg outputs a flat directory. Never recurse; keep proof of
            # ownership through any interruption or sharing failure.
            for item in path.iterdir():
                if item != marker:
                    item.unlink()
            directory = path.lstat()
            marker.unlink()
            try:
                path.rmdir()
            except OSError:
                if os.path.samestat(directory, path.lstat()):
                    with marker.open("x", encoding="ascii") as file:
                        file.write(_OWNER)
                raise
        except OSError:
            return self._defer_cleanup(path)
        return 0

    def _remove(self, path, *, orphan=False):
        if not path.name.endswith(".part"):
            # A replacement service may take over complete cache directories
            # as soon as close() returns. Serialize the closed check with the
            # rename that removes this path from that discoverable namespace,
            # then allow only the isolated .part cleanup to run afterwards.
            closed = False
            with self._eviction_handoff:
                with self.guard:
                    if self.closed:
                        closed = True
                if not closed:
                    path = self._isolate(path, orphan=orphan)
            if closed:
                return self._size(path)
        else:
            path = self._isolate(path, orphan=orphan)
        return self._delete_isolated(path)

    def _discard_orphan(self, path):
        try:
            self._remove(path, orphan=True)
        except OSError:
            if self._owned(path):
                self._defer_cleanup(path)
                return
        with self.guard:
            self._deferred.pop(path, None)

    def _load_cache(self):
        for path in self.root.iterdir():
            if not self._owned(path):
                continue
            try:
                if path.name.endswith(".part"):
                    # A previous FFmpeg process or scanner may still hold a file
                    # on Windows. Unavailable partials never serve as cache hits.
                    self._discard_orphan(path)
                    continue
                metadata = json.loads((path / "complete.json").read_text(encoding="utf-8"))
                if not isinstance(metadata, dict) or metadata.get("owner") != _OWNER:
                    continue
                if metadata.get("cacheRevision") != _CACHE_REVISION:
                    # Older versions could preserve a source edit-list offset that
                    # Chromium MSE ignores; rebuild such cached episodes once.
                    self._discard_orphan(path)
                    continue
                if not all((path / name).is_file() for name in
                           ("index.m3u8", "init.mp4", "seg000000.m4s")):
                    self._discard_orphan(path)
                    continue
                job = _Job(path.name, metadata["seriesId"], int(metadata["episode"]),
                           metadata["quality"], path, phase="complete", cached=True,
                           accessed=(path / "complete.json").stat().st_mtime)
                job.duration = float(metadata.get("duration") or 0)
                job.delivery = str(metadata.get("delivery") or "transcode")
                job.video_codec = str(metadata.get("videoCodec") or "h264")
                if not job.duration:
                    text = (path / "index.m3u8").read_text(encoding="utf-8")
                    if "#EXT-X-ENDLIST" in text:
                        job.duration = sum(float(value) for value in re.findall(r"^#EXTINF:([0-9.]+),", text, re.MULTILINE))
                job.size_bytes = self._size(path)
                job.ready.set()
                job.done.set()
                self.jobs[job.key] = job
            except (FileNotFoundError, ValueError, TypeError, KeyError):
                # A previous interrupted in-place cleanup may have removed
                # complete.json but left a verified owner and some fragments.
                self._discard_orphan(path)
            except OSError:
                continue
        self._prune()

    @staticmethod
    def _identity(series_id, episode, quality, start):
        sid = str(series_id)
        if not re.fullmatch(r"[0-9]{8,24}", sid):
            raise ValueError("剧集标识不合法")
        if isinstance(episode, bool) or int(episode) != float(episode) or not 1 <= int(episode) <= 100000:
            raise ValueError("集号不合法")
        quality = str(quality or "auto").lower()
        if quality not in _QUALITIES:
            raise ValueError("清晰度不合法")
        if not math.isfinite(float(start)) or float(start) < 0:
            raise ValueError("播放位置不合法")
        return sid, int(episode), quality

    def create(self, series_id, episode, quality="auto", start=0,
               prefetch=False, base_url="", accept_hevc=False):
        sid, episode, quality = self._identity(series_id, episode, quality, start)
        if not isinstance(accept_hevc, bool):
            raise ValueError("解码能力参数不合法")
        # 从零处理整集，拖动/回看由 HLS 客户端完成，起播位置不拆出第二份缓存。
        profile = ":hevc" if accept_hevc else ""
        key = hashlib.sha256(f"{_OWNER}:{sid}:{episode}:{quality}{profile}".encode()).hexdigest()
        with self.guard:
            if self.closed:
                raise MediaBusy("媒体服务已关闭")
            self._expire_sessions()
            reclaim = None
            if len(self.sessions) >= 256:
                # Cancelled entries only support late status reads and repeated
                # cancellation. Under pressure keep every live lease instead.
                reclaim = min((s for s in self.sessions.values() if s.cancelled),
                              key=lambda s: s.accessed, default=None)
                if reclaim is None:
                    raise MediaBusy("打开的播放会话过多")
            job = self.jobs.get(key)
            future_to_watch = None
            if job is not None and job.evicting:
                raise MediaBusy("媒体缓存正在清理，请稍后重试")
            previous = None
            if job is not None and job.phase in ("error", "cancelled"):
                if not job.done.is_set():
                    # A cancelled task can still be unwinding an upstream read or
                    # encoder process. Start a distinct replacement job instead
                    # of rejecting an immediate retry for the same episode; the
                    # replacement waits for the old task to finish, and both use
                    # separate .part directories so cleanup cannot cross.
                    previous = job
                job = None
            if job is None:
                if self.pending >= self.max_pending:
                    raise MediaBusy("媒体队列已满，请稍后重试")
                directory = self._partial(key)
                job = _Job(key, sid, episode, quality, directory, accept_hevc=accept_hevc,
                           wait_for=previous)
                self.jobs[key] = job
                self.pending += 1
                job.future = self.pool.submit(self._run, job)
                future_to_watch = job.future
            else:
                job.cached = True
            identifier = uuid.uuid4().hex
            session = _Session(identifier, job)
            if reclaim is not None:
                self.sessions.pop(reclaim.id, None)
            self.sessions[identifier] = session
            job.refs.add(identifier)
            job.accessed = time.time()
            view = self._view(session, base_url)
        if future_to_watch is not None:
            # Future may already be complete; attach after the session/ref exists
            # and outside the management lock so pruning cannot evict it.
            future_to_watch.add_done_callback(
                lambda future, task=job: self._finished(task, future))
        return view

    def _expire_sessions(self):
        now = time.time()
        for identifier, session in list(self.sessions.items()):
            # 客户端异常退出而未 DELETE 的引用也能回收；播放/清单/轮询都会续租。
            if now - session.accessed > 900:
                self._release(session)
                self.sessions.pop(identifier, None)
            elif session.cancelled and now - session.accessed > 60:
                self.sessions.pop(identifier, None)

    def _view(self, session, base_url=""):
        job = session.job
        out = {"id": session.id,
               "url": (base_url.rstrip("/") + f"/media/session/{session.id}/index.m3u8"
                       + "?token=" + quote(self.token, safe="")),
               "phase": "cancelled" if session.cancelled else job.phase,
               "cached": job.cached, "quality": job.quality}
        if job.error and not session.cancelled:
            out["error"] = job.error
            if job.error_code:
                out["errorCode"] = job.error_code
        if job.duration > 0:
            out["duration"] = job.duration
        if job.delivery:
            out["delivery"] = job.delivery
            out["videoCodec"] = job.video_codec
        return out

    def get(self, identifier, base_url=""):
        with self.guard:
            session = self.sessions.get(identifier)
            if session is None:
                raise KeyError(identifier)
            session.accessed = session.job.accessed = time.time()
            return self._view(session, base_url)

    def _release(self, session):
        if session.cancelled:
            return
        session.cancelled = True
        session.accessed = time.time()
        job = session.job
        job.refs.discard(session.id)
        if not job.refs and job.done.is_set() and job.phase in ("error", "cancelled"):
            if self.jobs.get(job.key) is job:
                self.jobs.pop(job.key)
        if not job.refs and job.phase not in ("complete", "error", "cancelled"):
            # _render observes stop and reaps its child while owning process_slot.
            # Never wait for a child process under the shared HLS reader lock.
            job.stop.set()
            job.phase = "cancelled"
            job.ready.set()
            # A retry cancelled before its predecessor finished did not start
            # work. Keep that predecessor as the barrier for the next retry.
            previous = job.wait_for
            if previous is not None and not previous.done.is_set() and self.jobs.get(job.key) is job:
                self.jobs[job.key] = previous
            if job.future is not None:
                job.future.cancel()

    def cancel(self, identifier):
        with self.guard:
            session = self.sessions.get(identifier)
            if session is None:
                raise KeyError(identifier)
            self._release(session)
            result = self._view(session)
        self._prune()
        return result

    @staticmethod
    def _terminate(process):
        def exited():
            try:
                return process.poll() is not None
            except OSError:
                return False  # A failed status query is not confirmation either.

        if exited():
            return
        try:
            process.terminate()
            process.wait(timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            try:
                process.kill()
                process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                # A timeout is not proof of exit. Keep ownership of the encoder
                # slot, input and output on this worker until the child is gone.
                while not exited():
                    time.sleep(.25)

    def _command(self, source, directory):
        return [self.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                "-threads", "2", "-filter_threads", "1",
                "-i", source.as_posix(), "-map", "0:v:0", "-map", "0:a?",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-threads", "2",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-ac", "2",
                "-force_key_frames", "expr:gte(t,n_forced*2)", "-sc_threshold", "0",
                "-hls_time", "2", "-hls_list_size", "0", "-hls_playlist_type", "event",
                "-hls_segment_type", "fmp4", "-hls_fmp4_init_filename", "init.mp4",
                "-hls_segment_filename", (directory / "seg%06d.m4s").as_posix(),
                "-hls_flags", "independent_segments+temp_file", (directory / "index.m3u8").as_posix()]

    def _delivery_command(self, source, job):
        # Hardware HEVC support is checked by the actual renderer, never guessed from a CPU name.
        codec, audio, pixel_format = "", "", ""
        video_start = audio_start = 0.0
        try:
            import av
            with av.open(str(source)) as container:
                video = container.streams.video[0]
                codec = video.codec_context.name
                pixel_format = video.codec_context.format.name
                audio_stream = container.streams.audio[0] if container.streams.audio else None
                audio = audio_stream.codec_context.name if audio_stream is not None else ""
                if video.start_time is not None:
                    video_start = float(video.start_time * video.time_base)
                if audio_stream is not None and audio_stream.start_time is not None:
                    audio_start = float(audio_stream.start_time * audio_stream.time_base)
        except Exception:
            pass
        offset = video_start - audio_start
        if math.isfinite(offset) and abs(offset) >= _OFFSET_THRESHOLD:
            # Chromium MSE ignores MP4 edit lists. Preserve a source's large
            # start offset by baking it into the later track's fMP4 tfdt.
            job.av_delay = abs(offset)
            job.av_delayed_track = "vide" if offset > 0 else "soun"
        copy_video = pixel_format == "yuv420p" and (codec == "h264" or codec == "hevc" and job.accept_hevc)
        job.delivery = "remux" if copy_video else "transcode"
        job.video_codec = codec if copy_video else "h264"
        command = self._command(source, job.directory)
        if copy_video:
            start, end = command.index("-c:v"), command.index("-hls_time")
            options = ["-c:v", "copy"]
            if codec == "hevc": options.extend(["-tag:v", "hvc1"])
            options.extend(["-c:a", "copy"] if audio in ("", "aac") else ["-c:a", "aac", "-b:a", "128k", "-ac", "2"])
            command[start:end] = options
        return command

    def _render(self, job, command):
        # Downloads can overlap. Only one conversion owns decoder/encoder memory at a time.
        while not self.process_slot.acquire(timeout=.05):
            if job.stop.is_set(): raise MediaCancelled()
        try:
            if job.stop.is_set(): raise MediaCancelled()
            with (job.directory / "encode.log").open("wb") as errors:
                process = subprocess.Popen(command, cwd=job.directory,
                                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=errors,
                                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
                                           | getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
                with self.guard: job.process = process
                while process.poll() is None:
                    if job.stop.wait(.05):
                        raise MediaCancelled()
                    if not job.av_delay:
                        self._mark_ready(job)
                if job.stop.is_set(): raise MediaCancelled()
                if process.returncode != 0: raise RuntimeError("视频转换失败")
        finally:
            # Exactly one owner performs the terminate/kill sequence.
            try:
                if job.process is not None:
                    self._terminate(job.process)
            finally:
                self.process_slot.release()

    def _run(self, job):
        source = None
        try:
            if job.wait_for is not None:
                while not job.wait_for.done.wait(.05):
                    if job.stop.is_set():
                        raise MediaCancelled()
                job.wait_for = None
            if job.stop.is_set():
                raise MediaCancelled()
            source = Path(self.provider.source(job.series_id, job.episode, job.quality,
                                                cancelled=job.stop.is_set))
            if job.stop.is_set():
                raise MediaCancelled()
            if not source.is_file():
                raise FileNotFoundError("视频源不存在")
            # 整集源已落盘，读容器头即可知道真实总时长；不等待HLS完整编码。
            job.duration = self._source_duration(source, job)
            job.directory.mkdir(exist_ok=False)
            # Keep the live encoder's claim even if close() has returned and
            # the new manager has begun scanning this same cache directory.
            with (job.directory / "owner").open("xb") as owner:
                self._claim_owner(owner)
                owner.write(_OWNER.encode("ascii"))
                owner.flush()
                self._render(job, self._delivery_command(source, job))
            if job.av_delay and job.av_delayed_track:
                if not _shift_track_time(job.directory, job.av_delayed_track, job.av_delay):
                    raise RuntimeError("音画时间轴校正失败")
            manifest = job.directory / "index.m3u8"
            text = manifest.read_text(encoding="utf-8")
            if "#EXT-X-ENDLIST" not in text or not self._mark_ready(job):
                raise RuntimeError("没有生成完整的视频片段")
            # A ready session can already be serving this playlist. Never
            # truncate it in place; serialize just the swap with local readers.
            pending = job.directory / "index.m3u8.vod"
            pending.write_text(text.replace("#EXT-X-PLAYLIST-TYPE:EVENT",
                                            "#EXT-X-PLAYLIST-TYPE:VOD"), encoding="utf-8")
            self._publish(job, lambda: pending.replace(manifest), replacing_file=True)
            if not job.duration:
                job.duration = sum(float(value) for value in re.findall(r"^#EXTINF:([0-9.]+),", text, re.MULTILINE))
            metadata = {"owner": _OWNER, "seriesId": job.series_id,
                        "episode": job.episode, "quality": job.quality, "duration": job.duration,
                        "delivery": job.delivery, "videoCodec": job.video_codec,
                        "cacheRevision": _CACHE_REVISION}
            (job.directory / "complete.json").write_text(json.dumps(metadata), encoding="utf-8")
            self._promote(job)
        except Exception as error:
            with self.guard:
                job.phase = "cancelled" if job.stop.is_set() or isinstance(error, MediaCancelled) else "error"
                # 不把 CDN 凭据、绝对路径或供应商响应内容返回给界面。
                if job.phase == "error":
                    messages = {
                        "UPSTREAM_TIMEOUT": "手机播放接口连接超时，请稍后重试",
                        "UPSTREAM_UNAVAILABLE": "手机播放接口暂时不可用，请稍后重试",
                        "MEDIA_SOURCE_EMPTY": "手机接口没有返回这集的播放地址，请稍后重试",
                        "MEDIA_ACCESS_RESTRICTED": "账号暂未开放这集的播放权限，已保留当前进度",
                        "MEDIA_DOWNLOAD_FAILED": "各播放线路暂时连接失败，请稍后重试",
                        "MEDIA_CODEC_UNSUPPORTED": "这集暂未取得兼容片源，请重试或更换画质",
                        "MEDIA_DECRYPT_FAILED": "这集片源暂时无法解码，请更换画质重试",
                        "ACCOUNT_CHANGED": "账号已切换，请重新选择剧集播放",
                    }
                    code = str(getattr(error, "code", "") or "")
                    job.error_code = code if code in messages else ""
                    job.error = messages.get(code, "视频准备暂时失败，请稍后重试")
            if job.directory.name.endswith(".part"):
                try:
                    self._remove(job.directory)
                except OSError:
                    pass  # A locked partial stays isolated until the next startup sweep.
        finally:
            if source is not None:
                release = getattr(self.provider, "release_source", None)
                if callable(release):
                    try:
                        release(source)
                    except Exception:
                        pass
            job.ready.set()

    def _source_duration(self, source, job):
        try:
            import av
            with av.open(str(source)) as container:
                values = [float(container.duration or 0) / av.time_base]
                values.extend(float(stream.duration * stream.time_base) for stream in container.streams
                              if stream.duration and stream.time_base)
                duration = max(values, default=0)
                if math.isfinite(duration) and 0 < duration <= 86400:
                    return duration
        except Exception:
            pass
        # 部分容器没有duration；SDK剧集元数据是独立的可信来源。
        detail = getattr(self.provider, "detail_core", None) or getattr(self.provider, "detail", None)
        if callable(detail):
            try:
                episode = next(item for item in detail(job.series_id)["episodes"] if item["index"] == job.episode)
                duration = float(episode.get("duration") or 0)
                if math.isfinite(duration) and 0 < duration <= 86400:
                    return duration
            except Exception:
                pass
        return 0.0  # 未知时不拿当前片段长度冒充整集时长。

    def _promote(self, job):
        # FFmpeg has finished and metadata is written. Completed directories are
        # immutable; measure once without preventing the current HLS read.
        size_bytes = self._size(job.directory)
        destination = self.root / job.key

        def move():
            # A foreign or locked orphan at the canonical key is not ours to
            # overwrite. Serve the unique working copy, still subject to LRU.
            if destination not in self._deferred and not os.path.lexists(destination):
                job.directory.rename(destination)
                job.directory = destination
            job.size_bytes = size_bytes
            job.phase = "complete"
            job.accessed = time.time()

        self._publish(job, move)

    def _publish(self, job, operation, *, replacing_file=False):
        """Windows 扫描/读句柄短暂未分享 DELETE 时，保留完整产物等待其释放。"""
        # Replacing an existing file held open by Windows readers can report
        # access denied (5); renaming a directory must still fail fast on 5.
        retryable = (5, 32, 33) if replacing_file else (32, 33)
        deadline = time.monotonic() + 1.0
        while True:
            with self.guard:
                if job.stop.is_set():
                    raise MediaCancelled()
                try:
                    operation()
                    return
                except PermissionError as error:
                    if getattr(error, "winerror", None) not in retryable or time.monotonic() >= deadline:
                        raise
            # 等待期间不占管理锁，manifest可继续读取，取消可以立即生效。
            if job.stop.wait(min(0.05, max(0, deadline - time.monotonic()))):
                raise MediaCancelled()

    def _mark_ready(self, job):
        with self.guard:
            exists = all((job.directory / name).is_file() for name in
                         ("index.m3u8", "init.mp4", "seg000000.m4s"))
            if exists and not job.stop.is_set():
                if job.phase == "preparing":
                    job.phase = "ready"
                job.ready.set()
            return exists

    def _finished(self, job, future):
        with self.guard:
            self.pending -= 1
            if future.cancelled():
                job.phase = "cancelled"
                job.ready.set()
            job.done.set()
            if job.phase in ("error", "cancelled") and not job.refs and self.jobs.get(job.key) is job:
                self.jobs.pop(job.key)
            if not self.pending:
                self._idle.notify_all()
        # Future.cancel() invokes callbacks synchronously under _release's
        # outer guard. Its caller prunes after dropping that lock.
        if not self.closed and not future.cancelled():
            self._prune()

    @staticmethod
    def _size(directory):
        try:
            return sum(path.stat().st_size for path in directory.iterdir()
                       if path.is_file() and not path.is_symlink())
        except OSError:
            return 0

    def _prune(self, clear=False):
        # Disk cleanup must never hold the lock used by active HLS reads. A
        # second routine prune may skip this pass; an explicit clear waits for
        # prior maintenance without blocking playback.
        if not self.cache_maintenance.acquire(blocking=clear):
            return
        try:
            with self.guard:
                now = time.monotonic()
                # Keep each path reserved through cleanup so a concurrent
                # promotion can never reuse a directory due for deletion.
                due = [path for path, (_, retry) in self._deferred.items() if clear or now >= retry]
            for path in due:
                self._discard_orphan(path)
            with self.guard:
                self._expire_sessions()
                jobs = [] if self.closed else [
                    job for job in self.jobs.values() if job.phase == "complete"]
            # Externally removed or unverifiable entries must leave the index
            # even when the remaining cache is below its cap. Never delete an
            # unowned directory; merely stop claiming and counting it.
            for job in jobs:
                with self.guard:
                    if self.closed or self.jobs.get(job.key) is not job or job.refs:
                        continue
                state = self._ownership_state(job.directory)
                if state not in ("missing", "foreign"):
                    continue
                with self.guard:
                    if self.jobs.get(job.key) is job and not job.refs:
                        self.jobs.pop(job.key, None)
            with self.guard:
                jobs = [] if self.closed else sorted(
                    (job for job in self.jobs.values() if job.phase == "complete"),
                    key=lambda item: item.accessed)
                total = sum(job.size_bytes for job in jobs) + sum(
                    size for size, _ in self._deferred.values())
            for job in jobs:
                with self.guard:
                    if self.closed:
                        break
                    if not clear and total <= self.limit:
                        break
                    if self.jobs.get(job.key) is not job or job.refs:
                        continue
                    # Do not grant a new lease while its files are disappearing.
                    # The caller receives the existing retryable MEDIA_BUSY.
                    job.evicting = True
                try:
                    remaining = self._remove(job.directory)
                    with self.guard:
                        if self.jobs.get(job.key) is job:
                            self.jobs.pop(job.key)
                        total -= job.size_bytes - (remaining or 0)
                except OSError:
                    state = self._ownership_state(job.directory)
                    if state in ("missing", "foreign"):
                        with self.guard:
                            if self.jobs.get(job.key) is job:
                                self.jobs.pop(job.key, None)
                            total -= job.size_bytes
                        continue
                    # No rename: this entry still exists and remains charged.
                    # Continue looking for other idle entries under pressure.
                    if clear:
                        raise
                finally:
                    with self.guard:
                        job.evicting = False
        finally:
            self.cache_maintenance.release()

    def cache_status(self):
        self._prune()
        with self.guard:
            jobs = [job for job in self.jobs.values()
                    if job.phase in ("preparing", "ready", "complete")]
            growing = [(job.key, job.directory) for job in jobs if job.phase != "complete"]
        # In-progress segments still grow. Sample them outside the session lock,
        # and prefer the recorded final size if promotion finished meanwhile.
        sizes = {key: self._size(directory) for key, directory in growing}
        with self.guard:
            current = [job for job in jobs if self.jobs.get(job.key) is job
                       and job.phase in ("preparing", "ready", "complete")]
            residual = sum(size for size, _ in self._deferred.values())
            return {"bytes": residual + sum(job.size_bytes if job.phase == "complete" else sizes.get(job.key, 0)
                                            for job in current),
                    "limit": self.limit,
                    "entries": sum(job.phase == "complete" for job in current),
                    "active": sum(bool(job.refs) for job in current)}

    def clear_cache(self):
        self._prune(clear=True)
        return self.cache_status()

    def set_cache_gb(self, cache_gb):
        value = float(cache_gb)
        if not math.isfinite(value) or not 0.25 <= value <= 64:
            raise ValueError("缓存容量应为 0.25–64 GB")
        with self.guard:
            self.limit = int(value * 1024**3)
            target = self.root / "settings.json"
            pending = self.root / "settings.json.part"
            pending.write_text(json.dumps({"limit": self.limit}), encoding="utf-8")
            pending.replace(target)
        return self.cache_status()

    def read_file(self, identifier, filename, wait_seconds=15):
        if not _FILE.fullmatch(filename):
            raise HTTPException(404, "媒体文件不存在")
        deadline = time.monotonic() + wait_seconds
        while True:
            with self.guard:
                session = self.sessions.get(identifier)
                if session is None or session.cancelled:
                    raise HTTPException(404, "播放会话已结束")
                job = session.job
                session.accessed = job.accessed = time.time()
                if job.phase in ("error", "cancelled"):
                    raise HTTPException(410, job.error or "播放任务已取消")
                path = job.directory / filename
                if not path.is_symlink() and path.is_file():
                    data = path.read_bytes()
                    if filename == "index.m3u8":
                        return self._manifest(data.decode("utf-8")).encode("utf-8")
                    return data
                if job.phase == "complete":
                    raise HTTPException(404, "媒体片段不存在")
            if time.monotonic() >= deadline:
                raise HTTPException(503, "视频仍在准备", headers={"Retry-After": "1"})
            job.ready.wait(min(0.1, max(0, deadline - time.monotonic())))
            if job.ready.is_set():
                time.sleep(0.05)

    def _manifest(self, text):
        suffix = "?token=" + quote(self.token, safe="")

        def uri(match):
            name = match.group(1)
            if not _FILE.fullmatch(name) or name == "index.m3u8":
                raise HTTPException(500, "媒体索引格式不正确")
            return 'URI="' + name + suffix + '"'

        lines = []
        for line in text.splitlines():
            if line and not line.startswith("#"):
                if not _FILE.fullmatch(line) or line == "index.m3u8":
                    raise HTTPException(500, "媒体索引格式不正确")
                line += suffix
            else:
                line = re.sub(r'URI="([^"]+)"', uri, line)
            lines.append(line)
        return "\n".join(lines) + "\n"

    def close(self):
        with self.guard:
            if self.closed:
                return
            self.closed = True
            for session in list(self.sessions.values()):
                self._release(session)
        self.pool.shutdown(wait=False, cancel_futures=True)
        with self._idle:
            # Never block close indefinitely on a child or provider that has
            # not exited. Its original worker still owns the cleanup.
            self._idle.wait_for(lambda: not self.pending, timeout=1.0)
        with self._eviction_handoff:
            # Wait only for an in-flight complete-directory rename, never for
            # the slower .part cleanup or a fresh maintenance pass.
            pass


def mount_media(app, manager):
    @app.post("/media/session")
    def create_session(request: Request, body: dict = Body(...)):
        try:
            return manager.create(body.get("seriesId"), body.get("episode"),
                                  body.get("quality", "auto"), body.get("start", 0),
                                  bool(body.get("prefetch", False)), str(request.base_url), body.get("acceptHevc", False))
        except (ValueError, TypeError, OverflowError) as error:
            raise HTTPException(400, str(error)) from None
        except MediaBusy as error:
            raise HTTPException(429, {"error": {"code": "MEDIA_BUSY", "message": str(error)}},
                                headers={"Retry-After": "1"}) from None

    @app.get("/media/session/{identifier}")
    def get_session(identifier: str, request: Request):
        try:
            return manager.get(identifier, str(request.base_url))
        except KeyError:
            raise HTTPException(404, {"error": {"code": "MEDIA_SESSION_EXPIRED",
                                               "message": "播放会话已过期，请重新连接"}}) from None

    @app.delete("/media/session/{identifier}")
    def cancel_session(identifier: str):
        try:
            return manager.cancel(identifier)
        except KeyError:
            raise HTTPException(404, "播放会话不存在") from None

    @app.get("/media/session/{identifier}/{filename:path}")
    def media_file(identifier: str, filename: str, token: str = Query("")):
        if not secrets.compare_digest(str(token), manager.token):
            raise HTTPException(401, "媒体访问凭据不正确")
        data = manager.read_file(identifier, filename)
        mime = "application/vnd.apple.mpegurl" if filename.endswith(".m3u8") else "video/mp4"
        return Response(data, media_type=mime, headers={"Cache-Control": "no-store"})

    @app.get("/media/cache")
    def cache_status():
        return manager.cache_status()

    @app.post("/media/cache/clear")
    def clear_cache():
        return manager.clear_cache()

    @app.post("/media/cache/settings")
    def cache_settings(body: dict = Body(...)):
        try:
            return manager.set_cache_gb(body.get("cacheGB"))
        except (ValueError, TypeError, OverflowError) as error:
            raise HTTPException(400, str(error)) from None

    return manager
