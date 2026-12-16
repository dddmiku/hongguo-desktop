"""Offline cover URL, conversion, cache, redirect and concurrency regressions."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
import io
import threading
import time
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image
import pillow_heif
import requests


ROOT = Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0, str(ROOT / "service"))

import covers
from covers import CoverError, CoverManager, convert_cover_jpeg, cover_cache_key, validate_cover_url


WORK = ROOT / "_work" / "cover-tests"
URL_ONE = "https://p3-reading-sign.fqnovelpic.com/novel-pic/fixture-one~tplv-demo:400:0.heic?x-expires=1&x-signature=one"
URL_TWO = "https://p9-reading-sign.fqnovelpic.com/novel-pic/fixture-two~tplv-demo:400:0.heic?x-expires=2&x-signature=two"
URL_THREE = "https://p3-reading-sign.fqnovelpic.com/novel-pic/fixture-three~tplv-demo:400:0.heif?x-expires=3&x-signature=three"
URL_IMAGE = "https://p3-reading-sign.fqnovelpic.com/novel-pic/fixture-one~tplv-demo:400:0.image?x-expires=1&x-signature=one"


_HEIC_CACHE = {}


def heic_bytes(width=40, height=30, color=(120, 20, 30)):
    key = (width, height, color)
    if key not in _HEIC_CACHE:
        image = Image.new("RGB", (width, height), color)
        output = io.BytesIO()
        pillow_heif.from_pillow(image).save(output, quality=80)
        _HEIC_CACHE[key] = output.getvalue()
    return _HEIC_CACHE[key]


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class FakeCookies:
    def __init__(self):
        self.cleared = 0

    def clear(self):
        self.cleared += 1


class FakeResponse:
    def __init__(self, body=b"", *, status=200, content_type="image/heic",
                 headers=None, chunks=None, delay=None, failure=None):
        if chunks is None:
            chunks = [body] if body else []
        self.status_code = status
        self.headers = {"content-type": content_type, **(headers or {})}
        self.chunks = list(chunks)
        self.delay = delay
        self.failure = failure
        self.iterated = False
        self.yielded = 0
        self.closed = False

    def iter_content(self, chunk_size=65536):
        self.iterated = True
        for chunk in self.chunks:
            if self.delay:
                time.sleep(self.delay)
            self.yielded += 1
            yield chunk
        if self.failure:
            raise self.failure

    def close(self):
        self.closed = True


class FakeSession:
    def __init__(self, factory):
        self.factory = factory
        self.headers = {"Authorization": "Bearer injected", "Cookie": "session=injected", "X-Keep": "drop"}
        self.cookies = FakeCookies()
        self.auth = "injected"
        self.trust_env = True
        self.get_calls = []
        self.closed = False

    def merge_environment_settings(self, url, proxies, stream, verify, cert):
        self.environment_url = url
        return {"proxies": {"https": "http://proxy.fixture:7900"}, "verify": verify, "stream": stream}

    def get(self, url, **kwargs):
        self.get_calls.append((url, kwargs))
        plan = self.factory.next_plan(url)
        if isinstance(plan, BaseException):
            raise plan
        if callable(plan):
            plan = plan(self, url)
        return plan

    def close(self):
        self.closed = True


class FakeFactory:
    def __init__(self, plans=None, responder=None):
        self.plans = deque(plans or [])
        self.responder = responder
        self.sessions = []
        self.lock = threading.Lock()

    def __call__(self):
        session = FakeSession(self)
        covers.network.configure_session(session)
        with self.lock:
            self.sessions.append(session)
        return session

    def next_plan(self, url):
        if self.responder is not None:
            return self.responder(url, self)
        if not self.plans:
            raise AssertionError("unexpected cover request")
        return self.plans.popleft()


class CoverCase(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="case-", dir=WORK)
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name) / "cover-cache"
        self.managers = []

    def manager(self, factory=None, **kwargs):
        manager = CoverManager(self.directory, session_factory=factory, **kwargs)
        self.managers.append(manager)
        return manager

    def tearDown(self):
        for manager in reversed(self.managers):
            manager.close()


class CoverUrlTests(unittest.TestCase):
    def test_accepts_only_https_signed_cover_paths_from_allowed_hosts(self):
        valid = URL_ONE
        self.assertEqual(validate_cover_url(valid), valid)
        upper = valid.replace("p3-reading-sign", "P3-READING-SIGN").replace(".heic", ".HEIF")
        self.assertTrue(validate_cover_url(upper).endswith(".HEIF?x-expires=1&x-signature=one"))
        with_port = valid.replace(".fqnovelpic.com/", ".fqnovelpic.com:443/")
        self.assertEqual(validate_cover_url(with_port), valid)
        for bad in (
            "", "   ", "http://p3-reading-sign.fqnovelpic.com/a.heic",
            f"https://{'user'}:{'fixture'}@p3-reading-sign.fqnovelpic.com/a.heic",
            "https://p3-reading-sign.fqnovelpic.com:8443/a.heic",
            "https://p3-reading-sign.fqnovelpic.com/a.gif",
            "https://p3-reading-sign.fqnovelpic.com/a.exe",
            "https://p3-reading-sign.fqnovelpic.com.evil.test/a.heic",
            "https://evilfqnovelpic.com/a.heic",
            "https://fqnovelpic.com/a.heic",
            "https://byteimg.com/a.image",
            "https://evilbyteimg.com/a.image",
            "https://127.0.0.1/a.heic",
            "https://p3-reading-sign.fqnovelpic.com/a.heic#fragment",
            "https://p3-reading-sign.fqnovelpic.com/a\\b.heic",
            "https://p3-reading-sign.fqnovelpic.com/a.heic\n",
            "https://p3-reading-sign.fqnovelpic.com/" + "a" * 4100 + ".heic",
        ):
            with self.subTest(value=bad[:24]):
                with self.assertRaises(CoverError) as error:
                    validate_cover_url(bad)
                self.assertEqual((error.exception.code, error.exception.status),
                                 ("COVER_URL_INVALID", 400))
                self.assertNotIn("evil", str(error.exception))

    def test_cache_key_uses_host_and_path_without_signature_query(self):
        rotated = URL_ONE.replace("x-expires=1&x-signature=one", "x-expires=999&x-signature=rotated")
        expected = hashlib.sha256(
            b"p3-reading-sign.fqnovelpic.com\n/novel-pic/fixture-one~tplv-demo:400:0.heic"
        ).hexdigest()
        self.assertEqual(cover_cache_key(URL_ONE), expected)
        self.assertEqual(cover_cache_key(rotated), expected)
        self.assertNotEqual(cover_cache_key(URL_TWO), expected)
        self.assertEqual(validate_cover_url(URL_IMAGE), URL_IMAGE)
        self.assertEqual(cover_cache_key(URL_IMAGE), cover_cache_key(URL_IMAGE.replace("x-expires=1", "x-expires=999")))
        byteimg = "https://p6-novel.byteimg.com/novel-pic/fixture-six~tplv-shrink:640:0.image?x-expires=1&x-signature=one"
        self.assertEqual(validate_cover_url(byteimg), byteimg)
        self.assertEqual(cover_cache_key(byteimg),
                         cover_cache_key(byteimg.replace("x-expires=1", "x-expires=999")))

    def test_same_artwork_image_and_heic_variants_share_one_cover_cache_key(self):
        image = "https://p3-reading-sign.fqnovelpic.com/novel-pic/0123456789abcdef0123456789abcdef~tplv-81nmtwyey9-superreso-aifit:400:0.image?x-expires=1&x-signature=a"
        heic = "https://p6-novel.byteimg.com/novel-pic/0123456789abcdef0123456789abcdef~tplv-shrink:640:0.heic?x-expires=2&x-signature=b"
        self.assertEqual(validate_cover_url(image), image)
        self.assertEqual(validate_cover_url(heic), heic)
        self.assertEqual(cover_cache_key(image), cover_cache_key(heic))
        different = image.replace("0123456789abcdef", "fedcba9876543210")
        self.assertNotEqual(cover_cache_key(image), cover_cache_key(different))


class CoverManagerTests(CoverCase):
    def test_default_worker_capacity_is_bounded_for_cold_catalog_bursts(self):
        self.assertEqual(self.manager().max_workers, 12)
        self.assertEqual(self.manager(max_workers=99).max_workers, 16)

    def test_converts_real_heic_to_bounded_jpeg_and_disables_ambient_credentials(self):
        source = heic_bytes(900, 1200, (90, 40, 160))
        response = FakeResponse(source, content_type="image/heic")
        factory = FakeFactory([response])
        manager = self.manager(factory)
        with patch.dict("os.environ", {"HG_PROXY_MODE": "system"}, clear=False):
            output = manager.get(URL_ONE)
        self.assertTrue(output.startswith(b"\xff\xd8"))
        with Image.open(io.BytesIO(output)) as decoded:
            self.assertEqual(decoded.format, "JPEG")
            self.assertEqual(decoded.mode, "RGB")
            self.assertEqual(decoded.size, (600, 800))
            self.assertLessEqual(max(decoded.size), 800)
        self.assertEqual(len(factory.sessions), 1)
        session = factory.sessions[0]
        self.assertEqual(session.environment_url, URL_ONE)
        self.assertFalse(session.trust_env)
        self.assertIsNone(session.auth)
        self.assertEqual(session.cookies.cleared, 1)
        self.assertEqual(session.headers, {})
        self.assertTrue(session.closed)
        self.assertTrue(response.closed)
        _, kwargs = session.get_calls[0]
        self.assertEqual(kwargs["proxies"], {"https": "http://proxy.fixture:7900"})
        self.assertIs(kwargs["verify"], True)
        self.assertIs(kwargs["stream"], True)
        self.assertIs(kwargs["allow_redirects"], False)
        self.assertFalse(any(k.lower() in {"authorization", "cookie"} for k in kwargs["headers"]))
        files = list(self.directory.iterdir())
        self.assertEqual([path.name for path in files], [cover_cache_key(URL_ONE) + ".jpg"])
        self.assertEqual(files[0].read_bytes(), output)
        self.assertNotIn("fixture-one", files[0].name)

    def test_direct_cover_fetch_never_uses_ambient_proxy(self):
        response = FakeResponse(heic_bytes())
        factory = FakeFactory([response])
        manager = self.manager(factory)
        with patch.dict("os.environ", {"HG_PROXY_MODE": "direct"}, clear=False):
            manager.get(URL_ONE)
        session = factory.sessions[0]
        self.assertFalse(session.trust_env)
        self.assertFalse(hasattr(session, "environment_url"))
        self.assertEqual(session.get_calls[0][1]["proxies"], {})

    def test_default_factory_is_network_create_session(self):
        factory = FakeFactory([FakeResponse(heic_bytes())])
        manager = CoverManager(self.directory, session_factory=None)
        self.managers.append(manager)
        with patch.object(covers.network, "create_session", side_effect=lambda: factory()):
            output = manager.get(URL_ONE)
        self.assertTrue(output.startswith(b"\xff\xd8"))
        self.assertEqual(len(factory.sessions), 1)

    def test_rotating_signature_reuses_disk_cache_after_restart(self):
        clock = Clock()
        factory = FakeFactory([FakeResponse(heic_bytes())])
        manager = self.manager(factory, clock=clock, max_age=100)
        first = manager.get(URL_ONE)
        rotated = URL_ONE.replace("x-expires=1&x-signature=one", "x-expires=999&x-signature=rotated")
        self.assertEqual(manager.get(rotated), first)
        self.assertEqual(len(factory.sessions), 1)
        restarted_factory = FakeFactory()
        restarted = self.manager(restarted_factory, clock=clock, max_age=100)
        self.assertEqual(restarted.get(URL_ONE), first)
        self.assertEqual(len(restarted_factory.sessions), 0)
        clock.now += 101
        restarted_factory.plans.append(FakeResponse(heic_bytes(color=(10, 180, 40))))
        refreshed = restarted.get(URL_ONE)
        self.assertTrue(refreshed.startswith(b"\xff\xd8"))
        self.assertEqual(len(restarted_factory.sessions), 1)
        self.assertEqual(len(list(self.directory.glob("*.jpg"))), 1)

    def test_concurrent_same_url_is_singleflight(self):
        gate = threading.Event()
        started = threading.Event()

        class BlockingResponse(FakeResponse):
            def iter_content(self, chunk_size=65536):
                started.set()
                if not gate.wait(4):
                    raise AssertionError("singleflight gate timed out")
                yield from super().iter_content(chunk_size)

        factory = FakeFactory([BlockingResponse(heic_bytes())])
        manager = self.manager(factory)
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(manager.get, URL_ONE) for _ in range(6)]
            self.assertTrue(started.wait(3))
            deadline = time.monotonic() + 2
            while len(factory.sessions) == 1 and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(len(factory.sessions), 1)
            gate.set()
            results = [future.result(timeout=4) for future in futures]
        self.assertEqual({result for result in results}, {results[0]})
        self.assertEqual(len(factory.sessions), 1)

    def test_distinct_downloads_are_bounded_by_worker_count(self):
        condition = threading.Condition()
        gate = threading.Event()
        state = {"active": 0, "peak": 0, "entered": 0}

        class CountedResponse(FakeResponse):
            def iter_content(self, chunk_size=65536):
                with condition:
                    state["active"] += 1
                    state["entered"] += 1
                    state["peak"] = max(state["peak"], state["active"])
                    condition.notify_all()
                try:
                    if not gate.wait(4):
                        raise AssertionError("concurrency gate timed out")
                    yield heic_bytes()
                finally:
                    with condition:
                        state["active"] -= 1
                        condition.notify_all()

        factory = FakeFactory(responder=lambda url, _: CountedResponse())
        manager = self.manager(factory, max_workers=3)
        urls = [
            f"https://p3-reading-sign.fqnovelpic.com/novel-pic/parallel-{index}:400:0.heic?sig={index}"
            for index in range(8)
        ]
        with ThreadPoolExecutor(max_workers=8) as pool:
            futures = [pool.submit(manager.get, url) for url in urls]
            deadline = time.monotonic() + 4
            with condition:
                while state["entered"] < 3 and time.monotonic() < deadline:
                    condition.wait(0.05)
                self.assertEqual(state["entered"], 3)
                self.assertEqual(state["peak"], 3)
            time.sleep(0.05)
            self.assertEqual(state["peak"], 3)
            gate.set()
            results = [future.result(timeout=5) for future in futures]
        self.assertEqual(len(results), 8)
        self.assertLessEqual(state["peak"], 3)
        self.assertEqual(len(factory.sessions), 8)

    def test_redirects_revalidate_hosts_protocol_and_extension(self):
        target = URL_TWO
        factory = FakeFactory([
            FakeResponse(status=302, headers={"Location": target}),
            FakeResponse(heic_bytes()),
        ])
        manager = self.manager(factory)
        output = manager.get(URL_ONE)
        self.assertTrue(output.startswith(b"\xff\xd8"))
        self.assertEqual([session.get_calls[0][0] for session in factory.sessions], [URL_ONE, target])
        self.assertTrue(all(session.closed for session in factory.sessions))

        for index, location in enumerate((
            "http://p9-reading-sign.fqnovelpic.com/a.heic",
            "https://evil.example/a.heic",
            "https://p9-reading-sign.fqnovelpic.com/a.txt",
            "https://p9-reading-sign.fqnovelpic.com:8443/a.heic",
            f"https://{'user'}:{'fixture'}@p9-reading-sign.fqnovelpic.com/a.heic",
        )):
            with self.subTest(location=location[:24]):
                bad_factory = FakeFactory([FakeResponse(status=302, headers={"Location": location})])
                bad_manager = self.manager(bad_factory)
                initial = URL_ONE.replace("fixture-one", f"fixture-redirect-{index}")
                with self.assertRaises(CoverError) as error:
                    bad_manager.get(initial)
                self.assertEqual(error.exception.code, "COVER_UNAVAILABLE")
                self.assertEqual(len(bad_factory.sessions), 1)
                self.assertNotIn(location, str(error.exception))

        chain_start = URL_ONE.replace("fixture-one", "fixture-redirect-chain")
        three = FakeFactory([
            FakeResponse(status=302, headers={"Location": target}),
            FakeResponse(status=302, headers={"Location": URL_THREE}),
            FakeResponse(status=302, headers={"Location": URL_ONE}),
        ])
        three_manager = self.manager(three)
        with self.assertRaises(CoverError) as error:
            three_manager.get(chain_start)
        self.assertEqual(error.exception.code, "COVER_UNAVAILABLE")
        self.assertEqual(len(three.sessions), 3)

    def test_bad_upstream_errors_are_fixed_and_never_cached(self):
        cases = [
            (FakeResponse(status=403), "COVER_UNAVAILABLE", 502),
            (FakeResponse(b"<html>fixture</html>", content_type="text/html"), "COVER_INVALID_IMAGE", 502),
            (FakeResponse(b"plain text", content_type="image/heic"), "COVER_INVALID_IMAGE", 502),
            (FakeResponse(b"", content_type="image/heic"), "COVER_INVALID_IMAGE", 502),
            (FakeResponse(b"x", headers={"content-length": "5000"}), "COVER_TOO_LARGE", 413),
            (FakeResponse(chunks=[b"a" * 33], content_type="image/heic"), "COVER_TOO_LARGE", 413),
            (requests.ConnectTimeout("secret upstream URL " + URL_ONE), "COVER_TIMEOUT", 504),
            (FakeResponse(failure=requests.ReadTimeout("secret upstream URL " + URL_ONE)),
             "COVER_TIMEOUT", 504),
            (FakeResponse(failure=OSError("secret upstream URL " + URL_ONE)), "COVER_UNAVAILABLE", 502),
        ]
        for index, (plan, code, status) in enumerate(cases):
            with self.subTest(index=index, code=code):
                factory = FakeFactory([plan])
                manager = self.manager(factory, max_response_bytes=32)
                with self.assertRaises(CoverError) as error:
                    manager.get(URL_ONE)
                self.assertEqual((error.exception.code, error.exception.status), (code, status))
                self.assertNotIn("fixture-one", str(error.exception))
                self.assertNotIn("fixture", str(error.exception))
                if isinstance(plan, FakeResponse):
                    self.assertTrue(plan.closed)
                self.assertEqual(list(self.directory.glob("*.jpg")), [])
                if code == "COVER_TOO_LARGE" and isinstance(plan, FakeResponse) and "content-length" in plan.headers:
                    self.assertFalse(plan.iterated)
                # Ensure the failed flight is not retained as a permanent in-flight entry.
                self.assertEqual(manager._inflight, {})

    def test_declared_oversize_does_not_start_reading_chunked_body(self):
        response = FakeResponse(chunks=[b"a" * 33], headers={"content-length": "33"})
        manager = self.manager(FakeFactory([response]), max_response_bytes=32)
        with self.assertRaises(CoverError) as error:
            manager.get(URL_ONE)
        self.assertEqual(error.exception.code, "COVER_TOO_LARGE")
        self.assertFalse(response.iterated)
        self.assertEqual(response.yielded, 0)

    def test_pixel_dimension_guard_rejects_before_expensive_decode(self):
        manager = self.manager(FakeFactory([FakeResponse(heic_bytes(20, 20))]), max_pixels=100)
        with self.assertRaises(CoverError) as error:
            manager.get(URL_ONE)
        self.assertEqual(error.exception.code, "COVER_INVALID_IMAGE")
        self.assertEqual(list(self.directory.glob("*.jpg")), [])
        with self.assertRaises(CoverError) as direct:
            convert_cover_jpeg(heic_bytes(20, 20), max_pixels=100)
        self.assertEqual(direct.exception.code, "COVER_INVALID_IMAGE")

    def test_lru_eviction_corruption_recovery_and_cache_byte_bound(self):
        clock = Clock()

        factory = FakeFactory([
            FakeResponse(heic_bytes(color=(10, 20, 30))),
            FakeResponse(heic_bytes(color=(30, 40, 50))),
            FakeResponse(heic_bytes(color=(70, 80, 90))),
        ])
        manager = self.manager(factory, clock=clock, max_entries=2)
        first = manager.get(URL_ONE)
        second = manager.get(URL_TWO)
        self.assertNotEqual(first, second)
        manager.get(URL_ONE)  # refresh LRU position
        third = manager.get(URL_THREE)
        self.assertEqual({path.name[:-4] for path in self.directory.glob("*.jpg")},
                         {cover_cache_key(URL_ONE), cover_cache_key(URL_THREE)})
        self.assertEqual(len(list(self.directory.glob("*.jpg"))), 2)
        self.assertLessEqual(sum(path.stat().st_size for path in self.directory.glob("*.jpg")),
                             manager.cache_bytes)
        # A damaged on-disk JPEG is discarded and replaced from upstream.
        corrupted = self.directory / (cover_cache_key(URL_ONE) + ".jpg")
        corrupted.write_bytes(b"not-a-jpeg")
        factory.plans.append(FakeResponse(heic_bytes(color=(5, 190, 100))))
        recovered = manager.get(URL_ONE)
        self.assertTrue(recovered.startswith(b"\xff\xd8"))
        self.assertTrue(corrupted.read_bytes().startswith(b"\xff\xd8"))
        self.assertEqual(len(factory.sessions), 4)
        # No URL/path fragment is persisted in cache names; only hash filenames.
        for path in self.directory.iterdir():
            self.assertRegex(path.name, r"^[0-9a-f]{64}\.jpg$")
        # Files larger than the total byte budget are returned but not cached.
        tiny_dir = Path(self.temp.name) / "tiny-cache"
        tiny = CoverManager(tiny_dir, session_factory=FakeFactory([FakeResponse(heic_bytes())]),
                            cache_bytes=1)
        self.managers.append(tiny)
        self.assertTrue(tiny.get(URL_ONE).startswith(b"\xff\xd8"))
        self.assertEqual(list(tiny_dir.glob("*.jpg")), [])
        # An entry removed outside the process still releases its byte budget
        # when evicted, otherwise a Windows unlink race could strand the cache.
        external_factory = FakeFactory([
            FakeResponse(heic_bytes(color=(15, 25, 35))),
            FakeResponse(heic_bytes(color=(45, 55, 65))),
        ])
        external = CoverManager(Path(self.temp.name) / "external-cache",
                                session_factory=external_factory, max_entries=1)
        self.managers.append(external)
        external.get(URL_ONE)
        (external.root / (cover_cache_key(URL_ONE) + ".jpg")).unlink()
        second_external = external.get(URL_TWO)
        self.assertEqual(external._bytes, sum(entry.size for entry in external._entries.values()))
        self.assertEqual(external._bytes, len(second_external))
        self.assertEqual(external.get(URL_TWO), second_external)

    def test_startup_discards_origin_leftovers_and_honors_cached_ttl(self):
        factory = FakeFactory([FakeResponse(heic_bytes())])
        clock = Clock()
        first_manager = self.manager(factory, clock=clock, max_age=10)
        first_manager.get(URL_ONE)
        self.directory.mkdir(exist_ok=True)
        leftover = self.directory / ("." + "a" * 64 + "." + "b" * 16 + ".part")
        leftover.write_bytes(b"partial")
        unrelated = self.directory / "keep.txt"
        unrelated.write_text("fixture", encoding="utf-8")
        clock.now += 11
        restarted_factory = FakeFactory([FakeResponse(heic_bytes(color=(2, 3, 4)))])
        restarted = self.manager(restarted_factory, clock=clock, max_age=10)
        self.assertTrue(restarted.get(URL_ONE).startswith(b"\xff\xd8"))
        self.assertFalse(leftover.exists())
        self.assertTrue(unrelated.exists())
        self.assertEqual(len(restarted_factory.sessions), 1)

    def test_missing_url_and_closed_manager_fail_fixed_without_network(self):
        factory = FakeFactory()
        manager = self.manager(factory)
        for bad in (None, "", "https://evil.example/a.heic"):
            with self.assertRaises(CoverError) as error:
                manager.get(bad)
            self.assertEqual(error.exception.code, "COVER_URL_INVALID")
        manager.close()
        with self.assertRaises(CoverError) as error:
            manager.get(URL_ONE)
        self.assertEqual(error.exception.code, "COVER_UNAVAILABLE")
        self.assertEqual(factory.sessions, [])

    def test_standard_image_covers_convert_and_reuse_disk_cache_across_signature_rotation(self):
        from PIL import Image
        output = io.BytesIO()
        Image.new("RGB", (320, 480), (40, 90, 150)).save(output, "WEBP")
        webp = output.getvalue()
        clock = Clock()
        factory = FakeFactory([FakeResponse(webp, content_type="image/webp")])
        manager = self.manager(factory, clock=clock, max_age=100)
        first = manager.get(URL_IMAGE)
        self.assertTrue(first.startswith(b"\xff\xd8"))
        self.assertEqual(len(factory.sessions), 1)
        rotated = URL_IMAGE.replace("x-signature=one", "x-signature=rotated")
        self.assertEqual(manager.get(rotated), first)
        self.assertEqual(len(factory.sessions), 1)
        restarted_factory = FakeFactory([FakeResponse(webp, content_type="image/webp")])
        restarted = self.manager(restarted_factory, clock=clock, max_age=100)
        self.assertEqual(restarted.get(rotated), first)
        self.assertEqual(len(restarted_factory.sessions), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
