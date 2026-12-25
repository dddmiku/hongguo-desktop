"""Modern V5 device playback: signer response validation, route ladder and transport.

Offline fixtures only: a fake loopback signer adapter and fake physical transport,
matching the AST-namespace style used by test_domestic_signing.py. No real network.
"""
import ast
import base64
import gzip
import hashlib
import json
import re
import time
import types
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import parse_qs, unquote, urlsplit

import requests

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / 'service/vendor/hongguo.py'
TEST_SIGN_TOKEN = 'a' * 64
VID = '7693840092401503257'
OTHER_VID = '7693840092401509998'
INTERNAL_VID = 'v02ebeg10000db305j7og65k72eo398g'
IDENTITY = {
    'device_id': '1234567890123456',
    'iid': '1234567890123457',
    'cdid': '11111111-2222-4333-8444-555555555555',
    'normal_session_id': 'fixture-normal-session',
    'cold_start_session_id': 'fixture-cold-session',
    'klink_egdi': 'fixture-klink',
    'protocol_profile': {'version_code': '73932', 'resolution': '1280*2772'},
}
PRELOAD_UA = ('com.phoenix.read/74532 (Linux; U; Android 16; zh_CN; 25053RT47C; '
              'Build/BP2A.250605.031.A3; Cronet/TTNetVersion:8d40f833 2026-03-03 '
              'QuicVersion:21ac1950 2025-11-18)')
VIDEO_TAB_UA = ('com.phoenix.read/73932 (Linux; U; Android 16; zh_CN; 25053RT47C; '
                'Build/BP2A.250605.031.A3; Cronet/TTNetVersion:04657795 2026-01-23 '
                'QuicVersion:c67e9834 2025-09-08)')


class V5SigningError(RuntimeError):
    pass


class RiskControlError(Exception):
    pass


class AuthExpiredError(Exception):
    pass


class UpstreamResponseError(RuntimeError):
    empty_model = False

    def __init__(self, response):
        self.diagnostic = {'http_status': int(response.status_code), 'body_bytes': len(response.content)}
        super().__init__('Upstream did not return JSON')


class _HQEmptyResponse:
    status_code = 200
    content = b''


class RouteFailure(Exception):
    """Controlled modern-route failure (must not look like an identity/signing error)."""


def load_functions(names, namespace):
    """Compile only the requested SDK functions and their transitive function deps."""
    tree = ast.parse(SOURCE.read_text(encoding='utf-8'))
    namespace.setdefault('re', re)
    namespace.setdefault('time', time)
    namespace.setdefault('urlsplit', urlsplit)
    namespace.setdefault('unquote', unquote)
    definitions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    selected = set()

    def collect(name):
        if name in selected or name not in definitions or name in namespace:
            return
        selected.add(name)
        for child in ast.walk(definitions[name]):
            if isinstance(child, ast.Name) and child.id in definitions:
                collect(child.id)

    for name in names:
        collect(name)
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in selected]
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE), 'exec'), namespace)
    return namespace


def device_response(base_url, body, ticket='1800000000003', timestamp='1800000000'):
    headers = {
        'x-khronos': timestamp,
        'x-helios': base64.b64encode(bytes(36)).decode('ascii'),
        'x-medusa': base64.b64encode(bytes(100)).decode('ascii'),
    }
    if body is not None:
        headers['x-ss-stub'] = hashlib.md5(body).hexdigest().upper()
    return {'url': base_url + '&_rticket=' + ticket, 'headers': headers}


def model_payload(video_id=INTERNAL_VID, fallback=None, definitions=('720p',)):
    """Live-shaped model: inner video_id is an internal string, never the numeric episode vid."""
    model = {
        'status': 0,
        'message': 'success',
        'version': 1,
        'video_id': video_id,
        'enable_ssl': True,
        'video_duration': 90,
        'media_type': 1,
        'url_expire': 1798185177,
        'video_list': [
            {
                'main_url': 'https://cdn.example/%s.mp4' % definition,
                'backup_url': 'https://cdn.example/backup-%s.mp4' % definition,
                'video_meta': {'definition': definition, 'codec_type': 'bytevc1', 'size': 1024},
                'encrypt_info': {'encrypt': True, 'spade_a': 'fixture-spade'},
                'file_hash': 'fixture-hash',
            }
            for definition in definitions
        ],
    }
    if fallback is not None:
        model['fallback_api'] = fallback
    return model


def preload_response(key, model):
    return {'code': 0, 'data': {key: {
        'disable_vsr': True, 'expire_time': 1, 'video_height': 1280, 'video_width': 720,
        'video_model': json.dumps(model) if not isinstance(model, str) else model,
    }}}


def video_tab_response(key, model):
    return {'code': 0, 'data': {'video_model_data': {key: {
        'authorization': 'fixture-auth', 'expire_time': 1, 'video_height': 1280, 'video_width': 720,
        'video_model': json.dumps(model) if not isinstance(model, str) else model,
    }}}}


def current_app_response(model=None, raw=None, outer_video_id=None):
    data = {'disable_vsr': True, 'expire_time': 1, 'video_height': 1280, 'video_width': 720}
    if outer_video_id is not None:
        data['video_id'] = outer_video_id
    if raw is not None:
        data['video_model'] = raw
    elif model is not None:
        data['video_model'] = json.dumps(model)
    return {'code': 0, 'data': data}


def empty_response(_payload=None):
    return {'code': 0, 'data': {}}


class SignV5DeviceTests(unittest.TestCase):
    """POST /sign-v5-device response validation: three crypto headers (+ stub for a body)."""
    BASE = ('https://reading.snssdk.com/novel/player/video_model/v1/?aid=8662'
            '&version_code=74732&device_id=1234567890123456')

    def setUp(self):
        self.posts = []
        self.result = None
        self.failure = None

        def post(url, **kwargs):
            self.posts.append({'url': url, 'payload': kwargs.get('json') or {},
                               'headers': dict(kwargs.get('headers') or {})})
            if self.failure is not None:
                raise self.failure
            response = Mock()
            response.raise_for_status = Mock()
            response.json.return_value = self.result
            return response

        self.adapter = Mock()
        self.adapter.post.side_effect = post
        namespace = {
            'base64': base64, 'hashlib': hashlib, 're': re, 'urlsplit': urlsplit, 'unquote': unquote,
            'SIGN_SERVERS': ['http://127.0.0.1:1'], 'SIGN_TOKEN': TEST_SIGN_TOKEN,
            '_next_sign_server': lambda: 'http://127.0.0.1:1',
            '_sign_session': lambda: self.adapter,
            'V5SigningError': V5SigningError,
        }
        self.namespace = load_functions({'sign_v5_device'}, namespace)
        self.sign = self.namespace['sign_v5_device']

    def assert_invalid_response(self):
        with self.assertRaisesRegex(V5SigningError, 'invalid response'):
            self.sign(self.BASE, {})

    def test_accepts_three_header_device_response_and_posts_to_device_endpoint(self):
        self.result = device_response(self.BASE, None)
        proof = self.sign(self.BASE, {})
        self.assertEqual(proof['url'], self.BASE + '&_rticket=1800000000003')
        self.assertEqual(set(proof['headers']), {'x-khronos', 'x-helios', 'x-medusa'})
        self.assertEqual(len(self.posts), 1)
        sent = self.posts[0]
        self.assertEqual(sent['url'], 'http://127.0.0.1:1/sign-v5-device')
        self.assertEqual(sent['payload'], {'url': self.BASE, 'headers': {}})
        self.assertEqual(sent['headers'].get('Authorization'), 'Bearer ' + TEST_SIGN_TOKEN)
        self.assertNotIn(TEST_SIGN_TOKEN, json.dumps(sent['payload']))

    def test_accepts_four_header_body_response_and_forwards_only_the_stub(self):
        body = b'{"fixture":true}'
        stub = hashlib.md5(body).hexdigest().upper()
        self.result = device_response(self.BASE, body)
        proof = self.sign(self.BASE, {'x-ss-stub': stub, 'cookie': 'fixture-cookie',
                                      'x-tt-token': 'fixture-token'}, body)
        self.assertEqual(proof['url'], self.BASE + '&_rticket=1800000000003')
        self.assertEqual(proof['headers']['x-ss-stub'], stub)
        sent = self.posts[0]
        self.assertEqual(sent['payload']['headers'], {'x-ss-stub': stub})
        self.assertEqual(base64.b64decode(sent['payload']['body_base64']), body)
        self.assertNotIn('fixture-cookie', json.dumps(sent['payload']))
        self.assertNotIn('fixture-token', json.dumps(sent['payload']))

    def test_rejects_missing_crypto_header(self):
        for missing in ('x-khronos', 'x-helios', 'x-medusa'):
            with self.subTest(missing=missing):
                self.result = device_response(self.BASE, None)
                self.result['headers'].pop(missing)
                self.assert_invalid_response()
        body = b'{"fixture":true}'
        stub = hashlib.md5(body).hexdigest().upper()
        self.result = device_response(self.BASE, body)
        self.result['headers'].pop('x-ss-stub')
        with self.assertRaisesRegex(V5SigningError, 'invalid response'):
            self.sign(self.BASE, {'x-ss-stub': stub}, body)

    def test_rejects_extra_or_req_ticket_headers(self):
        for extra in ({'x-ss-req-ticket': '1800000000003'}, {'x-gorgon': 'a' * 52},
                      {'x-argus': 'fixture'}, {'X-Khronos': '1800000000'}):
            with self.subTest(extra=sorted(extra)):
                self.result = device_response(self.BASE, None)
                self.result['headers'].update(extra)
                self.assert_invalid_response()

    def test_rejects_final_url_that_is_not_base_plus_rticket(self):
        good = self.BASE + '&_rticket=1800000000003'
        bad_urls = [
            good.replace('reading.snssdk.com', 'api5-normal-hl.fqnovel.com'),
            good.replace('https://', 'http://'),
            good.replace('/novel/player/video_model/v1/', '/novel/player/multi_video_model/preload/v1'),
            good.replace('/novel/player/video_model/v1/', '/novel/player/video_model/v2/'),
            self.BASE,
            self.BASE + '&_rticket=',
            self.BASE + '&_rticket=12a',
            self.BASE + '&_rticket=' + '1' * 17,
            self.BASE + '&_rticket=123&extra=1',
            self.BASE + '&_rticket=123#fragment',
            self.BASE + '&rticket=123',
            self.BASE + '&ts=1800000000&_rticket=1800000000003',
        ]
        for bad in bad_urls:
            with self.subTest(url=bad[:120]):
                self.result = device_response(self.BASE, None)
                self.result['url'] = bad
                self.assert_invalid_response()

    def test_rejects_malformed_crypto_header_values(self):
        cases = (
            ('x-khronos', 'abcdefghij'), ('x-khronos', ''), ('x-khronos', '1' * 13),
            ('x-helios', 'not-base64!!'), ('x-helios', base64.b64encode(bytes(35)).decode('ascii')),
            ('x-medusa', 'not-base64!!'), ('x-medusa', base64.b64encode(bytes(99)).decode('ascii')),
            ('x-medusa', 123),
        )
        for name, value in cases:
            with self.subTest(name=name, value=value):
                self.result = device_response(self.BASE, None)
                self.result['headers'][name] = value
                self.assert_invalid_response()

    def test_rejects_bad_or_unexpected_body_stub(self):
        body = b'{"fixture":true}'
        stub = hashlib.md5(body).hexdigest().upper()
        variants = []
        result = device_response(self.BASE, body)
        result['headers']['x-ss-stub'] = '0' * 32
        variants.append((result, {'x-ss-stub': stub}, body))
        result = device_response(self.BASE, body)
        result['headers']['x-ss-stub'] = stub.lower()
        variants.append((result, {'x-ss-stub': stub}, body))
        for result, headers, payload in variants:
            with self.subTest(stub=result['headers']['x-ss-stub']):
                self.result = result
                with self.assertRaisesRegex(V5SigningError, 'invalid response'):
                    self.sign(self.BASE, headers, payload)
        # No body -> the signer must not emit x-ss-stub, even if it matches md5(b'').
        self.result = device_response(self.BASE, None)
        self.result['headers']['x-ss-stub'] = hashlib.md5(b'').hexdigest().upper()
        self.assert_invalid_response()

    def test_rejects_invalid_response_envelopes(self):
        good = device_response(self.BASE, None)
        for value in (None, [], {}, 'fixture',
                      {'url': good['url']},
                      {'headers': good['headers']},
                      {'url': good['url'], 'headers': good['headers'], 'extra': 1},
                      {'url': 1, 'headers': good['headers']},
                      {'url': good['url'], 'headers': []}):
            with self.subTest(value=type(value).__name__):
                self.result = value
                self.assert_invalid_response()

    def test_invalid_request_is_rejected_before_device_signer(self):
        body = b'{"fixture":true}'
        for url in (
            'https://reading.snssdk.com/reading/bookapi/search/tab/v?device_id=1234567890123456',
            'https://reading.snssdk.com/novel/player/video_model/v1/?aid=8662',
            'https://reading.snssdk.com/novel/player/video_model/v1/?device_id=1234567890123456&ts=1',
            'https://attacker.invalid/novel/player/video_model/v1/?device_id=1234567890123456',
            'http://reading.snssdk.com/novel/player/video_model/v1/?device_id=1234567890123456',
        ):
            with self.subTest(url=url):
                with self.assertRaisesRegex(V5SigningError, 'Invalid V5 signing request'):
                    self.sign(url, {})
        with self.assertRaisesRegex(V5SigningError, 'Invalid V5 signing request'):
            self.sign(self.BASE, {}, body)
        with self.assertRaisesRegex(V5SigningError, 'Invalid V5 signing request'):
            self.sign(self.BASE, {'x-ss-stub': '0' * 32}, body)
        with self.assertRaisesRegex(V5SigningError, 'Invalid V5 signing request'):
            self.sign(self.BASE, {'x-ss-stub': hashlib.md5(b'{}').hexdigest().upper()}, None)
        self.assertEqual(self.posts, [])

    def test_unavailable_device_signer_is_a_v5_signing_error(self):
        self.failure = OSError('fixture signer down')
        with self.assertRaisesRegex(V5SigningError, 'unavailable'):
            self.sign(self.BASE, {})
        self.assertEqual(len(self.posts), 1)

    def test_device_signer_requires_configuration(self):
        self.namespace['SIGN_SERVERS'] = []
        with self.assertRaisesRegex(V5SigningError, 'not configured'):
            self.sign(self.BASE, {})
        self.assertEqual(self.posts, [])


class ModernRouteTests(unittest.TestCase):
    """Route ladder shape/order/acceptance with a mocked api and real get_video_tracks flow."""

    def setUp(self):
        self.build_namespace()

    def build_namespace(self):
        self.cache = {}
        self.cache_set = Mock(side_effect=lambda key, value, **options: self.cache.__setitem__(key, value))
        self.identity_calls = []
        self.identity_error = None

        def committed():
            self.identity_calls.append(1)
            if self.identity_error is not None:
                raise self.identity_error
            return dict(IDENTITY)

        self.api = Mock()
        namespace = {
            'json': json, 'gzip': gzip, 'hashlib': hashlib, 'base64': base64,
            'requests': requests, 're': re, 'time': time, 'urlsplit': urlsplit, 'unquote': unquote,
            'api': self.api,
            'SG': types.SimpleNamespace(
                cache_key=lambda *args: args, cache_get=lambda key: self.cache.get(key),
                cache_set=self.cache_set),
            'RiskControlError': RiskControlError, 'AuthExpiredError': AuthExpiredError,
            'V5SigningError': V5SigningError,
            'UpstreamResponseError': UpstreamResponseError, '_HQEmptyResponse': _HQEmptyResponse,
            'committed_identity_loader': committed,
            'SIGN_SERVERS': ['http://127.0.0.1:1'],
            'HOST': 'model-0.example', '_API_HOSTS': ('model-0.example',),
            '_api_host_pref': None, '_PLAYBACK_API_HOSTS': (), '_playback_host_pref': None,
        }
        self.namespace = load_functions({'get_video_tracks'}, namespace)
        self.tracks = self.namespace['get_video_tracks']
        return self.namespace

    def modern_calls(self):
        # Modern attempts carry the per-route identity snapshot; old ladder calls do not.
        return [call for call in self.api.call_args_list if 'identity' in call.kwargs]

    def test_route_order_is_preload_then_video_tab_then_current_app_with_explicit_hosts(self):
        self.api.side_effect = lambda method, path, **options: {'code': 0, 'data': {}}
        with self.assertRaises(UpstreamResponseError) as caught:
            self.tracks([VID], force=True)
        self.assertIsInstance(caught.exception, UpstreamResponseError)
        preload = '/novel/player/multi_video_model/preload/v1'
        tab = '/reading/bookapi/video_tab/multi_video_model/v1/'
        current = '/novel/player/video_model/v1/'
        expected = [
            ('POST', preload, 'reading.snssdk.com'),
            ('POST', preload, 'api5-normal-sinfonlineb.fqnovel.com'),
            ('GET', tab, 'api5-normal-sinfonlineb.fqnovel.com'),
            ('GET', tab, 'api5-normal-hl.fqnovel.com'),
            ('GET', tab, 'api5-normal-lf.fqnovel.com'),
            ('POST', current, 'reading.snssdk.com'),
            ('POST', current, 'api5-normal-sinfonlineb.fqnovel.com'),
            ('POST', current, 'api5-normal-hl.fqnovel.com'),
            ('POST', current, 'api5-normal-lf.fqnovel.com'),
        ]
        modern = self.modern_calls()
        self.assertEqual([(c.args[0], c.args[1], c.kwargs['host_snapshot'][0]) for c in modern], expected)
        # Every modern attempt is one host, one try, with a fresh identity snapshot.
        for call in modern:
            options = call.kwargs
            self.assertEqual(options['max_retries'], 1)
            self.assertEqual(options['max_hosts'], 1)
            self.assertEqual(options['host_snapshot'], (options['host_snapshot'][0],))
            self.assertIs(options['v5_device'], True)
            snapshot = options['identity']
            self.assertEqual(set(snapshot), {'protocol_profile', 'device_id', 'iid', 'cdid'})
            self.assertEqual(snapshot['device_id'], IDENTITY['device_id'])
            self.assertEqual(snapshot['iid'], IDENTITY['iid'])
            self.assertEqual(snapshot['cdid'], IDENTITY['cdid'])
            profile = snapshot['protocol_profile']
            self.assertNotIn('normal_session_id', profile)
            self.assertNotIn('cold_start_session_id', profile)
            self.assertNotIn('klink_egdi', profile)
            self.assertEqual(profile['device_type'], '25053RT47C')
            self.assertEqual(profile['device_brand'], 'Redmi')
            self.assertEqual(profile['os_version'], '16')
            self.assertEqual(profile['os_api'], '36')
            self.assertEqual(profile['channel'], 'update_64')
            self.assertEqual(profile['host_abi'], 'arm64-v8a')
            if call.args[1] == preload:
                self.assertEqual(profile['version_code'], '74532')
                self.assertEqual(profile['version_name'], '7.4.5.32')
                self.assertEqual(profile['update_version_code'], '74532')
                self.assertEqual(profile['user-agent'], PRELOAD_UA)
            elif call.args[1] == tab:
                self.assertEqual(profile['version_code'], '74732')
                self.assertEqual(profile['version_name'], '7.4.7.32')
                self.assertEqual(profile['user-agent'], VIDEO_TAB_UA)
            else:
                self.assertEqual(profile['version_code'], '74732')
                self.assertEqual(profile['version_name'], '7.4.7.32')
                self.assertEqual(profile['user-agent'], 'okhttp/4.12.0')
            self.assertEqual(call.kwargs['extra_query'] if 'extra_query' in call.kwargs else None,
                             {'video_id': VID, 'video_id_type': '0', 'device_level': '1',
                              'need_all_video_definition': '1', 'need_mp4_align': '0',
                              'use_os_player': '0', 'video_platform': '1024', 'source': '0',
                              'from_video_id': ''} if call.args[1] == tab else None)
            if call.args[1] == preload:
                self.assertEqual(call.kwargs['body']['mixed_video_id_map'], {'1004': [VID]})
                self.assertEqual(call.kwargs['body']['dr_scene'], 'preload')
                self.assertEqual(call.kwargs['body']['biz_param']['device_level'], 4)
            if call.args[1] == current:
                self.assertEqual(call.kwargs['body'], {
                    'video_id': VID, 'video_id_type': 0, 'device_level': 4,
                    'need_all_video_definition': True, 'need_mp4_align': False,
                    'use_os_player': False, 'video_platform': 1024, 'source': 4, 'from_video_id': ''})
        # Old ladder still ran exactly the five legacy contracts after modern all-empty.
        old = [call for call in self.api.call_args_list if 'identity' not in call.kwargs]
        self.assertEqual([(c.args[0], c.args[1]) for c in old], [
            ('POST', '/novel/player/multi_video_model/v1/'),
            ('POST', '/novel/player/multi_video_model/player/v1'),
            ('POST', '/novel/player/video_model/v1/'),
            ('GET', '/reading/bookapi/video_tab/multi_video_model/v1/'),
            ('GET', '/reading/bookapi/video_tab/video_model/v1/'),
        ])
        self.assertEqual(self.api.call_count, 14)
        self.assertEqual(self.identity_calls, [1])

    def test_preload_parses_nested_model_and_preserves_fallback_api(self):
        fallback = {'fallback_api': 'https://fallback.example/play'}
        model = model_payload(fallback=fallback)
        self.api.side_effect = lambda method, path, **options: (
            preload_response(VID, model) if 'identity' in options else {'code': 0, 'data': {}})
        result = self.tracks([VID], force=True)
        self.assertEqual(set(result), {VID})
        tracks = result[VID]
        self.assertEqual([track['main_url'] for track in tracks], ['https://cdn.example/720p.mp4'])
        self.assertEqual(tracks[0]['_hq_fallback_api'], fallback)
        self.assertEqual(tracks[0]['video_meta']['definition'], '720p')
        self.assertEqual(tracks[0]['encrypt_info']['spade_a'], 'fixture-spade')
        modern = self.modern_calls()
        self.assertEqual(len(modern), 1)
        self.assertEqual(modern[0].args, ('POST', '/novel/player/multi_video_model/preload/v1'))
        self.assertEqual(modern[0].kwargs['body'], {
            'biz_param': {'detail_page_version': 0, 'device_level': 4, 'disable_digg_stat': False,
                          'disable_video_relate_book': False, 'from_video_id': '',
                          'need_all_video_definition': True, 'need_mp4_align': False,
                          'source': 1, 'use_os_player': False, 'use_server_dns': False,
                          'video_platform': 1024},
            'dr_scene': 'preload', 'mixed_video_id_map': {'1004': [VID]}})
        self.assertEqual(modern[0].kwargs['host_snapshot'], ('reading.snssdk.com',))
        self.assertEqual(self.namespace['_playback_host_pref'], 'reading.snssdk.com')
        self.cache_set.assert_called_once_with(('vmtracks', VID), tracks, ttl=18000)
        self.assertEqual(self.cache[('vmtracks', VID)], tracks)
        self.assertEqual(self.api.call_count, 1)

    def test_video_tab_parses_nested_model_with_internal_video_id(self):
        self.assertNotEqual(model_payload()['video_id'], VID)
        model = model_payload()
        tab = '/reading/bookapi/video_tab/multi_video_model/v1/'
        self.api.side_effect = lambda method, path, **options: (
            video_tab_response(VID, model) if 'identity' in options and path == tab
            else {'code': 0, 'data': {}})
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
        modern = self.modern_calls()
        self.assertEqual([(c.args[0], c.args[1], c.kwargs['host_snapshot'][0]) for c in modern], [
            ('POST', '/novel/player/multi_video_model/preload/v1', 'reading.snssdk.com'),
            ('POST', '/novel/player/multi_video_model/preload/v1', 'api5-normal-sinfonlineb.fqnovel.com'),
            ('GET', tab, 'api5-normal-sinfonlineb.fqnovel.com'),
        ])
        self.assertEqual(modern[-1].kwargs['extra_query'], {
            'video_id': VID, 'video_id_type': '0', 'device_level': '1',
            'need_all_video_definition': '1', 'need_mp4_align': '0', 'use_os_player': '0',
            'video_platform': '1024', 'source': '0', 'from_video_id': ''})
        self.assertEqual(self.namespace['_playback_host_pref'], 'api5-normal-sinfonlineb.fqnovel.com')
        self.assertEqual(self.api.call_count, 3)

    def test_current_app_accepts_string_or_object_model_without_numeric_echo(self):
        for label, raw in (('string', None), ('object', model_payload())):
            with self.subTest(shape=label):
                self.build_namespace()
                payload = current_app_response(model_payload(), raw=raw)
                # currentApp has no numeric episode echo anywhere in its response.
                if raw is None:
                    self.assertNotIn(VID, json.dumps(payload))
                self.api.side_effect = lambda method, path, **options: (
                    payload if 'identity' in options else {'code': 0, 'data': {}})
                result = self.tracks([VID], force=True)
                self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
                modern = self.modern_calls()
                self.assertEqual(len(modern), 6)
                self.assertEqual(modern[-1].args, ('POST', '/novel/player/video_model/v1/'))
                self.assertEqual(modern[-1].kwargs['host_snapshot'], ('reading.snssdk.com',))
                self.assertEqual(self.namespace['_playback_host_pref'], 'reading.snssdk.com')
                self.assertEqual(self.api.call_count, 6)

    def test_other_episode_key_never_accepted_for_preload(self):
        self.api.side_effect = lambda method, path, **options: (
            preload_response(OTHER_VID, model_payload()) if 'identity' in options
            else {'code': 0, 'data': {}})
        with self.assertRaises(UpstreamResponseError):
            self.tracks([VID], force=True)
        self.assertNotIn(('vmtracks', VID), self.cache)
        self.cache_set.assert_not_called()

    def test_other_episode_key_never_accepted_for_video_tab(self):
        tab = '/reading/bookapi/video_tab/multi_video_model/v1/'
        self.api.side_effect = lambda method, path, **options: (
            video_tab_response(OTHER_VID, model_payload()) if 'identity' in options and path == tab
            else {'code': 0, 'data': {}})
        with self.assertRaises(UpstreamResponseError):
            self.tracks([VID], force=True)
        self.assertNotIn(('vmtracks', VID), self.cache)
        self.cache_set.assert_not_called()

    def test_declared_outer_video_id_must_match_requested_episode(self):
        for route in ('preload', 'video_tab', 'currentApp'):
            with self.subTest(route=route):
                self.build_namespace()
                model = model_payload()
                if route == 'preload':
                    payload = {'code': 0, 'data': {VID: {
                        'video_id': OTHER_VID, 'video_model': json.dumps(model)}}}
                    path = '/novel/player/multi_video_model/preload/v1'
                elif route == 'video_tab':
                    payload = {'code': 0, 'data': {'video_model_data': {VID: {
                        'video_id': OTHER_VID, 'video_model': json.dumps(model)}}}}
                    path = '/reading/bookapi/video_tab/multi_video_model/v1/'
                else:
                    payload = current_app_response(model, outer_video_id=OTHER_VID)
                    path = '/novel/player/video_model/v1/'
                self.api.side_effect = lambda method, path_, **options: (
                    payload if 'identity' in options and path_ == path else {'code': 0, 'data': {}})
                with self.assertRaises(UpstreamResponseError):
                    self.tracks([VID], force=True)
                self.assertNotIn(('vmtracks', VID), self.cache)

    def test_preload_host_fallback(self):
        model = model_payload()
        preload = '/novel/player/multi_video_model/preload/v1'

        def handler(method, path, **options):
            if 'identity' not in options:
                raise AssertionError('old ladder must not run after modern success')
            if path == preload and options['host_snapshot'] == ('api5-normal-sinfonlineb.fqnovel.com',):
                return preload_response(VID, model)
            raise RouteFailure('controlled first-host failure')

        self.api.side_effect = handler
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
        self.assertEqual([c.kwargs['host_snapshot'][0] for c in self.modern_calls()], [
            'reading.snssdk.com', 'api5-normal-sinfonlineb.fqnovel.com'])
        self.assertEqual(self.namespace['_playback_host_pref'], 'api5-normal-sinfonlineb.fqnovel.com')
        self.assertEqual(self.api.call_count, 2)

    def test_video_tab_host_fallback(self):
        model = model_payload()
        tab = '/reading/bookapi/video_tab/multi_video_model/v1/'

        def handler(method, path, **options):
            if 'identity' not in options:
                raise AssertionError('old ladder must not run after modern success')
            if path == tab and options['host_snapshot'] == ('api5-normal-hl.fqnovel.com',):
                return video_tab_response(VID, model)
            raise RouteFailure('controlled host failure')

        self.api.side_effect = handler
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
        self.assertEqual([c.kwargs['host_snapshot'][0] for c in self.modern_calls()], [
            'reading.snssdk.com', 'api5-normal-sinfonlineb.fqnovel.com',
            'api5-normal-sinfonlineb.fqnovel.com', 'api5-normal-hl.fqnovel.com'])
        self.assertEqual(self.namespace['_playback_host_pref'], 'api5-normal-hl.fqnovel.com')
        self.assertEqual(self.api.call_count, 4)

    def test_current_app_host_fallback(self):
        model = model_payload()
        current = '/novel/player/video_model/v1/'

        def handler(method, path, **options):
            if 'identity' not in options:
                raise AssertionError('old ladder must not run after modern success')
            if path == current and options['host_snapshot'] == ('api5-normal-hl.fqnovel.com',):
                return current_app_response(model)
            raise RouteFailure('controlled host failure')

        self.api.side_effect = handler
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
        self.assertEqual([c.kwargs['host_snapshot'][0] for c in self.modern_calls()], [
            'reading.snssdk.com', 'api5-normal-sinfonlineb.fqnovel.com',
            'api5-normal-sinfonlineb.fqnovel.com', 'api5-normal-hl.fqnovel.com',
            'api5-normal-lf.fqnovel.com', 'reading.snssdk.com',
            'api5-normal-sinfonlineb.fqnovel.com', 'api5-normal-hl.fqnovel.com'])
        self.assertEqual(self.namespace['_playback_host_pref'], 'api5-normal-hl.fqnovel.com')
        self.assertEqual(self.api.call_count, 8)

    def test_all_modern_routes_empty_or_failing_falls_back_to_old_ladder(self):
        old_model = model_payload(definitions=('1080p',))
        old_body = {'biz_param': {'detail_page_version': 0, 'device_level': 3, 'disable_digg_stat': False,
                                  'need_all_video_definition': True, 'need_mp4_align': False,
                                  'use_os_player': False, 'use_server_dns': False, 'video_platform': 1024},
                    'mixed_video_id_map': {'1004': [VID]}}

        def handler(method, path, **options):
            if 'identity' in options:
                return {'code': 0, 'data': {'no-such-key': {'video_model': 'not-json'}}}
            if path == '/novel/player/multi_video_model/v1/':
                self.namespace['_api_host_pref'] = 'model-0.example'
                return {'code': 0, 'data': {'1004': {VID: {'video_model': json.dumps(old_model)}}}}
            return {'code': 0, 'data': {}}

        self.api.side_effect = handler
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/1080p.mp4')
        self.assertEqual(len(self.modern_calls()), 9)
        old = [call for call in self.api.call_args_list if 'identity' not in call.kwargs]
        self.assertEqual(len(old), 1)
        self.assertEqual(old[0].args, ('POST', '/novel/player/multi_video_model/v1/'))
        self.assertEqual(old[0].kwargs['body'], old_body)
        self.assertEqual(old[0].kwargs['max_retries'], 1)
        self.assertEqual(old[0].kwargs['max_hosts'], 1)
        self.assertEqual(old[0].kwargs['host_offset'], 1)
        self.assertEqual(old[0].kwargs['host_snapshot'], ('model-0.example',))
        self.assertIs(old[0].kwargs.get('v5_device'), True)
        self.assertNotIn('identity', old[0].kwargs)
        self.assertEqual(self.namespace['_playback_host_pref'], 'model-0.example')
        self.cache_set.assert_called_once_with(('vmtracks', VID), result[VID], ttl=18000)

    def test_signing_auth_risk_and_identity_errors_propagate_without_old_ladder(self):
        cases = (
            (V5SigningError('Owned V5 signing service returned an invalid response'), V5SigningError),
            (AuthExpiredError('controlled auth expiry'), AuthExpiredError),
            (RiskControlError('controlled risk response'), RiskControlError),
        )
        for failure, expected in cases:
            with self.subTest(error=expected.__name__):
                self.build_namespace()
                self.api.side_effect = failure
                with self.assertRaises(expected):
                    self.tracks([VID], force=True)
                self.assertEqual(self.api.call_count, 1)
                self.assertTrue(self.api.call_args.kwargs.get('v5_device'))
                self.cache_set.assert_not_called()

    def test_identity_error_from_route_propagates(self):
        pending = RuntimeError('Committed device identity is unavailable')
        pending.code = 'IDENTITY_NOT_COMMITTED'
        self.api.side_effect = pending
        with self.assertRaises(RuntimeError) as caught:
            self.tracks([VID], force=True)
        self.assertEqual(getattr(caught.exception, 'code', None), 'IDENTITY_NOT_COMMITTED')
        self.assertEqual(self.api.call_count, 1)

    def test_identity_error_from_committed_loader_propagates_before_any_api_call(self):
        pending = RuntimeError('Committed device identity is unavailable')
        pending.code = 'IDENTITY_NOT_COMMITTED'
        self.identity_error = pending
        with self.assertRaises(RuntimeError) as caught:
            self.tracks([VID], force=True)
        self.assertEqual(getattr(caught.exception, 'code', None), 'IDENTITY_NOT_COMMITTED')
        self.api.assert_not_called()
        self.cache_set.assert_not_called()

    def test_missing_committed_identity_keeps_old_ladder(self):
        self.namespace['committed_identity_loader'] = None
        model = model_payload()
        self.api.side_effect = lambda method, path, **options: (
            {'code': 0, 'data': {'1004': {VID: {'video_model': json.dumps(model)}}}}
            if path == '/novel/player/multi_video_model/v1/' else {'code': 0, 'data': {}})
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
        self.assertEqual(len(self.modern_calls()), 0)
        self.assertEqual(self.api.call_count, 1)
        self.assertEqual(self.api.call_args.args, ('POST', '/novel/player/multi_video_model/v1/'))
        self.assertIs(self.api.call_args.kwargs.get('v5_device'), True)
        self.assertNotIn('identity', self.api.call_args.kwargs)

    def test_old_ladder_only_requests_device_signing_when_signer_is_configured(self):
        """Offline fixtures that only inject the legacy signer keep the historical api call shape."""
        self.namespace['SIGN_SERVERS'] = []
        self.api.side_effect = lambda method, path, **options: (
            {'code': 0, 'data': {'1004': {VID: {'video_model': json.dumps(model_payload())}}}}
            if 'identity' not in options and path == '/novel/player/multi_video_model/v1/'
            else {'code': 0, 'data': {}})
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
        old = [call for call in self.api.call_args_list if 'identity' not in call.kwargs]
        self.assertEqual(len(old), 1)
        self.assertNotIn('v5_device', old[0].kwargs)
        self.assertNotIn('identity', old[0].kwargs)

    def test_cache_hit_skips_modern_and_old_routes(self):
        cached = [{'main_url': 'https://cdn.example/cached.mp4'}]
        self.cache[('vmtracks', VID)] = cached
        result = self.tracks([VID])
        self.assertEqual(result, {VID: cached})
        self.api.assert_not_called()
        self.cache_set.assert_not_called()


class ModernTransportTests(unittest.TestCase):
    """Real api/_api_once paths under a fake device signer and fake physical transport."""

    def setUp(self):
        self.build_transport()

    def build_transport(self, responder=None):
        self.signer_posts = []
        self.http_calls = []
        self.identity_calls = []
        self.cache = {}
        self.cache_set = Mock(side_effect=lambda key, value, **options: self.cache.__setitem__(key, value))
        tester = self

        def responder_default(record):
            return {'code': 0, 'data': {}}

        self.responder = responder or responder_default

        def fake_http(method, url, **kwargs):
            record = {'method': method, 'url': url, 'headers': dict(kwargs.get('headers') or {}),
                      'data': kwargs.get('data')}
            tester.http_calls.append(record)
            payload = tester.responder(record)
            return types.SimpleNamespace(status_code=200, content=b'', json=lambda: payload)

        def committed():
            tester.identity_calls.append(1)
            return dict(IDENTITY)

        class FakeDeviceSigner:
            def post(self, url, **kwargs):
                payload = kwargs.get('json') or {}
                body = base64.b64decode(payload['body_base64']) if 'body_base64' in payload else None
                tester.signer_posts.append({'url': url, 'payload': payload, 'body': body,
                                            'auth': dict(kwargs.get('headers') or {})})
                response = Mock()
                response.raise_for_status = Mock()
                response.json.return_value = device_response(payload['url'], body)
                return response

        signer = FakeDeviceSigner()

        namespace = {
            'base64': base64, 'gzip': gzip, 'hashlib': hashlib, 'json': json, 're': re, 'time': time,
            'urlsplit': urlsplit, 'unquote': unquote, 'requests': requests,
            'SIGN_SERVERS': ['http://127.0.0.1:1'], 'SIGN_TOKEN': TEST_SIGN_TOKEN,
            '_next_sign_server': lambda: 'http://127.0.0.1:1',
            '_sign_session': lambda: signer,
            'CFG': {'base_query': {'aid': '8662', 'app_name': 'novelread', 'version_code': '73932',
                                   'version_name': '7.3.9.32', 'device_type': '25053RT47C',
                                   'resolution': '1280*2772', 'dpi': '520'},
                    'session_headers': {'user-agent': 'fixture-session-ua', 'x-tt-store-region': 'cn'}},
            '_pool': None, 'session_loader': None,
            'http_request': fake_http,
            'HOST': 'api5-normal-sinfonlineb.fqnovel.com',
            '_API_HOSTS': ('api5-normal-sinfonlineb.fqnovel.com',),
            '_api_host_pref': None, '_PLAYBACK_API_HOSTS': (), '_playback_host_pref': None,
            '_PLAYBACK_QUERY_PATHS': ('/novel/player/',),
            'identity_loader': lambda: None,
            'committed_identity_loader': committed,
            'SG': types.SimpleNamespace(
                throttle=types.SimpleNamespace(wait=lambda **kwargs: None),
                check_response=lambda response: None,
                cache_key=lambda *args: args, cache_get=lambda key: self.cache.get(key),
                cache_set=self.cache_set),
            'RiskControlError': RiskControlError, 'AuthExpiredError': AuthExpiredError,
            'V5SigningError': V5SigningError,
            'UpstreamResponseError': UpstreamResponseError, '_HQEmptyResponse': _HQEmptyResponse,
            'sign': lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError('legacy signer must not be used for modern V5 playback')),
        }
        self.namespace = load_functions({'get_video_tracks', 'api', '_api_once'}, namespace)
        self.tracks = self.namespace['get_video_tracks']
        return self.namespace

    def test_preload_sends_gzip_body_and_signed_profile(self):
        expected_body = {
            'biz_param': {'detail_page_version': 0, 'device_level': 4, 'disable_digg_stat': False,
                          'disable_video_relate_book': False, 'from_video_id': '',
                          'need_all_video_definition': True, 'need_mp4_align': False,
                          'source': 1, 'use_os_player': False, 'use_server_dns': False,
                          'video_platform': 1024},
            'dr_scene': 'preload', 'mixed_video_id_map': {'1004': [VID]}}
        model = model_payload(fallback={'fallback_api': 'https://fallback.example/play'})

        def responder(record):
            parsed = urlsplit(record['url'])
            if parsed.path == '/novel/player/multi_video_model/preload/v1':
                return preload_response(VID, model)
            return {'code': 0, 'data': {}}

        self.build_transport(responder)
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
        self.assertEqual(result[VID][0]['_hq_fallback_api'], {'fallback_api': 'https://fallback.example/play'})
        self.assertEqual(self.identity_calls, [1])
        self.assertEqual(len(self.http_calls), 1)
        call = self.http_calls[0]
        parsed = urlsplit(call['url'])
        self.assertEqual((call['method'], parsed.netloc, parsed.path),
                         ('POST', 'reading.snssdk.com', '/novel/player/multi_video_model/preload/v1'))
        sent = call['data']
        self.assertTrue(sent.startswith(b'\x1f\x8b'))
        self.assertEqual(json.loads(gzip.decompress(sent)), expected_body)
        self.assertEqual(call['headers']['content-encoding'], 'gzip')
        self.assertEqual(call['headers']['x-ss-stub'], hashlib.md5(sent).hexdigest().upper())
        self.assertEqual(call['headers']['user-agent'], PRELOAD_UA)
        self.assertEqual(call['headers']['x-xs-from-web'], '0')
        self.assertEqual(call['headers']['x-tt-request-tag'], 't=0;n=0')
        self.assertEqual(call['headers']['x-ss-req-ticket'], '1800000000003')
        # Signer got the device endpoint, only the stub, and the exact gzip bytes.
        self.assertEqual(len(self.signer_posts), 1)
        signed = self.signer_posts[0]
        self.assertEqual(signed['url'], 'http://127.0.0.1:1/sign-v5-device')
        self.assertEqual(signed['payload']['headers'], {'x-ss-stub': call['headers']['x-ss-stub']})
        self.assertEqual(signed['body'], sent)
        self.assertEqual(signed['auth'].get('Authorization'), 'Bearer ' + TEST_SIGN_TOKEN)
        query = parse_qs(parsed.query, keep_blank_values=True)
        self.assertEqual(query['version_code'], ['74532'])
        self.assertEqual(query['version_name'], ['7.4.5.32'])
        self.assertEqual(query['update_version_code'], ['74532'])
        self.assertEqual(query['manifest_version_code'], ['74532'])
        self.assertEqual(query['device_type'], ['25053RT47C'])
        self.assertEqual(query['channel'], ['update_64'])
        self.assertEqual(query['device_id'], [IDENTITY['device_id']])
        self.assertEqual(query['iid'], [IDENTITY['iid']])
        self.assertEqual(query['cdid'], [IDENTITY['cdid']])
        self.assertEqual(query['_rticket'], ['1800000000003'])
        self.assertNotIn('ts', query)
        self.assertNotIn('normal_session_id', query)
        self.assertNotIn('cold_start_session_id', query)
        self.assertNotIn('klink_egdi', query)
        self.assertNotIn('user-agent', query)
        # Proof URL was tuned in place and its crypto headers went to the wire.
        self.assertTrue(call['url'].endswith('&_rticket=1800000000003'))
        self.assertEqual(call['headers']['x-khronos'], '1800000000')
        self.assertEqual(call['headers']['x-helios'], base64.b64encode(bytes(36)).decode('ascii'))
        self.assertEqual(call['headers']['x-medusa'], base64.b64encode(bytes(100)).decode('ascii'))
        self.assertEqual(self.namespace['_playback_host_pref'], 'reading.snssdk.com')
        self.cache_set.assert_called_once_with(('vmtracks', VID), result[VID], ttl=18000)

    def test_video_tab_sends_no_body_and_uses_74732_profile(self):
        model = model_payload()

        def responder(record):
            parsed = urlsplit(record['url'])
            if parsed.path == '/reading/bookapi/video_tab/multi_video_model/v1/':
                return video_tab_response(VID, model)
            return {'code': 0, 'data': {}}

        self.build_transport(responder)
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
        self.assertEqual(self.identity_calls, [1])
        # Two empty preload hosts, then video_tab on the first mirror.
        self.assertEqual(len(self.http_calls), 3)
        self.assertEqual(len(self.signer_posts), 3)
        call = self.http_calls[2]
        parsed = urlsplit(call['url'])
        self.assertEqual((call['method'], parsed.netloc, parsed.path),
                         ('GET', 'api5-normal-sinfonlineb.fqnovel.com',
                          '/reading/bookapi/video_tab/multi_video_model/v1/'))
        self.assertIsNone(call['data'])
        self.assertNotIn('content-encoding', call['headers'])
        self.assertNotIn('x-ss-stub', call['headers'])
        self.assertEqual(call['headers']['user-agent'], VIDEO_TAB_UA)
        self.assertEqual(call['headers']['x-ss-req-ticket'], '1800000000003')
        signed = self.signer_posts[2]
        self.assertEqual(signed['url'], 'http://127.0.0.1:1/sign-v5-device')
        self.assertNotIn('body_base64', signed['payload'])
        self.assertIsNone(signed['body'])
        self.assertEqual(signed['payload']['headers'], {})
        query = parse_qs(parsed.query, keep_blank_values=True)
        self.assertEqual(query['version_code'], ['74732'])
        self.assertEqual(query['version_name'], ['7.4.7.32'])
        self.assertEqual(query['video_id'], [VID])
        self.assertEqual(query['video_id_type'], ['0'])
        self.assertEqual(query['device_level'], ['1'])
        self.assertEqual(query['need_all_video_definition'], ['1'])
        self.assertEqual(query['need_mp4_align'], ['0'])
        self.assertEqual(query['use_os_player'], ['0'])
        self.assertEqual(query['video_platform'], ['1024'])
        self.assertEqual(query['source'], ['0'])
        self.assertEqual(query['from_video_id'], [''])
        self.assertEqual(query['_rticket'], ['1800000000003'])
        self.assertNotIn('ts', query)
        self.assertNotIn('x-ss-stub', call['headers'])
        self.assertTrue(call['url'].endswith('&_rticket=1800000000003'))
        self.assertEqual(self.namespace['_playback_host_pref'], 'api5-normal-sinfonlineb.fqnovel.com')
        # Every preload attempt before it carried a gzip body.
        for prior in self.http_calls[:2]:
            self.assertTrue(prior['data'].startswith(b'\x1f\x8b'))
            self.assertEqual(prior['headers']['content-encoding'], 'gzip')

    def test_current_app_sends_gzip_flat_body_and_okhttp_user_agent(self):
        model = model_payload()
        expected_body = {
            'video_id': VID, 'video_id_type': 0, 'device_level': 4,
            'need_all_video_definition': True, 'need_mp4_align': False, 'use_os_player': False,
            'video_platform': 1024, 'source': 4, 'from_video_id': ''}

        def responder(record):
            parsed = urlsplit(record['url'])
            if parsed.path == '/novel/player/video_model/v1/':
                return current_app_response(model)
            return {'code': 0, 'data': {}}

        self.build_transport(responder)
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/720p.mp4')
        self.assertEqual(self.identity_calls, [1])
        # Two preload hosts + three video_tab hosts, then currentApp on reading.
        self.assertEqual(len(self.http_calls), 6)
        self.assertEqual(len(self.signer_posts), 6)
        call = self.http_calls[5]
        parsed = urlsplit(call['url'])
        self.assertEqual((call['method'], parsed.netloc, parsed.path),
                         ('POST', 'reading.snssdk.com', '/novel/player/video_model/v1/'))
        sent = call['data']
        self.assertTrue(sent.startswith(b'\x1f\x8b'))
        self.assertEqual(json.loads(gzip.decompress(sent)), expected_body)
        self.assertEqual(call['headers']['content-encoding'], 'gzip')
        self.assertEqual(call['headers']['x-ss-stub'], hashlib.md5(sent).hexdigest().upper())
        self.assertEqual(call['headers']['user-agent'], 'okhttp/4.12.0')
        signed = self.signer_posts[5]
        self.assertEqual(signed['body'], sent)
        self.assertEqual(signed['payload']['headers'], {'x-ss-stub': call['headers']['x-ss-stub']})
        query = parse_qs(parsed.query, keep_blank_values=True)
        self.assertEqual(query['version_code'], ['74732'])
        self.assertEqual(query['version_name'], ['7.4.7.32'])
        self.assertEqual(query['manifest_version_code'], ['74732'])
        self.assertEqual(query['_rticket'], ['1800000000003'])
        self.assertNotIn('ts', query)
        self.assertNotIn('normal_session_id', query)
        self.assertNotIn('cold_start_session_id', query)
        self.assertNotIn('klink_egdi', query)
        self.assertEqual(self.namespace['_playback_host_pref'], 'reading.snssdk.com')
        self.cache_set.assert_called_once_with(('vmtracks', VID), result[VID], ttl=18000)

    def test_old_ladder_uses_device_signer_when_signer_is_configured(self):
        old_model = model_payload(definitions=('1080p',))
        old_body = {
            'biz_param': {'detail_page_version': 0, 'device_level': 3, 'disable_digg_stat': False,
                          'need_all_video_definition': True, 'need_mp4_align': False,
                          'use_os_player': False, 'use_server_dns': False, 'video_platform': 1024},
            'mixed_video_id_map': {'1004': [VID]}}

        def responder(record):
            parsed = urlsplit(record['url'])
            if parsed.path == '/novel/player/multi_video_model/v1/':
                return {'code': 0, 'data': {'1004': {VID: {'video_model': json.dumps(old_model)}}}}
            return {'code': 0, 'data': {}}

        self.build_transport(responder)
        result = self.tracks([VID], force=True)
        self.assertEqual(result[VID][0]['main_url'], 'https://cdn.example/1080p.mp4')
        # Nine empty modern attempts, then the old multi_video_model route succeeds.
        self.assertEqual(len(self.http_calls), 10)
        self.assertEqual(len(self.signer_posts), 10)
        self.assertTrue(all(post['url'].endswith('/sign-v5-device') for post in self.signer_posts))
        call = self.http_calls[-1]
        parsed = urlsplit(call['url'])
        self.assertEqual((call['method'], parsed.netloc, parsed.path),
                         ('POST', 'api5-normal-sinfonlineb.fqnovel.com',
                          '/novel/player/multi_video_model/v1/'))
        sent = call['data']
        # The verified raw multi_video_model contract keeps raw JSON (no gzip).
        self.assertFalse(sent.startswith(b'\x1f\x8b'))
        self.assertEqual(json.loads(sent), old_body)
        self.assertNotIn('content-encoding', call['headers'])
        self.assertEqual(call['headers']['x-ss-stub'], hashlib.md5(sent).hexdigest().upper())
        self.assertEqual(self.signer_posts[-1]['body'], sent)
        self.assertEqual(self.signer_posts[-1]['payload']['headers'],
                         {'x-ss-stub': call['headers']['x-ss-stub']})
        query = parse_qs(parsed.query, keep_blank_values=True)
        self.assertEqual(query['version_code'], ['73932'])
        self.assertEqual(query['version_name'], ['7.3.9.32'])
        self.assertEqual(query['_rticket'], ['1800000000003'])
        self.assertEqual(query['device_id'], [IDENTITY['device_id']])
        self.assertNotIn('ts', query)
        self.assertEqual(self.namespace['_playback_host_pref'], 'api5-normal-sinfonlineb.fqnovel.com')
        self.cache_set.assert_called_once_with(('vmtracks', VID), result[VID], ttl=18000)

    def test_api_once_uses_identity_override_and_v5_device_then_legacy_v5_signer_when_false(self):
        self.build_transport(lambda record: {'code': 0, 'data': {}})
        snapshot = {'device_id': '1234567890123456', 'iid': '2345678901234567',
                    'protocol_profile': {'version_code': '73932', 'user-agent': 'fixture-ua',
                                         'resolution': '1280*2772', 'normal_session_id': 'must-not-leak'}}
        self.namespace['_api_once']('POST', '/novel/player/video_model/v1/', {'x': 1}, None,
                                    host='reading.snssdk.com', identity=snapshot, v5_device=True)
        self.assertEqual(self.identity_calls, [])
        self.assertEqual(len(self.http_calls), 1)
        query = parse_qs(urlsplit(self.http_calls[0]['url']).query)
        self.assertEqual(query['device_id'], ['1234567890123456'])
        self.assertEqual(query['version_code'], ['73932'])
        self.assertEqual(query['resolution'], ['1280*2772'])
        self.assertEqual(self.http_calls[0]['headers']['user-agent'], 'fixture-ua')
        self.assertEqual(len(self.signer_posts), 1)
        # Same playback path with v5_device=False => existing sign_v5, never the device endpoint.
        legacy = []
        def old_v5(base_url, headers, body):
            legacy.append((base_url, dict(headers), body))
            proof_headers = {'x-khronos': '1800000000', 'x-ss-req-ticket': '1800000000003'}
            if body is not None:
                proof_headers['x-ss-stub'] = hashlib.md5(body).hexdigest().upper()
            return {'url': base_url + '&ts=1800000000&_rticket=1800000000003', 'headers': proof_headers}
        self.namespace['sign_v5'] = old_v5
        self.namespace['_api_once']('POST', '/novel/player/video_model/v1/', {'x': 2}, None,
                                    host='reading.snssdk.com', identity=snapshot)
        self.assertEqual(len(legacy), 1)
        self.assertEqual(len(self.signer_posts), 1)
        self.assertEqual(len(self.http_calls), 2)
        query = parse_qs(urlsplit(self.http_calls[1]['url']).query)
        self.assertEqual(query['ts'], ['1800000000'])
        self.assertEqual(query['_rticket'], ['1800000000003'])
        self.assertEqual(self.http_calls[1]['headers']['x-khronos'], '1800000000')

    def test_api_once_without_identity_override_fails_closed_on_missing_committed_identity(self):
        self.build_transport()
        self.namespace['committed_identity_loader'] = None
        with self.assertRaises(RuntimeError) as caught:
            self.namespace['_api_once']('POST', '/novel/player/video_model/v1/', {'x': 1}, None,
                                        identity=None, v5_device=True)
        self.assertEqual(getattr(caught.exception, 'code', None), 'IDENTITY_NOT_COMMITTED')
        self.assertEqual(self.http_calls, [])
        self.assertEqual(self.signer_posts, [])

    def test_non_playback_path_keeps_existing_signer_even_when_v5_device_is_true(self):
        self.build_transport(lambda record: {'code': 0, 'data': {}})
        legacy = []
        self.namespace['sign'] = lambda url, headers, body=None: (
            legacy.append((url, dict(headers), body)) or {'x-argus': 'fixture', 'x-gorgon': 'fixture',
                                                           'x-khronos': '1800000000'})
        snapshot = {'device_id': '1234567890123456', 'protocol_profile': {'version_code': '73932'}}
        self.namespace['_api_once']('GET', '/reading/bookapi/bookmall/tab/v', None, None,
                                    identity=snapshot, v5_device=True)
        self.assertEqual(len(legacy), 1)
        self.assertEqual(self.signer_posts, [])
        self.assertEqual(len(self.http_calls), 1)
        self.assertIsNone(self.http_calls[0]['data'])
        self.assertEqual(self.http_calls[0]['headers']['x-argus'], 'fixture')


class ApiThreadingTests(unittest.TestCase):
    """api() forwards identity/v5_device only when requested; legacy _api_once mocks stay compatible."""

    def load_api(self, once):
        namespace = {
            'time': types.SimpleNamespace(sleep=lambda _delay: None),
            'requests': requests,
            'RiskControlError': RiskControlError, 'AuthExpiredError': AuthExpiredError,
            'UpstreamResponseError': UpstreamResponseError,
            'HOST': 'model-0.example', '_API_HOSTS': ('model-0.example',), '_api_host_pref': None,
            '_HQ_TRANSIENT_CODES': {110001, 100001, 100002}, '_HQ_TRANSIENT_TRIES': 2,
            'refresh_session': lambda: None,
            '_api_once': once,
        }
        return load_functions({'api'}, namespace)

    def test_forwards_identity_and_v5_device_to_api_once(self):
        calls = []

        def once(method, path, body, extra_query, signed=True, host=None, *, identity=None, v5_device=False):
            calls.append({'method': method, 'path': path, 'body': body, 'extra_query': extra_query,
                          'signed': signed, 'host': host, 'identity': identity, 'v5_device': v5_device})
            return {'code': 0, 'data': {}}

        namespace = self.load_api(once)
        snapshot = {'device_id': '1234567890123456', 'protocol_profile': {'version_code': '74732'}}
        namespace['api']('POST', '/novel/player/video_model/v1/', {'video_id': VID}, None,
                         max_retries=1, max_hosts=1, host_snapshot=('reading.snssdk.com',),
                         identity=snapshot, v5_device=True)
        self.assertEqual(calls, [{
            'method': 'POST', 'path': '/novel/player/video_model/v1/',
            'body': {'video_id': VID}, 'extra_query': None, 'signed': True,
            'host': 'reading.snssdk.com', 'identity': snapshot, 'v5_device': True}])

    def test_legacy_api_once_monkeypatch_without_new_keywords_still_works(self):
        calls = []

        def legacy_once(method, path, body, extra_query, signed=True, host=None):
            calls.append((method, path, body, extra_query, signed, host))
            return {'code': 0}

        namespace = self.load_api(legacy_once)
        namespace['api']('GET', '/catalog/list', signed=True, host_snapshot=('model-0.example',))
        self.assertEqual(calls, [('GET', '/catalog/list', None, None, True, 'model-0.example')])


if __name__ == '__main__':
    unittest.main()

