"""Gateway contract tests for authenticated JPEG cover delivery (offline only)."""
from __future__ import annotations

import io
import os
import tempfile
import types
import unittest
from unittest.mock import patch
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image
import pillow_heif


ROOT = Path(__file__).resolve().parents[2]
import sys
sys.path.insert(0, str(ROOT / "service"))

from covers import CoverError, CoverManager
from gateway import create_app


WORK = ROOT / "_work" / "gateway-cover-tests"
TOKEN = "a" * 64
MEDIA_TOKEN = "b" * 64
VALID = "https://p3-reading-sign.fqnovelpic.com/novel-pic/gateway-fixture~tplv-demo:400:0.heic?x-expires=1&x-signature=fixture"


def heic_bytes():
    output = io.BytesIO()
    image = Image.new("RGB", (60, 80), (30, 120, 180))
    pillow_heif.from_pillow(image).save(output, quality=80)
    return output.getvalue()


class Response:
    status_code = 200
    headers = {"content-type": "image/heic", "content-length": str(len(heic_bytes()))}

    def __init__(self):
        self.closed = False

    def iter_content(self, chunk_size=65536):
        yield heic_bytes()

    def close(self):
        self.closed = True


class Session:
    def __init__(self, factory):
        self.factory = factory
        self.headers = {"Authorization": "Bearer ambient", "Cookie": "ambient=1"}
        self.auth = "ambient"
        self.trust_env = True
        self.cookies = self
        self.cleared = False
        self.closed = False

    def merge_environment_settings(self, *_args):
        return {"proxies": {}}

    def get(self, *_args, **_kwargs):
        self.factory.calls += 1
        return Response()

    def clear(self):
        self.cleared = True

    def close(self):
        self.closed = True


class SessionFactory:
    def __init__(self):
        self.calls = 0
        self.sessions = []

    def __call__(self):
        session = Session(self)
        self.sessions.append(session)
        return session


class StubManager:
    def __init__(self):
        self.calls = []
        self.data = b"\xff\xd8\xff\xe0fixture-jpeg\xff\xd9"
        self.error = None

    def get(self, url):
        self.calls.append(url)
        if self.error is not None:
            raise self.error
        return self.data


class GatewayCoverTests(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        self.temp = tempfile.TemporaryDirectory(prefix="case-", dir=WORK)
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.provider = types.SimpleNamespace(session=lambda: {"loggedIn": False, "uid": ""})
        self.managers = []

    def tearDown(self):
        for manager in reversed(self.managers):
            manager.close()

    def cover_manager(self, factory=None):
        manager = CoverManager(self.directory / "cover-cache", session_factory=factory)
        self.managers.append(manager)
        return manager

    def client(self, manager):
        return TestClient(create_app(self.provider, TOKEN, cover_manager=manager),
                          raise_server_exceptions=False)

    def test_gateway_requires_bearer_and_serves_bounded_jpeg_headers(self):
        manager = StubManager()
        client = self.client(manager)
        self.assertEqual(client.get("/catalog/cover", params={"url": VALID}).status_code, 401)
        self.assertEqual(client.get("/catalog/cover?url=" + VALID + "&token=" + TOKEN).status_code, 401)
        self.assertEqual(client.get("/catalog/cover", params={"url": VALID},
                                    headers={"Authorization": "Bearer " + "c" * 64}).status_code, 401)
        self.assertEqual(manager.calls, [])
        response = client.get("/catalog/cover", params={"url": VALID},
                              headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, manager.data)
        self.assertEqual(manager.calls, [VALID])
        self.assertEqual(response.headers["content-type"], "image/jpeg")
        self.assertEqual(response.headers["cache-control"], "private, max-age=86400")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertNotIn("set-cookie", response.headers)

    def test_media_capability_cannot_access_cover_or_echo_request_url(self):
        manager = StubManager()
        media = types.SimpleNamespace(token=MEDIA_TOKEN, read_file=lambda *args: b"media")
        app = create_app(self.provider, TOKEN, media, cover_manager=manager)
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/catalog/cover", params={"url": VALID, "token": MEDIA_TOKEN})
        self.assertEqual(response.status_code, 401)
        self.assertEqual(manager.calls, [])
        sensitive = "https://p3-reading-sign.fqnovelpic.com/novel-pic/marker-private-input.heic"
        response = client.get("/catalog/cover", params={"url": sensitive},
                              headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(manager.calls, [sensitive])

    def test_missing_url_and_cover_errors_are_fixed_json_without_echo(self):
        manager = StubManager()
        client = self.client(manager)
        missing = client.get("/catalog/cover", headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(missing.json()["error"]["code"], "INPUT_INVALID")
        manager.error = CoverError("COVER_INVALID_IMAGE", "封面图片无法识别", 502)
        response = client.get("/catalog/cover", params={"url": VALID},
                              headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json(), {"error": {"code": "COVER_INVALID_IMAGE", "message": "封面图片无法识别"}})
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertNotIn("gateway-fixture", response.text)

    def test_validation_and_closed_manager_errors_do_not_echo_url(self):
        manager = self.cover_manager()
        client = self.client(manager)
        bad = "https://evil.example/private-marker.heic"
        response = client.get("/catalog/cover", params={"url": bad},
                              headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "COVER_URL_INVALID")
        self.assertNotIn("private-marker", response.text)
        self.assertNotIn("evil.example", response.text)
        manager.close()
        response = client.get("/catalog/cover", params={"url": VALID},
                              headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["code"], "COVER_UNAVAILABLE")

    def test_end_to_end_heic_conversion_and_disk_cache(self):
        factory = SessionFactory()
        manager = self.cover_manager(factory)
        client = self.client(manager)
        with patch.dict(os.environ, {"HG_PROXY_MODE": "system"}, clear=False):
            first = client.get("/catalog/cover", params={"url": VALID},
                               headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.headers["content-type"], "image/jpeg")
        self.assertEqual(first.headers["cache-control"], "private, max-age=86400")
        self.assertEqual(first.headers["x-content-type-options"], "nosniff")
        self.assertTrue(first.content.startswith(b"\xff\xd8"))
        with Image.open(io.BytesIO(first.content)) as decoded:
            self.assertEqual(decoded.format, "JPEG")
            self.assertEqual(decoded.size, (60, 80))
        second = client.get("/catalog/cover", params={"url": VALID},
                            headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(second.content, first.content)
        self.assertEqual(factory.calls, 1)
        self.assertEqual(len(factory.sessions), 1)
        self.assertTrue(all(session.closed for session in factory.sessions))
        self.assertTrue(all(session.cleared for session in factory.sessions))
        self.assertFalse(factory.sessions[0].trust_env)

    def test_data_dir_auto_creates_cover_manager(self):
        provider = types.SimpleNamespace(data_dir=self.directory / "provider-data",
                                         session=lambda: {"loggedIn": False, "uid": ""})
        app = create_app(provider, TOKEN)
        manager = app.state.cover_manager
        self.assertIsInstance(manager, CoverManager)
        self.addCleanup(manager.close)
        self.assertTrue((self.directory / "provider-data" / "cover-cache").is_dir())
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/catalog/cover", params={"url": "https://evil.example/x.heic"},
                              headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["code"], "COVER_URL_INVALID")

    def test_provider_without_data_dir_does_not_get_cover_route(self):
        app = create_app(self.provider, TOKEN)
        self.assertIsNone(app.state.cover_manager)
        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/catalog/cover", params={"url": VALID},
                              headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(response.status_code, 404)


if __name__ == "__main__":
    unittest.main(verbosity=2)
