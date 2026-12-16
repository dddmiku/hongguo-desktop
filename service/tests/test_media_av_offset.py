"""fMP4 edit-list bake and cache revision regression for Chromium MSE."""
import hashlib
import json
import shutil
import struct
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from media import MediaManager, _CACHE_REVISION, _OWNER, _mp4_tracks, _shift_track_time

ROOT = Path(__file__).resolve().parents[2]
FFMPEG = ROOT / "runtime" / "ffmpeg.exe"


def box(kind, payload):
    return struct.pack(">I4s", len(payload) + 8, kind) + payload


def full_box(kind, version, flags, payload):
    return box(kind, struct.pack(">I", (version << 24) | flags) + payload)


def track(track_id, handler, timescale):
    tkhd = full_box(b"tkhd", 0, 0, b"\0" * 8 + struct.pack(">I", track_id) + b"\0" * 60)
    mdhd = full_box(b"mdhd", 0, 0, b"\0" * 8 + struct.pack(">I", timescale) + b"\0" * 8)
    hdlr = full_box(b"hdlr", 0, 0, b"\0" * 4 + handler.encode() + b"\0" * 12)
    return box(b"trak", tkhd + box(b"mdia", mdhd + hdlr))


def make_init(path):
    path.mkdir(parents=True, exist_ok=True)
    (path / "init.mp4").write_bytes(box(b"ftyp", b"iso6\0\0\0\0") + box(
        b"moov", track(1, "vide", 12800) + track(2, "soun", 44100)))


def traf(track_id, base_time, version=1):
    tfhd = full_box(b"tfhd", 0, 0x020000, struct.pack(">I", track_id))
    if version == 1:
        tfdt = full_box(b"tfdt", 1, 0, struct.pack(">Q", base_time))
    else:
        tfdt = full_box(b"tfdt", 0, 0, struct.pack(">I", base_time))
    return box(b"traf", tfhd + tfdt)


def read_tfdt(path):
    data = path.read_bytes()
    values = {}
    i = 0
    while True:
        j = data.find(b"tfhd", i)
        if j < 0:
            break
        track_id = struct.unpack_from(">I", data, j + 8)[0]
        k = data.find(b"tfdt", j)
        version = data[k + 4]
        offset = k + 8
        value = struct.unpack_from(">Q" if version == 1 else ">I", data, offset)[0]
        values[track_id] = value
        i = offset + (8 if version == 1 else 4)
    return values


class MediaAvOffsetTests(unittest.TestCase):
    def setUp(self):
        self.work = ROOT / "_work/media-av-offset-tests" / uuid.uuid4().hex
        self.work.mkdir(parents=True)

    def tearDown(self):
        shutil.rmtree(self.work)

    def test_bakes_large_video_edit_list_offset_into_video_tfdt(self):
        make_init(self.work)
        (self.work / "seg000000.m4s").write_bytes(box(b"moof", traf(1, 0) + traf(2, 0)) + box(b"mdat", b"x"))
        (self.work / "seg000001.m4s").write_bytes(
            box(b"moof", traf(1, 46080) + traf(2, 378881, version=0)) + box(b"mdat", b"y"))
        self.assertEqual({"vide": (1, 12800), "soun": (2, 44100)}, _mp4_tracks(self.work / "init.mp4"))
        self.assertTrue(_shift_track_time(self.work, "vide", 4.96))
        delta = round(4.96 * 12800)
        self.assertEqual({1: delta, 2: 0}, read_tfdt(self.work / "seg000000.m4s"))
        self.assertEqual({1: 46080 + delta, 2: 378881}, read_tfdt(self.work / "seg000001.m4s"))
        self.assertFalse(_shift_track_time(self.work, "vide", 0.16))
        self.assertFalse(_shift_track_time(self.work, "missing", 4.96))

    def test_old_cache_revision_is_discarded_once(self):
        manager = MediaManager(None, self.work, FFMPEG, "fixture-only")
        try:
            key = hashlib.sha256(b"old-offset-cache").hexdigest()
            folder = manager.root / key
            folder.mkdir()
            (folder / "owner").write_text(_OWNER)
            for name in ("index.m3u8", "init.mp4", "seg000000.m4s"):
                (folder / name).write_bytes(b"fixture")
            (folder / "complete.json").write_text(json.dumps({
                "owner": _OWNER, "seriesId": "12345678", "episode": 53,
                "quality": "1080p", "duration": 86.75,
            }))
            manager._load_cache()
            self.assertFalse(folder.exists())
            self.assertNotIn(key, manager.jobs)

            folder.mkdir()
            (folder / "owner").write_text(_OWNER)
            for name in ("index.m3u8", "init.mp4", "seg000000.m4s"):
                (folder / name).write_bytes(b"fixture")
            (folder / "complete.json").write_text(json.dumps({
                "owner": _OWNER, "seriesId": "12345678", "episode": 53,
                "quality": "1080p", "duration": 86.75, "cacheRevision": _CACHE_REVISION,
            }))
            manager._load_cache()
            self.assertIn(key, manager.jobs)
        finally:
            manager.close()


if __name__ == "__main__":
    unittest.main()
