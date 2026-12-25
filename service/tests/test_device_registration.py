"""Registration I/O is injected; no real profile, endpoint or signer is used."""
import json
import gzip
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import uuid
import types
from urllib.parse import parse_qs, urlsplit

from service.device_identity import DeviceIdentityStore, IdentityError, RegistrationResult
from service.device_registration import DeviceRegistrar, IdentityWorker, CandidateValidator, CandidateTransport, NativeRegistrationEncoder


WORK = Path(__file__).resolve().parents[2] / '_work' / 'device-registration-tests'


class DeviceRegistrationTests(unittest.TestCase):
    def setUp(self):
        WORK.mkdir(parents=True, exist_ok=True)
        self.directory = tempfile.TemporaryDirectory(prefix='case-', dir=WORK)
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def test_encoder_preflight_requires_local_files_and_matching_library(self):
        runtime = self.root / 'runtime'
        library = runtime / 'capture/registration/libEncryptor.so'
        leaf = runtime / 'sign/registration-encoder.jar'
        dependency = runtime / 'sign/unidbg-sign.jar'
        java = runtime / 'jre/bin' / ('java.exe' if os.name == 'nt' else 'java')
        for path in (library, leaf, dependency, java):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'local-fixture')
        expected = hashlib.sha256(b'local-fixture').hexdigest()
        with patch('service.device_registration._ENCRYPTOR_HASH', expected):
            encoder = NativeRegistrationEncoder(runtime, self.root / 'data')
            self.assertTrue(encoder.available())
            leaf.unlink()
            self.assertFalse(encoder.available())
            leaf.write_bytes(b'local-fixture')
            library.write_bytes(b'changed-local-fixture')
            self.assertFalse(encoder.available())

    def test_registration_uses_seed_and_frozen_profile_without_accounts(self):
        seen = []
        def encode(payload):
            seen.append(json.loads(gzip.decompress(payload)))
            return b'encoded-fixture'
        def post(url, payload, headers):
            self.assertTrue(payload == b'encoded-fixture')
            self.assertNotIn('cookie', {key.lower() for key in headers})
            self.assertNotIn('x-tt-token', {key.lower() for key in headers})
            self.assertIn('tt_data=a', url)
            return 200, {'device_id_str': '210', 'install_id_str': '310'}
        registrar = DeviceRegistrar(self.root, encode=encode, post=post)
        profile = {'aid': '8662', 'version_code': '74732', 'version_name': '7.4.7.32', 'channel': 'fixture'}
        store = DeviceIdentityStore(self.root / 'data', profile=profile)
        committed = store.ensure_identity(registrar)
        self.assertEqual(seen[0]['magic_tag'], 'ss_app_log')
        self.assertTrue(seen[0]['header']['cdid'] == committed['cdid'])
        self.assertEqual(seen[0]['header']['version_code'], 74732)
        self.assertNotIn('device_id', seen[0]['header'])
        self.assertNotIn('install_id', seen[0]['header'])

    def test_production_registration_uses_new_anonymous_json_profile(self):
        seen = []
        def post(url, payload, headers):
            seen.append((url, json.loads(payload), headers))
            return 200, {'device_id_str': '210', 'install_id_str': '310'}
        registrar = DeviceRegistrar(self.root, post=post)
        self.assertTrue(registrar.available())
        committed = DeviceIdentityStore(self.root / 'data').ensure_identity(registrar)
        self.assertEqual(committed['device_id'], '210')
        self.assertEqual(committed['iid'], '310')
        url, body, headers = seen[0]
        self.assertEqual(url, 'https://log.snssdk.com/service/2/device_register/?aid=8662&app_name=novelread')
        self.assertEqual(body['magic_tag'], 'ss_app_log')
        self.assertEqual(body['header']['device_model'], 'V2364A')
        self.assertEqual(body['header']['device_brand'], 'vivo')
        self.assertEqual(body['header']['device_manufacturer'], 'vivo')
        self.assertEqual(body['header']['channel'], 'seo_laxin_pc_android')
        self.assertEqual(body['header']['os_version'], '15')
        self.assertEqual(body['header']['os_api'], 35)
        self.assertEqual(body['header']['version_code'], 74732)
        self.assertEqual(body['header']['resolution'], '1440x2560')
        self.assertEqual(body['header']['density_dpi'], 640)
        self.assertEqual(body['header']['cdid'], committed['cdid'])
        self.assertEqual(headers['Content-Type'], 'application/json; charset=utf-8')
        self.assertNotIn('Cookie', headers)

    def test_registered_candidate_retries_validation_without_registering_again(self):
        registrations, validations = [], []
        def register(seed):
            registrations.append(1)
            return RegistrationResult.from_response({'device_id': '210', 'install_id': '310'}, http_status=200)
        def validate(candidate):
            validations.append(1)
            return len(validations) == 2
        worker = IdentityWorker(DeviceIdentityStore(self.root / 'data'), register, validate, delays=(0,))
        worker.start()
        self.assertTrue(worker.wait(3))
        self.assertEqual(worker.store.status()['phase'], 'committed')
        self.assertEqual(len(registrations), 1)
        self.assertEqual(len(validations), 2)
        worker.close()

    def test_close_after_encoding_prevents_a_new_registration_post(self):
        entered, release = threading.Event(), threading.Event()
        posts = []
        class Encoder:
            def __call__(self, payload):
                entered.set()
                release.wait(2)
                return b'encoded-fixture'
            def close(self):
                release.set()
        registrar = DeviceRegistrar(self.root, encode=Encoder(), post=lambda *args: posts.append(1))
        worker = IdentityWorker(DeviceIdentityStore(self.root / 'cancel'), registrar, lambda candidate: True, delays=())
        worker.start()
        self.assertTrue(entered.wait(2))
        worker.close()
        self.assertTrue(worker.wait(2))
        self.assertEqual(posts, [])
        self.assertNotEqual(worker.store.status()['phase'], 'committed')

    def test_candidate_probe_rejects_boolean_and_float_business_success(self):
        candidate = {'device_id': '210', 'iid': '310', 'cdid': str(uuid.uuid4())}
        for invalid in (False, 0.0):
            response = types.SimpleNamespace(status_code=200, json=lambda: {'code': invalid})
            sdk = types.SimpleNamespace(CFG={'base_query': {}, 'session_headers': {}}, HOST='fixture.invalid',
                                        sign=lambda *args: {}, http_request=lambda *args, **kwargs: response)
            with self.subTest(kind=type(invalid).__name__), self.assertRaises(IdentityError):
                CandidateTransport(sdk, candidate)('GET', '/reading/user/info/v')

    def test_candidate_probe_cannot_override_identity_with_query_or_mutate_profile(self):
        seen = []
        candidate = {'device_id': '210', 'iid': '310', 'cdid': str(uuid.uuid4()),
                     'protocol_profile': {'version_code': '74732'}}
        response = types.SimpleNamespace(status_code=200, json=lambda: {'code': 0})
        def http(method, url, **kwargs):
            seen.append(parse_qs(urlsplit(url).query))
            return response
        sdk = types.SimpleNamespace(CFG={'base_query': {}, 'session_headers': {}}, HOST='fixture.invalid',
                                    sign=lambda *args: {}, http_request=http)
        transport = CandidateTransport(sdk, candidate)
        candidate['protocol_profile']['version_code'] = '99999'
        with self.assertRaises(IdentityError):
            transport('GET', '/reading/user/info/v', query={'device_id': '999'})
        transport('GET', '/reading/user/info/v')
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0]['version_code'], ['74732'])

    def test_candidate_video_model_probe_uses_native_signer_and_literal_query(self):
        candidate = {'device_id': '1234567890123456', 'iid': '2345678901234567',
                     'cdid': '11111111-2222-4333-8444-555555555555',
                     'protocol_profile': {'version_code': '74732', 'resolution': '1280*2772'}}
        seen = {}
        def apply_headers(headers, path, now_ms):
            seen['applied'] = (path, now_ms, dict(headers))
            headers['x-test-playback'] = '1'
        def sign(url, headers, payload):
            seen['url'] = url
            seen['sign_headers'] = dict(headers)
            seen['payload'] = payload
            return {'x-test-signature': 'native'}
        def http(method, url, **kwargs):
            seen['method'], seen['http_url'] = method, url
            seen['headers'], seen['data'] = dict(kwargs['headers']), kwargs['data']
            return types.SimpleNamespace(status_code=200, json=lambda: {'code': 0})
        sdk = types.SimpleNamespace(
            CFG={'base_query': {'aid': '8662', 'resolution': '1280*2772'}, 'session_headers': {}},
            HOST='fixture.invalid',
            _apply_playback_request_headers=apply_headers,
            sign=sign,
            sign_v5=lambda *args: (_ for _ in ()).throw(AssertionError('portable V5 signer used')),
            http_request=http)
        path = '/reading/bookapi/video_tab/video_model/v1/'
        CandidateTransport(sdk, candidate)(
            'GET', path,
            query={'video_id': '12345678', 'need_all_video_definition': '1'})
        parsed = urlsplit(seen['url'])
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.path, path)
        self.assertIn('resolution=1280%2A2772', parsed.query)
        self.assertEqual(query['resolution'], ['1280*2772'])
        self.assertEqual(query['device_id'], ['1234567890123456'])
        self.assertEqual(query['video_id'], ['12345678'])
        self.assertEqual(seen['applied'][0], path)
        self.assertEqual(query['ts'], [str(seen['applied'][1] // 1000)])
        self.assertEqual(query['_rticket'], [str(seen['applied'][1])])
        self.assertEqual(seen['sign_headers'], {'x-test-playback': '1'})
        self.assertIsNone(seen['payload'])
        self.assertIsNone(seen['data'])
        self.assertEqual(seen['http_url'], seen['url'])
        self.assertEqual(seen['headers']['x-test-playback'], '1')
        self.assertEqual(seen['headers']['x-test-signature'], 'native')

    def test_candidate_playback_model_post_uses_gzip_native_signature(self):
        candidate = {'device_id': '1234567890123456', 'iid': '2345678901234567',
                     'cdid': '11111111-2222-4333-8444-555555555555',
                     'protocol_profile': {'version_code': '74732', 'resolution': '1280*2772'}}
        body = {'biz_param': {'detail_page_version': 0, 'device_level': 3,
                              'disable_digg_stat': False, 'need_all_video_definition': True,
                              'need_mp4_align': False, 'use_os_player': False,
                              'disable_video_relate_book': False, 'use_server_dns': True,
                              'use_server_dns_scene': 'cold_start_stage', 'video_platform': 1024},
                'mixed_video_id_map': {'1004': ['1234567890']}, 'dr_scene': 'player'}
        seen = {}
        def apply_headers(headers, path, now_ms):
            seen['applied'] = (path, now_ms, dict(headers))
            headers.update({'content-type': 'application/json; charset=utf-8',
                            'x-test-playback': '1'})
        def sign(url, headers, payload):
            seen['url'] = url
            seen['sign_headers'] = dict(headers)
            seen['payload'] = payload
            return {'x-test-signature': 'native'}
        def http(method, url, **kwargs):
            seen['method'], seen['http_url'] = method, url
            seen['headers'], seen['data'] = dict(kwargs['headers']), kwargs['data']
            return types.SimpleNamespace(status_code=200, json=lambda: {'code': 0, 'data': {}})
        sdk = types.SimpleNamespace(
            CFG={'base_query': {'aid': '8662', 'resolution': '1280*2772'}, 'session_headers': {}},
            HOST='fixture.invalid',
            _apply_playback_request_headers=apply_headers,
            sign=sign,
            sign_v5=lambda *args: (_ for _ in ()).throw(AssertionError('portable V5 signer used')),
            http_request=http)
        path = '/novel/player/multi_video_model/player/v1'
        CandidateTransport(sdk, candidate)('POST', path, body=body)
        raw = json.dumps(body, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
        compressed = gzip.compress(raw, mtime=0)
        parsed = urlsplit(seen['url'])
        query = parse_qs(parsed.query)
        self.assertEqual(seen['method'], 'POST')
        self.assertEqual(parsed.path, path)
        self.assertEqual(seen['data'], compressed)
        self.assertIs(seen['payload'], seen['data'])
        self.assertEqual(json.loads(gzip.decompress(seen['data'])), body)
        self.assertEqual(seen['headers']['content-encoding'], 'gzip')
        self.assertEqual(seen['headers']['content-type'], 'application/json; charset=utf-8')
        self.assertEqual(seen['headers']['x-ss-stub'], hashlib.md5(compressed).hexdigest().upper())
        self.assertEqual(seen['sign_headers']['x-ss-stub'], seen['headers']['x-ss-stub'])
        self.assertEqual(seen['applied'][0], path)
        self.assertEqual(seen['applied'][2]['content-encoding'], 'gzip')
        self.assertEqual(query['device_id'], ['1234567890123456'])
        self.assertEqual(query['resolution'], ['1280*2772'])
        self.assertEqual(query['ts'], [str(seen['applied'][1] // 1000)])
        self.assertEqual(query['_rticket'], [str(seen['applied'][1])])
        self.assertEqual(seen['http_url'], seen['url'])
        self.assertEqual(seen['headers']['x-test-playback'], '1')
        self.assertEqual(seen['headers']['x-test-signature'], 'native')

    def candidate_validator_environment(self, transport=None, session=None):
        sid, vid = '7663491547907755033', '1234567890'
        account_session = session if session is not None else {}
        account = types.SimpleNamespace(
            load_session=lambda: dict(account_session),
            _session_identity=lambda value: (value.get('uid'), value.get('cookie'), value.get('token')))
        sdk = types.SimpleNamespace(
            _episodes_body=lambda series_id: {'series_id': series_id},
            _content_type_for=lambda value, video_id: 1004,
            video_model_tracks=lambda model: model.get('video_list', []) if isinstance(model, dict) else [])
        calls = []
        def default_read(method, path, *, query=None, body=None, session=None):
            calls.append({'method': method, 'path': path, 'query': query, 'body': body,
                          'passes_session': session is not None,
                          'session': dict(session) if session else None})
            if path == '/reading/bookapi/bookmall/tab/v':
                return {'code': 0, 'data': {'video_data': [{'series_id': sid}]}}
            if path == '/novel/player/multi_video_detail/v1/':
                return {'code': 0, 'data': {sid: {'video_data': {
                    'series_id': sid, 'content_type': 1004,
                    'video_list': [{'vid_index': 1, 'vid': vid}]}}}}
            if path == '/novel/player/multi_video_model/player/v1':
                return {'code': 0, 'data': {'1004': {vid: {'video_model': json.dumps({
                    'video_list': [{'main_url': 'https://cdn.example/episode.mp4'}]})}}}}
            if path == '/reading/user/info/v':
                return {'code': 0, 'data': {'user_id': '12345678', 'is_login': True}}
            if path == '/reading/bookapi/read_history/list/v':
                return {'code': 0, 'data': {'data_list': []}}
            if path == '/reading/bookapi/bookshelf/video/list/v':
                return {'code': 0, 'data': {'video_shelf_info': []}}
            raise AssertionError(path)
        validator = CandidateValidator(sdk, account, transport_factory=lambda candidate: transport or default_read)
        return validator, calls, sid, vid

    def test_candidate_validator_uses_model_post_and_does_not_require_video_tab(self):
        validator, calls, _sid, _vid = self.candidate_validator_environment()
        self.assertTrue(validator({'device_id': '7011', 'iid': '7101', 'cdid': str(uuid.uuid4())}))
        paths = [(call['method'], call['path']) for call in calls]
        self.assertIn(('POST', '/novel/player/multi_video_model/player/v1'), paths)
        self.assertNotIn(('GET', '/reading/bookapi/video_tab/video_model/v1/'), paths)
        model_call = next(call for call in calls if call['path'] == '/novel/player/multi_video_model/player/v1')
        self.assertEqual(model_call['body']['mixed_video_id_map'], {'1004': ['1234567890']})
        self.assertEqual(model_call['body']['dr_scene'], 'player')
        self.assertEqual(model_call['body']['biz_param'], {
            'detail_page_version': 0, 'device_level': 3, 'disable_digg_stat': False,
            'disable_video_relate_book': False,
            'need_all_video_definition': True, 'need_mp4_align': False,
            'use_os_player': False, 'use_server_dns': True,
            'use_server_dns_scene': 'cold_start_stage', 'video_platform': 1024})
        self.assertTrue(model_call['passes_session'])

    def test_candidate_validator_video_tab_is_only_optional_recovery(self):
        validator, calls, sid, vid = self.candidate_validator_environment()
        def read(method, path, *, query=None, body=None, session=None):
            calls.append({'method': method, 'path': path, 'query': query, 'body': body})
            if path == '/reading/bookapi/bookmall/tab/v':
                return {'code': 0, 'data': {}}
            if path == '/novel/player/multi_video_detail/v1/':
                return {'code': 0, 'data': {sid: {'video_data': {
                    'series_id': sid, 'content_type': 1004,
                    'video_list': [{'vid_index': 1, 'vid': vid}]}}}}
            if path == '/novel/player/multi_video_model/player/v1':
                return {'code': 0, 'data': {}}
            if path == '/reading/bookapi/video_tab/video_model/v1/':
                return {'code': 0, 'data': {'video_model': json.dumps({
                    'video_list': [{'main_url': 'https://cdn.example/fallback.mp4'}]})}}
            raise AssertionError(path)
        validator.transport_factory = lambda candidate: read
        self.assertTrue(validator({'device_id': '7011', 'iid': '7101', 'cdid': str(uuid.uuid4())}))
        paths = [(call['method'], call['path']) for call in calls]
        self.assertEqual(paths[-2:], [('POST', '/novel/player/multi_video_model/player/v1'),
                                      ('GET', '/reading/bookapi/video_tab/video_model/v1/')])

    def test_candidate_validator_default_transport_binds_candidate_and_uses_native_model_post(self):
        sid, vid = '7663491547907755033', '1234567890'
        session_cookie = 'fixture-' + 'cookie'
        session_token = 'fixture-' + 'token'
        session = {'cookie': session_cookie, 'token': session_token, 'uid': '12345678'}
        account = types.SimpleNamespace(
            load_session=lambda: dict(session),
            _session_identity=lambda value: (value.get('uid'), value.get('cookie'), value.get('token')))
        native_calls, v5_calls, http_calls, applied_headers = [], [], [], []
        def sign(url, headers, payload):
            native_calls.append({'url': url, 'headers': dict(headers), 'payload': payload})
            return {'x-test-signature': 'native'}
        def sign_v5(*args):
            v5_calls.append(args)
            raise AssertionError('portable V5 signer must not be used')
        def apply_headers(headers, path, now_ms):
            applied_headers.append({'path': path, 'now_ms': now_ms, 'headers': dict(headers)})
            headers['x-reading-request'] = f'{now_ms}-123456789'
        def http(method, url, **kwargs):
            parsed = urlsplit(url)
            http_calls.append({'method': method, 'path': parsed.path, 'query': parse_qs(parsed.query),
                               'headers': dict(kwargs.get('headers') or {}), 'data': kwargs.get('data')})
            path = parsed.path
            if path == '/reading/bookapi/bookmall/tab/v':
                payload = {'code': 0, 'data': {'video_data': [{'series_id': sid}]}}
            elif path == '/novel/player/multi_video_detail/v1/':
                payload = {'code': 0, 'data': {sid: {'video_data': {
                    'series_id': sid, 'content_type': 1004,
                    'video_list': [{'vid_index': 1, 'vid': vid}]}}}}
            elif path == '/novel/player/multi_video_model/player/v1':
                payload = {'code': 0, 'data': {'1004': {vid: {'video_model': json.dumps({
                    'video_list': [{'main_url': 'https://cdn.example/episode.mp4'}]})}}}}
            elif path == '/reading/user/info/v':
                payload = {'code': 0, 'data': {'user_id': '12345678', 'is_login': True}}
            elif path == '/reading/bookapi/read_history/list/v':
                payload = {'code': 0, 'data': {'data_list': []}}
            elif path == '/reading/bookapi/bookshelf/video/list/v':
                payload = {'code': 0, 'data': {'video_shelf_info': []}}
            else:
                raise AssertionError(path)
            return types.SimpleNamespace(status_code=200, json=lambda value=payload: value)
        sdk = types.SimpleNamespace(
            CFG={'base_query': {'aid': '8662', 'version_code': '73932', 'resolution': '1280*2772'},
                 'session_headers': {'x-tt-store-region': 'cn'}},
            HOST='api5-normal-sinfonlineb.fqnovel.com',
            _apply_playback_request_headers=apply_headers,
            sign=sign, sign_v5=sign_v5, http_request=http,
            _episodes_body=lambda series_id: {'series_id': series_id},
            _content_type_for=lambda value, video_id: 1004,
            video_model_tracks=lambda model: model.get('video_list', []) if isinstance(model, dict) else [])
        candidate = {'device_id': '7011000000000001', 'iid': '7101000000000001',
                     'cdid': '11111111-2222-4333-8444-555555555555',
                     'protocol_profile': {'version_code': '74732', 'resolution': '1280*2772'}}
        validator = CandidateValidator(sdk, account)
        self.assertTrue(validator(candidate))
        self.assertEqual(v5_calls, [])
        self.assertEqual(len(native_calls), 6)
        model_call = next(call for call in native_calls
                          if urlsplit(call['url']).path == '/novel/player/multi_video_model/player/v1')
        parsed = urlsplit(model_call['url'])
        query = parse_qs(parsed.query)
        self.assertEqual(parsed.path, '/novel/player/multi_video_model/player/v1')
        self.assertEqual(query['device_id'], [candidate['device_id']])
        self.assertEqual(query['iid'], [candidate['iid']])
        self.assertEqual(query['cdid'], [candidate['cdid']])
        self.assertEqual(query['resolution'], ['1280*2772'])
        self.assertEqual(query['version_code'], ['74732'])
        self.assertEqual(len(applied_headers), 1)
        applied = applied_headers[0]
        self.assertEqual(applied['path'], parsed.path)
        self.assertEqual(query['ts'], [str(applied['now_ms'] // 1000)])
        self.assertEqual(query['_rticket'], [str(applied['now_ms'])])
        expected_body = {
            'biz_param': {'detail_page_version': 0, 'device_level': 3, 'disable_digg_stat': False,
                          'disable_video_relate_book': False,
                          'need_all_video_definition': True, 'need_mp4_align': False,
                          'use_os_player': False, 'use_server_dns': True,
                          'use_server_dns_scene': 'cold_start_stage', 'video_platform': 1024},
            'mixed_video_id_map': {'1004': [vid]}, 'dr_scene': 'player'}
        self.assertEqual(json.loads(gzip.decompress(model_call['payload'])), expected_body)
        self.assertEqual(model_call['headers']['x-ss-stub'],
                         hashlib.md5(model_call['payload']).hexdigest().upper())
        self.assertEqual(model_call['headers']['content-encoding'], 'gzip')
        self.assertEqual(model_call['headers']['content-type'], 'application/json; charset=utf-8')
        self.assertEqual(model_call['headers']['x-reading-request'],
                         f"{applied['now_ms']}-123456789")
        self.assertEqual(model_call['headers']['x-tt-token'], session_token)
        self.assertEqual(model_call['headers']['cookie'],
                         f"{session_cookie}; install_id={candidate['iid']}")
        for call in native_calls:
            values = parse_qs(urlsplit(call['url']).query)
            self.assertEqual(values['device_id'], [candidate['device_id']])
            self.assertEqual(values['iid'], [candidate['iid']])
            self.assertEqual(values['cdid'], [candidate['cdid']])
        detail_calls = [call for call in native_calls
                        if urlsplit(call['url']).path == '/novel/player/multi_video_detail/v1/']
        self.assertEqual(len(detail_calls), 1)
        self.assertEqual(detail_calls[0]['headers'].get('content-encoding'), 'gzip')
        self.assertEqual(json.loads(gzip.decompress(detail_calls[0]['payload']))['series_id'], sid)
        model_http = next(call for call in http_calls
                          if call['path'] == '/novel/player/multi_video_model/player/v1')
        self.assertEqual(model_http['headers']['x-test-signature'], 'native')
        self.assertEqual(model_http['headers']['cookie'],
                         f"{session_cookie}; install_id={candidate['iid']}")
        user_calls = [call for call in http_calls if call['path'] == '/reading/user/info/v']
        self.assertEqual(user_calls[0]['headers']['cookie'], session_cookie)
        self.assertEqual(user_calls[0]['headers']['x-tt-token'], session_token)

    def test_registered_candidate_with_session_commits_and_restart_does_not_register_again(self):
        legacy = {'device_id': '401', 'iid': '501', 'cdid': str(uuid.uuid4()), 'registered': True,
                  'source': 'bundled', 'normal_session_id': str(uuid.uuid4()) + '#1',
                  'cold_start_session_id': str(uuid.uuid4())}
        data = self.root / 'data'
        data.mkdir(parents=True, exist_ok=True)
        (data / 'desktop-device.json').write_text(json.dumps(legacy), encoding='utf-8')
        cookie_value = 'fixture-' + 'cookie'
        session = {'cookie': cookie_value, 'token': 'fixture-' + 'token', 'uid': '12345678'}
        validator, calls, _sid, _vid = self.candidate_validator_environment(session=session)
        registrations = []
        def register(seed):
            registrations.append(dict(seed))
            return RegistrationResult.from_response(
                {'device_id': '7011000000000001', 'install_id': '7101000000000001'}, http_status=200)
        store = DeviceIdentityStore(data, profile={'version_code': '74732', 'version_name': '7.4.7.32'})
        worker = IdentityWorker(store, register, validator, require_session_validation=True, delays=(0,))
        worker.start()
        try:
            self.assertTrue(worker.wait(5))
        finally:
            worker.close()
        self.assertEqual(store.status()['phase'], 'committed')
        committed = store.committed_identity()
        self.assertEqual(committed['device_id'], '7011000000000001')
        self.assertNotEqual(committed['device_id'], legacy['device_id'])
        self.assertEqual(len(registrations), 1)
        model_calls = [call for call in calls if call['path'] == '/novel/player/multi_video_model/player/v1']
        self.assertEqual(len(model_calls), 1)
        self.assertEqual(model_calls[0]['method'], 'POST')
        self.assertTrue(all(call['path'] != '/reading/bookapi/video_tab/video_model/v1/' for call in calls))
        self.assertTrue(any(call['path'] == '/reading/user/info/v' and call['session'].get('cookie') == cookie_value
                            for call in calls))
        restarted = DeviceIdentityStore(data, profile={'version_code': '74732', 'version_name': '7.4.7.32'})
        repeated = restarted.ensure_identity(
            lambda seed: (_ for _ in ()).throw(AssertionError('restart must not re-register')))
        self.assertEqual(repeated, committed)
        self.assertEqual(restarted.status()['phase'], 'committed')
        self.assertEqual(len(registrations), 1)
        self.assertEqual(restarted.committed_identity()['device_id'], committed['device_id'])


if __name__ == '__main__':
    unittest.main()
