"""Offline proxy/TLS regressions; certificates and signing replies use generated fixture data.

The TLS fixture creates keys only in memory and never changes Windows trust or
proxy settings. Run with cryptography/PyOpenSSL available for the real TLS tests.
Factory and vendor boundary tests also run in the lean packaged Python runtime.
"""
import ast
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socketserver
import ssl
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
from unittest.mock import Mock
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "service"))
import network
import requests

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import Encoding
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    from OpenSSL import SSL, crypto
except ImportError:
    HAS_TLS_FIXTURE = False
else:
    HAS_TLS_FIXTURE = True


def vendor_functions(*names, **namespace):
    """Load the production functions without opening the account configuration."""
    source = ast.parse((ROOT / "service/vendor/hongguo.py").read_text(encoding="utf-8"))
    definitions = {node.name: node for node in source.body if isinstance(node, ast.FunctionDef)}
    if set(names) - set(definitions):
        raise AssertionError("Requested vendor functions were not found")
    selected = set()
    def collect(name):
        if name in selected or name not in definitions:
            return
        selected.add(name)
        for child in ast.walk(definitions[name]):
            if isinstance(child, ast.Name) and child.id in definitions:
                collect(child.id)
    for name in names:
        collect(name)
    selected_nodes = [node for node in source.body
                      if isinstance(node, ast.FunctionDef) and node.name in selected]
    namespace.setdefault("create_session", network.create_session)
    namespace.setdefault("re", re)
    namespace.setdefault("urlsplit", urlsplit)
    exec(compile(ast.Module(body=selected_nodes, type_ignores=[]), "vendor-network-fixture", "exec"), namespace)
    return namespace


class SignerHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        with self.server.guard:
            self.server.calls += 1
            self.server.last_authorization = self.headers.get("Authorization")
        body = json.dumps(dict.fromkeys(("x-argus", "x-gorgon", "x-khronos"), "fixture")).encode("ascii")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


class ProxyServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, tls_context=None):
        super().__init__(("127.0.0.1", 0), ProxyHandler)
        self.tls_context = tls_context
        self.guard = threading.Lock()
        self.connects = 0
        self.proxied_signer_calls = 0
        self.tls_replies = 0
        self.tls_rejections = 0

    @property
    def url(self):
        return "http://127.0.0.1:%d" % self.server_address[1]


class ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.settimeout(4)
        reader = self.request.makefile("rb")
        try:
            first = reader.readline(8192)
            while reader.readline(8192) not in (b"\r\n", b"\n", b""):
                pass
            if not first.startswith(b"CONNECT "):
                with self.server.guard:
                    self.server.proxied_signer_calls += 1
                self.request.sendall(b"HTTP/1.1 502 Fixture proxy rejected local request\r\n"
                                     b"Content-Length: 0\r\nConnection: close\r\n\r\n")
                return
            with self.server.guard:
                self.server.connects += 1
            self.request.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
            self.request.setblocking(True)
            connection = SSL.Connection(self.server.tls_context, self.request)
            connection.set_accept_state()
            try:
                connection.do_handshake()
                data = b""
                while b"\r\n\r\n" not in data and len(data) < 16384:
                    chunk = connection.recv(8192)
                    if not chunk:
                        return
                    data += chunk
                body = b'{"fixture":true}'
                with self.server.guard:
                    self.server.tls_replies += 1
                connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                                   b"Content-Length: " + str(len(body)).encode("ascii") +
                                   b"\r\nConnection: close\r\n\r\n" + body)
            except (SSL.Error, OSError):
                with self.server.guard:
                    self.server.tls_rejections += 1
            finally:
                try:
                    connection.shutdown()
                except (SSL.Error, OSError):
                    pass
                connection.close()
        finally:
            reader.close()


@contextmanager
def running_server(server):
    worker = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": .02}, daemon=True)
    worker.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


@contextmanager
def ambient_proxy(proxy_url, environment=None):
    """Model registry/env proxy discovery without changing either real setting."""
    with patch("requests.sessions.get_environ_proxies",
               return_value={"http": proxy_url, "https": proxy_url}), \
         patch("requests.sessions.get_netrc_auth", return_value=None), \
         patch.dict("os.environ", environment or {}, clear=True):
        yield


class NetworkFactoryTests(unittest.TestCase):
    def test_direct_is_default_and_ignores_ambient_proxy_and_environment_ca(self):
        with patch.dict("os.environ", {"HG_PROXY_MODE": "direct"}, clear=False):
            with network.create_session() as session:
                self.assertFalse(session.trust_env)
                with ambient_proxy("http://127.0.0.1:1", {"REQUESTS_CA_BUNDLE": "invalid-fixture-ca"}):
                    options = session.merge_environment_settings("https://fixture.invalid", {}, False, True, None)
                self.assertEqual(options["proxies"], {})
                self.assertIs(options["verify"], True)
                self.assertIsInstance(session.get_adapter("https://fixture.invalid"), network.SystemTrustAdapter)

    def test_missing_or_invalid_proxy_mode_stays_direct(self):
        for value in (None, "", "invalid", "auto"):
            with self.subTest(value=value):
                environment = {} if value is None else {"HG_PROXY_MODE": value}
                with patch.dict("os.environ", environment, clear=False):
                    if value is None:
                        os.environ.pop("HG_PROXY_MODE", None)
                    with network.create_session() as session:
                        self.assertFalse(session.trust_env)

    def test_system_factory_keeps_ambient_proxy_and_required_verification(self):
        with patch.dict("os.environ", {"HG_PROXY_MODE": "system"}, clear=False), network.create_session() as session:
            self.assertTrue(session.trust_env)
            self.assertIsInstance(session.get_adapter("https://fixture.invalid"), network.SystemTrustAdapter)
            with ambient_proxy("http://127.0.0.1:1"):
                options = session.merge_environment_settings("https://fixture.invalid", {}, False, True, None)
            self.assertEqual(options["proxies"]["https"], "http://127.0.0.1:1")
            self.assertIs(options["verify"], True)
            context = session.get_adapter("https://fixture.invalid")._system_context
            if sys.platform == "win32":
                self.assertIsNotNone(context)
                self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
                self.assertTrue(context.check_hostname)

    def test_local_factory_ignores_ambient_proxy_and_ca_bundle_override(self):
        with patch.dict("os.environ", {"HG_PROXY_MODE": "system"}, clear=False), \
                network.create_session(local=True) as session:
            self.assertFalse(session.trust_env)
            with ambient_proxy("http://127.0.0.1:1", {"REQUESTS_CA_BUNDLE": "invalid-fixture-ca"}):
                options = session.merge_environment_settings("https://127.0.0.1", {}, False, True, None)
            self.assertEqual(options["proxies"], {})
            self.assertIs(options["verify"], True)

    def test_external_factory_preserves_explicit_environment_ca_bundle(self):
        with patch.dict("os.environ", {"HG_PROXY_MODE": "system"}, clear=False), network.create_session() as session:
            with ambient_proxy("http://127.0.0.1:1", {"REQUESTS_CA_BUNDLE": "controlled-fixture-ca"}):
                options = session.merge_environment_settings("https://fixture.invalid", {}, False, True, None)
            self.assertEqual(options["verify"], "controlled-fixture-ca")

    def test_other_platforms_keep_requests_trust_behavior(self):
        with patch.object(network, "sys", types.SimpleNamespace(platform="linux")):
            with patch.dict("os.environ", {"HG_PROXY_MODE": "system"}, clear=False):
                with network.create_session() as session:
                    self.assertIsNone(session.get_adapter("https://fixture.invalid")._system_context)
                    self.assertTrue(session.trust_env)
            with patch.dict("os.environ", {"HG_PROXY_MODE": "direct"}, clear=False):
                with network.create_session() as session:
                    self.assertIsNone(session.get_adapter("https://fixture.invalid")._system_context)
                    self.assertFalse(session.trust_env)

    def test_urllib_handler_matches_direct_and_system_modes(self):
        with patch.dict("os.environ", {"HG_PROXY_MODE": "direct"}, clear=False):
            self.assertEqual(network.urllib_proxy_handler().proxies, {})
            self.assertEqual(network.urllib_proxy_handler(local=True).proxies, {})
        with patch.dict("os.environ", {"HG_PROXY_MODE": "system"}, clear=False):
            self.assertEqual(network.urllib_proxy_handler(local=True).proxies, {})
            with patch("urllib.request.getproxies", return_value={"https": "http://fixture:7900"}):
                self.assertEqual(network.urllib_proxy_handler().proxies, {"https": "http://fixture:7900"})
                self.assertEqual(network.urllib_proxy_handler(local=True).proxies, {})
                from api_runtime_config import _open_manifest
                with patch("urllib.request.build_opener") as build:
                    try: _open_manifest("https://fixture.invalid/manifest.json")
                    except Exception: pass
                    self.assertNotEqual(build.call_args.args[0].proxies, {})
        with patch.dict("os.environ", {"HG_PROXY_MODE": "direct"}, clear=False):
            from api_runtime_config import _open_manifest
            with patch("urllib.request.build_opener") as build:
                try: _open_manifest("https://fixture.invalid/manifest.json")
                except Exception: pass
                self.assertEqual(build.call_args.args[0].proxies, {})

    def test_web_search_and_qr_login_apply_the_same_policy(self):
        from web_search import OfficialWebSearch
        from qr_login import OfficialQrTransport
        for mode, expected in (("direct", False), ("system", True)):
            with self.subTest(mode=mode), patch.dict("os.environ", {"HG_PROXY_MODE": mode}, clear=False):
                session = types.SimpleNamespace(trust_env=not expected, headers={}, get=Mock())
                with patch("web_search.requests.Session", return_value=session):
                    search = OfficialWebSearch()
                    # Only the session boundary is under test; the HTTP result is intentionally malformed.
                    session.get.side_effect = ValueError("fixture stop")
                    with self.assertRaises(Exception):
                        search.suggestions("fixture")
                self.assertEqual(session.trust_env, expected)
                http = types.SimpleNamespace(headers={}, cookies=requests.cookies.RequestsCookieJar(), get=Mock(), close=Mock())
                transport = OfficialQrTransport(http)
                self.assertEqual(http.trust_env, expected)
                transport.close()
                real = requests.Session()
                network.configure_session(real)
                self.assertEqual(real.trust_env, expected)
                self.assertIsInstance(real.get_adapter("https://fixture.invalid"), network.SystemTrustAdapter)
                real.close()

    def test_explicit_ca_path_is_not_replaced_by_system_context(self):
        with network.create_session() as session:
            adapter = session.get_adapter("https://fixture.invalid")
            request = requests.Request("GET", "https://fixture.invalid").prepare()
            _host, options = adapter.build_connection_pool_key_attributes(request, requests.certs.where())
            self.assertEqual(options["ca_certs"], requests.certs.where())
            self.assertNotIn("ssl_context", options)

    def test_vendor_http_boundary_rejects_disabled_certificate_verification(self):
        leaf = vendor_functions("http_request", HONGGUO_PROXY="")
        with self.assertRaisesRegex(ValueError, "verification cannot be disabled"):
            leaf["http_request"]("GET", "https://fixture.invalid", verify=False)

    def test_production_local_signer_bypasses_the_same_proxy_that_breaks_default_requests(self):
        signer = ThreadingHTTPServer(("127.0.0.1", 0), SignerHandler)
        signer.guard, signer.calls, signer.last_authorization = threading.Lock(), 0, None
        sign_token = "c" * 64
        with running_server(signer), running_server(ProxyServer()) as proxy:
            signer_url = "http://127.0.0.1:%d" % signer.server_address[1]
            leaf = vendor_functions("_sign_session", "_next_sign_server", "sign",
                                    _tls=threading.local(), _sign_rr=[0],
                                    _sign_rr_lock=threading.Lock(), SIGN_SERVERS=[signer_url],
                                    SIGN_TOKEN=sign_token, base64=base64)
            try:
                with ambient_proxy(proxy.url, {"REQUESTS_CA_BUNDLE": "invalid-fixture-ca"}):
                    with requests.Session() as baseline:
                        response = baseline.post(signer_url + "/sign", json={}, timeout=(2, 3))
                    self.assertEqual(response.status_code, 502)
                    self.assertEqual(proxy.proxied_signer_calls, 1)
                    result = leaf["sign"]("https://reading.snssdk.com/content", {})
                self.assertEqual(set(result), {"x-argus", "x-gorgon", "x-khronos"})
                self.assertEqual(signer.calls, 1)
                self.assertEqual(signer.last_authorization, "Bearer " + sign_token)
                self.assertEqual(proxy.proxied_signer_calls, 1)
                self.assertEqual(proxy.connects, 0)
                self.assertFalse(leaf["_sign_session"]().trust_env)
            finally:
                session = getattr(leaf["_tls"], "sign", None)
                if session is not None:
                    session.close()


@unittest.skipUnless(HAS_TLS_FIXTURE, "Real TLS fixture needs cryptography and PyOpenSSL")
class NetworkTlsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real_default_context = ssl.create_default_context
        root_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        leaf_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(timezone.utc)
        root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Controlled network test root")])
        root = (x509.CertificateBuilder().subject_name(root_name).issuer_name(root_name)
                .public_key(root_key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=False, content_commitment=False,
                                            key_encipherment=False, data_encipherment=False,
                                            key_agreement=False, key_cert_sign=True, crl_sign=True,
                                            encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), critical=False)
                .sign(root_key, hashes.SHA256()))
        leaf = (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "controlled.invalid")]))
                .issuer_name(root_name).public_key(leaf_key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("controlled.invalid")]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                            key_encipherment=True, data_encipherment=False,
                                            key_agreement=False, key_cert_sign=False, crl_sign=False,
                                            encipher_only=False, decipher_only=False), critical=True)
                .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
                .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_key.public_key()), critical=False)
                .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), critical=False)
                .sign(root_key, hashes.SHA256()))
        cls.root_pem = root.public_bytes(Encoding.PEM).decode("ascii")
        cls.server_context = SSL.Context(SSL.TLS_SERVER_METHOD)
        cls.server_context.set_min_proto_version(SSL.TLS1_2_VERSION)
        cls.server_context.use_certificate(crypto.X509.from_cryptography(leaf))
        cls.server_context.use_privatekey(crypto.PKey.from_cryptography_key(leaf_key))
        cls.server_context.check_privatekey()

    def setUp(self):
        work = ROOT / "_work/network-trust-tests"
        work.mkdir(parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(dir=work)
        self.addCleanup(self.temporary.cleanup)
        self.ca_path = Path(self.temporary.name) / "fixture-ca.pem"
        self.ca_path.write_text(self.root_pem, encoding="ascii")
        self.proxy = self.enterContext(running_server(ProxyServer(self.server_context)))

    @contextmanager
    def production_session(self, trusted):
        context = type(self).real_default_context()
        if trusted:
            context.load_verify_locations(cadata=self.root_pem)
        with patch.object(network, "sys", types.SimpleNamespace(platform="win32")), \
             patch.object(network, "ssl", types.SimpleNamespace(create_default_context=lambda: context)), \
             patch.dict(os.environ, {"HG_PROXY_MODE": "system"}, clear=False):
            session = network.create_session()
        with session:
            yield session

    def test_real_connect_proxy_accepts_ca_in_system_context_and_keeps_proxy(self):
        with self.production_session(trusted=True) as session, ambient_proxy(self.proxy.url):
            response = session.get("https://controlled.invalid/fixture", timeout=(2, 3))
            self.assertEqual(response.json(), {"fixture": True})
            context = session.get_adapter(response.url)._system_context
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            self.assertTrue(session.trust_env)
        self.assertEqual(self.proxy.connects, 1)
        self.assertEqual(self.proxy.tls_replies, 1)

    def test_real_connect_proxy_rejects_untrusted_certificate(self):
        with self.production_session(trusted=False) as session, ambient_proxy(self.proxy.url):
            with self.assertRaises(requests.exceptions.SSLError) as error:
                session.get("https://controlled.invalid/fixture", timeout=(2, 3))
            self.assertIn("CERTIFICATE_VERIFY_FAILED", str(error.exception))
        self.assertEqual(self.proxy.connects, 1)
        self.assertEqual(self.proxy.tls_replies, 0)

    def test_real_connect_proxy_rejects_wrong_hostname_even_with_trusted_ca(self):
        with self.production_session(trusted=True) as session, ambient_proxy(self.proxy.url):
            with self.assertRaises(requests.exceptions.SSLError) as error:
                session.get("https://wrong.invalid/fixture", timeout=(2, 3))
            self.assertIn("hostname", str(error.exception).lower())
        self.assertEqual(self.proxy.connects, 1)
        self.assertEqual(self.proxy.tls_replies, 0)

    def test_explicit_ca_bundle_works_without_fixture_root_in_system_context(self):
        with self.production_session(trusted=False) as session, ambient_proxy(self.proxy.url):
            response = session.get("https://controlled.invalid/fixture", verify=str(self.ca_path), timeout=(2, 3))
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.proxy.connects, 1)
        self.assertEqual(self.proxy.tls_replies, 1)

    def test_explicit_unrelated_ca_bundle_does_not_inherit_system_context_trust(self):
        with self.production_session(trusted=True) as session, ambient_proxy(self.proxy.url):
            with self.assertRaises(requests.exceptions.SSLError):
                session.get("https://controlled.invalid/fixture", verify=requests.certs.where(), timeout=(2, 3))
        self.assertEqual(self.proxy.connects, 1)
        self.assertEqual(self.proxy.tls_replies, 0)

    def test_environment_ca_bundle_is_used_for_real_proxy_handshake(self):
        with self.production_session(trusted=False) as session, \
             ambient_proxy(self.proxy.url, {"REQUESTS_CA_BUNDLE": str(self.ca_path)}):
            response = session.get("https://controlled.invalid/fixture", timeout=(2, 3))
            self.assertEqual(response.status_code, 200)
        self.assertEqual(self.proxy.connects, 1)
        self.assertEqual(self.proxy.tls_replies, 1)

    def test_real_direct_session_never_contacts_the_system_proxy(self):
        context = type(self).real_default_context()
        context.load_verify_locations(cadata=self.root_pem)
        with ambient_proxy(self.proxy.url), \
             patch.object(network, "sys", types.SimpleNamespace(platform="win32")), \
             patch.object(network, "ssl", types.SimpleNamespace(create_default_context=lambda: context)), \
             patch.dict(os.environ, {"HG_PROXY_MODE": "direct"}, clear=False), \
             network.create_session() as direct:
                with self.assertRaises(requests.RequestException):
                    direct.get("https://controlled.invalid/fixture", timeout=(1, 1))
                self.assertEqual(direct.merge_environment_settings("https://controlled.invalid", {}, False, True, None)["proxies"], {})
        self.assertEqual(self.proxy.connects, 0)


if __name__ == "__main__":
    unittest.main()
