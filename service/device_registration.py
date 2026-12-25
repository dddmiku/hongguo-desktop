"""Single-install anonymous registration and bounded background migration.

No device pool, bundled-ID fallback, advertising IDs or account writes. The
encoder is a separate immutable leaf; production signer JARs are never rebuilt.
"""
from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
import ssl
import subprocess
import threading
import time
from urllib.parse import quote, urlencode
import urllib.error
import urllib.request
import os
import uuid
from contextlib import contextmanager
try:
    import network
except ImportError:
    from . import network

try:
    from .device_identity import DeviceIdentityStore, IdentityError, RegistrationResult
except ImportError:
    from device_identity import DeviceIdentityStore, IdentityError, RegistrationResult


REGISTRATION_PROFILE = {
    'aid': '8662', 'app_name': 'novelread', 'package': 'com.phoenix.read',
    'version_code': '74732', 'version_name': '7.4.7.32', 'update_version_code': '74732',
    'manifest_version_code': '74732', 'channel': 'seo_laxin_pc_android', 'device_platform': 'android',
    'device_type': 'V2364A', 'device_brand': 'vivo', 'device_manufacturer': 'vivo',
    'host_abi': 'arm64-v8a', 'os': 'Android', 'os_version': '15', 'os_api': '35',
    'resolution': '1440*2560', 'dpi': '640', 'language': 'zh',
    'rom_version': 'V417IR release-keys', 'passport-sdk-version': '5051452',
    'user-agent': 'com.phoenix.read/74732 (Linux; U; Android 15; zh_CN_#Hans; V2364A; Build/V417IR;tt-ok/3.12.13.20)',
    'sdk_version_code': '403024451', 'sdk_target_version': '30',
    'sdk_version': '6.18.0', 'sdk_flavor': 'cnInner', 'git_hash': '30e8a4b',
}
_ENCRYPTOR_HASH = 'e8cdc23d52b38509342c8a84a16fe2b18e381064cd41435d166c6436cd9769ca'


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, target):
        return None


class NativeRegistrationEncoder:
    """One bounded encoder subprocess, with no URL or credential arguments."""
    def __init__(self, runtime, data):
        self.runtime, self.data = Path(runtime), Path(data)
        self.stop = threading.Event()
        self._guard = threading.Lock()
        self._process = None

    def available(self):
        """Check local prerequisites without starting Java or touching the network."""
        library = self.runtime / 'capture/registration/libEncryptor.so'
        leaf = self.runtime / 'sign/registration-encoder.jar'
        dependency = self.runtime / 'sign/unidbg-sign.jar'
        java = self.runtime / 'jre/bin' / ('java.exe' if os.name == 'nt' else 'java')
        if self.stop.is_set() or not all(path.is_file() for path in (library, leaf, dependency, java)):
            return False
        try:
            return hashlib.sha256(library.read_bytes()).hexdigest() == _ENCRYPTOR_HASH
        except OSError:
            return False

    def __call__(self, payload):
        try:
            # The leaf CLI accepts JSON and performs GZIP itself. Injectable
            # encoders receive canonical gzip bytes for exact transport tests.
            json_utf8 = gzip.decompress(payload)
            if len(json_utf8) > 65536 or not isinstance(json.loads(json_utf8), dict):
                raise ValueError()
        except Exception:
            raise IdentityError('REGISTRATION_REJECTED') from None
        library = self.runtime / 'capture/registration/libEncryptor.so'
        leaf = self.runtime / 'sign/registration-encoder.jar'
        dependency = self.runtime / 'sign/unidbg-sign.jar'
        java = self.runtime / 'jre/bin' / ('java.exe' if os.name == 'nt' else 'java')
        if (self.stop.is_set() or not all(path.is_file() for path in (library, leaf, dependency, java))
                or hashlib.sha256(library.read_bytes()).hexdigest() != _ENCRYPTOR_HASH):
            raise IdentityError('REGISTRATION_UNAVAILABLE')
        self.data.mkdir(parents=True, exist_ok=True)
        with self._guard:
            if self.stop.is_set():
                raise IdentityError('REGISTRATION_UNAVAILABLE')
            process = subprocess.Popen([
                str(java), '-Djava.io.tmpdir=' + str(self.data), '-Djna.tmpdir=' + str(self.data),
                '-Xmx256m', '-cp', os.pathsep.join((str(leaf), str(dependency))),
                'com.hongguo.registration.TtEncryptLeaf', str(library), str(self.data / 'encoder-root')],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            self._process = process
        try:
            first = True
            deadline = time.monotonic() + 45
            while not self.stop.is_set() and time.monotonic() < deadline:
                try:
                    output, _ = process.communicate(input=json_utf8 if first else None, timeout=0.5)
                    if process.returncode != 0 or not output or len(output) > 1048576:
                        raise IdentityError('REGISTRATION_FAILED')
                    return output
                except subprocess.TimeoutExpired:
                    first = False
            raise IdentityError('REGISTRATION_UNAVAILABLE')
        finally:
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=5)
            with self._guard:
                if self._process is process:
                    self._process = None

    def close(self):
        self.stop.set()
        with self._guard:
            if self._process is not None and self._process.poll() is None:
                self._process.kill()


class DeviceRegistrar:
    def __init__(self, runtime, *, data=None, encode=None, post=None):
        # Production uses the official JSON registration contract. A caller
        # that explicitly injects an encoder keeps the legacy encoded path for
        # offline compatibility tests.
        self.encoder = encode
        self._json = encode is None
        self.post = post or self._post
        self._stop = threading.Event()

    def available(self):
        """JSON registration has no local encoder prerequisites."""
        if self._json:
            return not self._stop.is_set()
        check = getattr(self.encoder, 'available', None)
        return not self._stop.is_set() and (not callable(check) or check())

    @staticmethod
    def _post(url, payload, headers):
        # Registration is anonymous and never follows a credential-setting redirect.
        opener = urllib.request.build_opener(
            _NoRedirect(),
            urllib.request.HTTPSHandler(context=ssl.create_default_context()),
            network.urllib_proxy_handler(),
        )
        request = urllib.request.Request(url, data=payload, headers=headers, method='POST')
        try:
            with opener.open(request, timeout=20) as response:
                raw, status = response.read(524289), response.status
            if len(raw) > 524288:
                raise IdentityError('REGISTRATION_REJECTED')
            return status, json.loads(raw)
        except Exception:
            raise IdentityError('REGISTRATION_FAILED') from None

    def __call__(self, seed):
        if self._stop.is_set():
            raise IdentityError('REGISTRATION_UNAVAILABLE')
        profile = dict(seed.get('protocol_profile') or REGISTRATION_PROFILE)
        installation = uuid.UUID(seed['installation_id'])
        if self._json:
            header = {
                'aid': int(profile.get('aid') or 8662),
                'app_name': profile.get('app_name') or 'novelread',
                'package': profile.get('package') or 'com.phoenix.read',
                'app_version': profile.get('version_name') or '7.4.7.32',
                'version_code': int(profile.get('version_code') or 74732),
                'update_version_code': int(profile.get('update_version_code') or 74732),
                'manifest_version_code': int(profile.get('manifest_version_code') or 74732),
                'sdk_version': profile.get('sdk_version') or '6.18.0',
                'device_platform': profile.get('device_platform') or 'android',
                'os': 'Android' if str(profile.get('os') or '').lower() == 'android' else profile.get('os') or 'Android',
                'os_version': profile.get('os_version') or '15',
                'os_api': int(profile.get('os_api') or 35),
                'device_model': profile.get('device_type') or 'V2364A',
                'device_brand': profile.get('device_brand') or 'vivo',
                'device_manufacturer': profile.get('device_manufacturer') or 'vivo',
                'density_dpi': int(profile.get('dpi') or 640),
                'display_density': 'mdpi',
                'resolution': str(profile.get('resolution') or '1440*2560').replace('*', 'x'),
                'language': profile.get('language') or 'zh',
                'timezone': 8,
                'access': profile.get('ac') or 'wifi',
                'channel': profile.get('channel') or 'seo_laxin_pc_android',
                'cdid': seed['cdid'],
                'openudid': hashlib.sha256((str(installation) + '/openudid').encode()).hexdigest()[:16],
            }
            body = {'magic_tag': 'ss_app_log', 'header': header, '_gen_time': int(time.time() * 1000)}
            payload = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
            url = 'https://log.snssdk.com/service/2/device_register/?' + urlencode({
                'aid': str(header['aid']), 'app_name': header['app_name'],
            })
            status, response = self.post(url, payload, {'Content-Type': 'application/json; charset=utf-8',
                                                        'User-Agent': profile.get('user-agent', 'com.phoenix.read/74732')})
            return RegistrationResult.from_response(response, http_status=status)
        header = {key: profile[key] for key in ('aid', 'channel', 'package', 'app_name', 'sdk_version',
                  'sdk_flavor', 'git_hash', 'os_version') if key in profile}
        for source, target in (('version_name', 'app_version'), ('device_type', 'device_model'),
                               ('device_brand', 'device_brand'), ('device_manufacturer', 'device_manufacturer'),
                               ('host_abi', 'cpu_abi'), ('rom_version', 'rom_version'), ('language', 'language'),
                               ('resolution', 'resolution')):
            if profile.get(source):
                header[target] = profile[source]
        for key in ('aid', 'version_code', 'update_version_code', 'manifest_version_code',
                    'sdk_version_code', 'sdk_target_version', 'os_api'):
            if profile.get(key):
                header[key] = int(profile[key])
        header.update(os='Android', device_platform='android', app_version_minor='', not_request_sender=1,
                      guest_mode=0, release_build='', cdid=seed['cdid'], req_id=seed['req_id'],
                      clientudid=str(uuid.uuid5(installation, 'clientudid')),
                      openudid=hashlib.sha256((str(installation) + '/openudid').encode()).hexdigest()[:16],
                      tz_name='Asia/Shanghai', tz_offset=28800, timezone=8)
        body = {'header': header, 'magic_tag': 'ss_app_log', '_gen_time': int(time.time() * 1000)}
        compressed = gzip.compress(json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode(), mtime=0)
        encrypted = self.encoder(compressed)
        if self._stop.is_set():
            raise IdentityError('REGISTRATION_UNAVAILABLE')
        if not isinstance(encrypted, bytes) or not encrypted or len(encrypted) > 1048576:
            raise IdentityError('REGISTRATION_REJECTED')
        url = 'https://log.snssdk.com/service/2/device_register/?' + urlencode({'req_id': seed['req_id'], 'tt_data': 'a'})
        status, response = self.post(url, encrypted, {'Content-Type': 'application/octet-stream;tt-data=a',
                                                     'User-Agent': profile.get('user-agent', 'com.phoenix.read/74732')})
        return RegistrationResult.from_response(response, http_status=status)

    def close(self):
        self._stop.set()
        close = getattr(self.encoder, 'close', None) if self.encoder is not None else None
        if callable(close):
            close()


class CandidateTransport:
    """Read-only probes signed under an explicit immutable candidate snapshot."""
    ALLOWED = frozenset(('/reading/bookapi/bookmall/tab/v', '/novel/player/multi_video_detail/v1/',
        '/novel/player/multi_video_model/v1/', '/novel/player/multi_video_model/player/v1',
        '/reading/bookapi/video_tab/video_model/v1/', '/reading/user/info/v',
        '/reading/bookapi/read_history/list/v', '/reading/bookapi/bookshelf/video/list/v'))

    @staticmethod
    def _playback_model_path(path):
        return path.startswith(('/novel/player/video_model/', '/novel/player/multi_video_model/',
                                '/reading/bookapi/video_tab/'))

    @staticmethod
    def _canonical_query(values):
        encoder = lambda value: quote(str(value), safe='*~')
        return '&'.join(f'{encoder(key)}={encoder(value)}' for key, value in values.items())

    def __init__(self, sdk, candidate):
        self.sdk, self.candidate = sdk, dict(candidate)
        self.candidate['protocol_profile'] = dict(candidate.get('protocol_profile') or {})

    def __call__(self, method, path, *, query=None, body=None, session=None):
        if path not in self.ALLOWED or method not in ('GET', 'POST'):
            raise IdentityError('SESSION_VALIDATION_FAILED')
        profile = self.candidate.get('protocol_profile') or {}
        protected = {'device_id', 'iid', 'cdid'} | set(profile)
        if query and any(key in protected for key in query):
            raise IdentityError('SESSION_VALIDATION_FAILED')
        omitted = {'package', 'user-agent', 'sdk_version', 'sdk_version_code', 'sdk_target_version', 'sdk_flavor', 'git_hash'}
        playback = self._playback_model_path(path)
        values = {**self.sdk.CFG['base_query'], **{key: value for key, value in profile.items() if key not in omitted},
                  **{key: self.candidate[key] for key in ('device_id', 'iid', 'cdid')}, **(query or {})}
        now_ms = int(time.time() * 1000)
        values['ts'] = str(now_ms // 1000)
        values['_rticket'] = str(now_ms)
        url = 'https://' + self.sdk.HOST + path + '?' + urlencode(values)
        headers = dict(self.sdk.CFG.get('session_headers') or {})
        # Never inherit the active account from global request state.
        for key in tuple(headers):
            if key.lower() in ('cookie', 'x-tt-token', 'authorization'):
                headers.pop(key)
        if profile.get('user-agent'):
            headers['user-agent'] = profile['user-agent']
        if session:
            for source, target in (('cookie', 'cookie'), ('token', 'x-tt-token')):
                if session.get(source):
                    headers[target] = session[source]
            if playback and headers.get('cookie'):
                parts = []
                for part in headers['cookie'].split(';'):
                    item = part.strip()
                    if item and not item.lower().startswith('install_id='):
                        parts.append(item)
                parts.append('install_id=' + self.candidate['iid'])
                headers['cookie'] = '; '.join(parts)
        payload = None
        if body is not None:
            encoded = json.dumps(body, separators=(',', ':'), ensure_ascii=False).encode('utf-8')
            payload = gzip.compress(encoded, mtime=0)
            headers.update({'content-type': 'application/json; charset=utf-8', 'content-encoding': 'gzip',
                            'x-ss-stub': hashlib.md5(payload).hexdigest().upper()})
        if playback:
            apply_headers = getattr(self.sdk, '_apply_playback_request_headers', None)
            if callable(apply_headers):
                apply_headers(headers, path, now_ms)
        try:
            headers.update(self.sdk.sign(url, headers, payload))
            response = self.sdk.http_request(method, url, data=payload, headers=headers,
                                             timeout=(5, 15), allow_redirects=False)
            if response.status_code != 200:
                raise IdentityError('SESSION_VALIDATION_FAILED')
            data = response.json()
            if not isinstance(data, dict) or type(data.get('code')) not in (str, int) or data.get('code') not in (0, '0'):
                raise IdentityError('SESSION_VALIDATION_FAILED')
            return data
        except Exception:
            raise IdentityError('SESSION_VALIDATION_FAILED') from None
        finally:
            headers.clear()


def _first_series(value, depth=0):
    if depth > 7:
        return None
    if isinstance(value, dict):
        for key in ('series_id', 'book_id'):
            candidate = value.get(key)
            if candidate is not None and str(candidate).isdigit() and 8 <= len(str(candidate)) <= 24:
                return str(candidate)
        for key in ('video_data', 'cell_data', 'tab_item', 'data'):
            if key in value:
                found = _first_series(value[key], depth + 1)
                if found:
                    return found
    elif isinstance(value, list):
        for item in value[:100]:
            found = _first_series(item, depth + 1)
            if found:
                return found
    return None


def _normalize_candidate_model(raw):
    for _ in range(4):
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except (TypeError, ValueError):
                return None
        if not isinstance(raw, dict):
            return None
        if 'video_model' in raw:
            raw = raw['video_model']
            continue
        return raw if isinstance(raw.get('video_list'), list) else None
    return None


def _candidate_video_model(response, wanted):
    """Find only the requested episode's model in verified nested response shapes."""
    wanted = str(wanted)

    def find(node, depth=0):
        if depth > 6:
            return None
        if isinstance(node, dict):
            declared = node.get('video_id') or node.get('vid')
            if declared not in (None, '') and str(declared) == wanted:
                model = _normalize_candidate_model(node)
                if model is not None:
                    return model
            for key, value in node.items():
                if str(key) == wanted:
                    model = _normalize_candidate_model(value)
                    if model is not None:
                        return model
            for value in node.values():
                model = find(value, depth + 1)
                if model is not None:
                    return model
        elif isinstance(node, list):
            for value in node[:20]:
                model = find(value, depth + 1)
                if model is not None:
                    return model
        return None

    return find(response)


class CandidateValidator:
    """At most one content candidate and read-only current-account checks."""
    def __init__(self, sdk, account, *, write_lock=None, transport_factory=None, stop=None):
        self.sdk, self.account = sdk, account
        self.write_lock = write_lock or threading.RLock()
        self.transport_factory = transport_factory or (lambda candidate: CandidateTransport(sdk, candidate))
        self.stop = stop or threading.Event()
        self._origin = None

    def __call__(self, candidate):
        session = dict(self.account.load_session() or {})
        self._origin = self.account._session_identity(session)
        try:
            read = self.transport_factory(candidate)
            sid = None
            try:
                feed = read('GET', '/reading/bookapi/bookmall/tab/v', query={
                    'tab_type': '26', 'tab_index': '0', 'offset': '0', 'stream_count': '1',
                    'client_req_type': '2', 'client_template': '2', 'screen_width_px': '900'})
                sid = _first_series(feed.get('data'))
            except Exception:
                pass
            # One established public fixture, never scan a catalogue looking for a success.
            sid = sid or '7663491547907755033'
            if self.stop.is_set():
                return False
            detail = read('POST', '/novel/player/multi_video_detail/v1/', body=self.sdk._episodes_body(sid))
            value = (detail.get('data') or {}).get(sid)
            video = value.get('video_data') if isinstance(value, dict) else None
            if not isinstance(video, dict) or str(video.get('series_id') or sid) != sid:
                return False
            episodes = video.get('video_list')
            if not isinstance(episodes, list) or not episodes:
                return False
            episode = next((item for item in episodes if isinstance(item, dict) and str(item.get('vid_index')) == '1'), None)
            if episode is None:
                return False
            vid = str(episode.get('vid') or '')
            if not vid.isdigit() or not 8 <= len(vid) <= 24 or self.stop.is_set():
                return False
            content_type = 1004
            mapper = getattr(self.sdk, '_content_type_for', None)
            if callable(mapper):
                try:
                    content_type = mapper(video.get('content_type') or video.get('genre'), vid)
                except Exception:
                    content_type = 1004
            model_body = {
                'biz_param': {
                    'detail_page_version': 0, 'device_level': 3, 'disable_digg_stat': False,
                    'disable_video_relate_book': False,
                    'need_all_video_definition': True, 'need_mp4_align': False,
                    'use_os_player': False, 'use_server_dns': True,
                    'use_server_dns_scene': 'cold_start_stage', 'video_platform': 1024,
                },
                'mixed_video_id_map': {str(content_type): [vid]},
                'dr_scene': 'player',
            }
            model = None
            try:
                result = read('POST', '/novel/player/multi_video_model/player/v1',
                              body=model_body, session=session)
                model = _candidate_video_model(result, vid)
            except Exception:
                model = None
            tracks = self._candidate_tracks(model)
            if not tracks:
                # The current player POST is authoritative. The older video_tab
                # GET is optional recovery only and must never be required when
                # the verified POST succeeds.
                try:
                    result = read('GET', '/reading/bookapi/video_tab/video_model/v1/',
                                  query={'video_id': vid, 'need_all_video_definition': '1'})
                    data = result.get('data') if isinstance(result, dict) else None
                    declared = None
                    if isinstance(data, dict):
                        declared = data.get('video_id') or data.get('vid')
                    if isinstance(result, dict):
                        declared = declared or result.get('video_id') or result.get('vid')
                    if declared in (None, '') or str(declared) == vid:
                        fallback = data.get('video_model') if isinstance(data, dict) else None
                        fallback = _normalize_candidate_model(fallback)
                        if fallback is not None:
                            model = fallback
                            tracks = self._candidate_tracks(model)
                except Exception:
                    tracks = []
            if not tracks:
                return False
            if session.get('cookie') or session.get('token'):
                if self.stop.is_set():
                    return False
                info = read('GET', '/reading/user/info/v', session=session).get('data')
                uid = str((info or {}).get('user_id') or (info or {}).get('user_id_str') or (info or {}).get('uid') or '')
                if not uid or uid in ('0', '-1') or (info or {}).get('is_login') is False:
                    return False
                # Compare raw UID only if the session stores the same numeric namespace.
                prior_uid = str(session.get('uid') or '')
                if prior_uid.isdigit() and uid != prior_uid:
                    return False
                for path, key, query in (
                    ('/reading/bookapi/read_history/list/v', 'data_list', {'book_type': '2', 'offset': '0', 'limit': '1',
                     'query_soft_deleted': 'false', 'is_first_load': 'false', 'last_min_read_timestamp_ms': '0', 'full_field': 'false'}),
                    ('/reading/bookapi/bookshelf/video/list/v', 'video_shelf_info', None)):
                    if self.stop.is_set():
                        return False
                    data = read('GET', path, query=query, session=session).get('data')
                    if not isinstance(data, dict) or not isinstance(data.get(key), list):
                        return False
            return not self.stop.is_set() and self._origin == self.account._session_identity(self.account.load_session() or {})
        except Exception:
            return False
        finally:
            session.clear()

    def _candidate_tracks(self, model):
        if model is None:
            return []
        extractor = getattr(self.sdk, 'video_model_tracks', None)
        if not callable(extractor):
            return []
        tracks = extractor(model)
        if not isinstance(tracks, list):
            return []
        return [track for track in tracks
                if isinstance(track, dict) and isinstance(track.get('main_url'), str)
                and track.get('main_url').startswith(('https://', 'http://'))]

    @contextmanager
    def commit_guard(self):
        with self.write_lock:
            if self.stop.is_set() or self._origin != self.account._session_identity(self.account.load_session() or {}):
                raise IdentityError('SESSION_VALIDATION_FAILED')
            yield


class IdentityWorker:
    """Bounded attempts per startup; durable candidates never re-register."""
    def __init__(self, store, registrar, validator, *, require_session_validation=False,
                 delays=(5, 30), commit_guard=None, committed=None):
        self.store, self.registrar, self.validator = store, registrar, validator
        self.required = require_session_validation
        self.delays = tuple(max(0, min(float(delay), 300)) for delay in delays[:4])
        self.commit_guard, self.committed = commit_guard, committed
        self._stop, self._done = threading.Event(), threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            return
        self.store.prepare(require_session_validation=self.required)
        self._thread = threading.Thread(target=self._run, name='device-registration', daemon=True)
        self._thread.start()

    def _validate(self, candidate):
        if self._stop.is_set():
            return False
        return self.validator(candidate) is True and not self._stop.is_set()

    def _run(self):
        try:
            for attempt in range(len(self.delays) + 1):
                if self._stop.is_set():
                    return
                try:
                    self.store.ensure_identity(self.registrar, self._validate,
                        require_session_validation=self.required, commit_guard=self.commit_guard)
                    if callable(self.committed) and not self._stop.is_set():
                        self.committed()
                    return
                except IdentityError:
                    if attempt == len(self.delays) or self._stop.wait(self.delays[attempt]):
                        return
        finally:
            self._done.set()

    def wait(self, timeout=None):
        return self._done.wait(timeout)

    def close(self):
        self._stop.set()
        close = getattr(self.registrar, 'close', None)
        if callable(close):
            close()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)
