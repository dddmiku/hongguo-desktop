# Adapted protocol leaf SDK; provenance: service/vendor/README.md.
"""Content protocol leaf SDK for the managed desktop gateway.

Signing is supplied only by its owned loopback signer; no emulator or captured user session fallback.
红果桌面片单：参考 1.5.40 公开片单、搜索和详情，读取条目 → 投影季数摘要 → 交给 Provider；
沿用原函数参数，季数由 rank_metadata 提取，不因字段缺失额外查询。
"""
import sys, os, json, time, hashlib, re, subprocess, threading, gzip, base64
from urllib.parse import unquote, urlsplit
import urllib3
import requests
from network import create_session
from . import safeguards as SG
from .safeguards import RiskControlError, AuthExpiredError
from search_protocol import select_search_tab
IMPERSONATE = os.environ.get('IMPERSONATE', 'chrome')
HONGGUO_PROXY = os.environ.get('HONGGUO_PROXY', '').strip()
try:
    from curl_cffi import requests as _cffi
    _HAS_CFFI = True
except Exception:
    _cffi = None
    _HAS_CFFI = False

def _ext_proxies():
    return {'http': HONGGUO_PROXY, 'https': HONGGUO_PROXY} if HONGGUO_PROXY else None
import threading as _th
_tls = _th.local()

def _ext_session():
    s = getattr(_tls, 'ext', None)
    if s is None:
        if _HAS_CFFI and IMPERSONATE:
            s = _cffi.Session()
        else:
            s = create_session()
        _tls.ext = s
    return s

def http_request(method, url, **kw):
    """对外部(红果/CDN)发请求: 线程本地 Session 复用连接 + TLS 证书校验 + 代理。
    curl_cffi 未安装或 IMPERSONATE 为空 → 透明退回原生 requests(行为不变)。"""
    if kw.get('verify') is False:
        raise ValueError('TLS certificate verification cannot be disabled')
    kw.setdefault('verify', True)
    if HONGGUO_PROXY:
        kw.setdefault('proxies', _ext_proxies())
    s = _ext_session()
    if _HAS_CFFI and IMPERSONATE:
        kw.setdefault('impersonate', IMPERSONATE)
    return s.request(method, url, **kw)
urllib3.disable_warnings()
HERE = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.environ.get('HONGGUO_CONTENT_CONFIG') or os.path.join(HERE, 'config.json')
CFG = json.load(open(CFG_PATH, encoding='utf-8-sig'))
HOST = CFG['api_host']
_pool = None
session_loader = None
identity_loader = None
committed_identity_loader = None
IMAGE_SHRINK = 'W3siaW1hZ2VfdHlwZSI6MywiaW1hZ2Vfd2lkdGgiOjkwMCwic2hyaW5rX3R5cGUiOjN9LHsiaW1h\nZ2VfdHlwZSI6NCwiaW1hZ2Vfd2lkdGgiOjU0LCJzaHJpbmtfdHlwZSI6NH1d\n'
SIGN_SERVERS = [s.strip() for s in (os.environ.get('SIGN_SERVER') or '').split(',') if s.strip()]
SIGN_TOKEN = ''
SIGN_LIST = (os.environ.get('HG_SIGN_LIST') or '').strip().lower() in ('1', 'true', 'yes', 'on')
_sign_rr = [0]
_sign_rr_lock = threading.Lock()

def _next_sign_server():
    with _sign_rr_lock:
        i = _sign_rr[0] % len(SIGN_SERVERS)
        _sign_rr[0] = (_sign_rr[0] + 1) % max(1, len(SIGN_SERVERS))
        return SIGN_SERVERS[i]

def _sign_session():
    """对本机签名服务的线程本地 Session(keep-alive, 省每签名一次握手/TIME_WAIT)。"""
    s = getattr(_tls, 'sign', None)
    if s is None:
        s = create_session(local=True)
        _tls.sign = s
    return s

def _sign_auth_headers():
    token = globals().get('SIGN_TOKEN', '')
    if not token:
        return {}
    if not isinstance(token, str) or re.fullmatch(r'[0-9a-f]{64}', token) is None:
        raise RuntimeError('Owned signing service is not configured')
    return {'Authorization': 'Bearer ' + token}

def _trusted_api_host(host):
    if (not isinstance(host, str) or not host or len(host) > 253
            or host.startswith('.') or host.endswith('.') or '..' in host):
        return False
    host = host.lower()
    for label in host.split('.'):
        if (not label or len(label) > 63 or label.startswith('-') or label.endswith('-')
                or re.fullmatch(r'[a-z0-9-]+', label) is None):
            return False
    for domain in ('fqnovel.com', 'snssdk.com'):
        if host == domain or (host.endswith('.' + domain) and len(host) > len(domain) + 1):
            return True
    return False

def _canonical_api_path(path):
    if (not isinstance(path, str) or not path.startswith('/') or '//' in path
            or '\\' in path or '%' in path):
        return False
    if any(ord(ch) <= 32 or ord(ch) > 126 for ch in path):
        return False
    return all(segment not in ('.', '..') for segment in path.split('/'))

def _valid_signing_url(url):
    if not isinstance(url, str) or not url.startswith('https://') or not 1 <= len(url) <= 8192:
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        return False
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return False
    if (parsed.scheme != 'https' or not _trusted_api_host(parsed.hostname)
            or parsed.username is not None or parsed.password is not None
            or parsed.fragment or '#' in url or port not in (None, 443)
            or not _canonical_api_path(parsed.path)):
        return False
    return url.count('?') <= 1

def _trusted_v5_path(path):
    if not _canonical_api_path(path):
        return False
    return any(path.startswith(prefix) and len(path) > len(prefix)
               for prefix in ('/novel/player/multi_video_model/',
                              '/novel/player/video_model/',
                              '/reading/bookapi/video_tab/'))

def sign(url, headers, body=None):
    if not SIGN_SERVERS:
        raise RuntimeError('Owned signing service is not configured')
    if not _valid_signing_url(url):
        raise RuntimeError('Invalid signing request')
    auth_headers = _sign_auth_headers()
    session = _sign_session()
    payload = {'url': url, 'headers': headers}
    if body is not None:
        payload['body_base64'] = base64.b64encode(body).decode('ascii')
    for _ in range(len(SIGN_SERVERS)):
        base = _next_sign_server()
        try:
            response = session.post(base.rstrip('/') + '/sign', json=payload,
                                    headers=auth_headers, timeout=40)
            response.raise_for_status()
            result = response.json()
            if isinstance(result, dict) and 'error' not in result and {'x-argus', 'x-gorgon', 'x-khronos'} <= {str(key).lower() for key in result}:
                return result
        except Exception:
            continue
    raise RuntimeError('Owned signing service is unavailable')

_V5_SECURITY_HEADERS = frozenset(('x-argus', 'x-gorgon', 'x-helios', 'x-khronos', 'x-ladon', 'x-medusa'))

class V5SigningError(RuntimeError):
    """Playback signing failed; callers must not fall back to the retired signer."""

def _v5_query_pairs(raw_query):
    if not raw_query:
        return []
    pairs = []
    seen = set()
    for component in raw_query.split('&'):
        name, separator, value = component.partition('=')
        if not name or not separator or '?' in component:
            return None
        try:
            decoded_name = unquote(name, encoding='utf-8', errors='strict')
            decoded_value = unquote(value, encoding='utf-8', errors='strict')
        except UnicodeError:
            return None
        if (decoded_name in seen or decoded_name in ('ts', '_rticket')
                or any(ord(char) < 32 or ord(char) == 127 for char in decoded_name + decoded_value)):
            return None
        if _v5_encode_component(decoded_name) != name or _v5_encode_component(decoded_value) != value:
            return None
        seen.add(decoded_name)
        pairs.append((decoded_name, decoded_value))
    return pairs

def _v5_encode_component(value):
    raw = value.encode('utf-8')
    return ''.join(
        chr(byte) if (48 <= byte <= 57 or 65 <= byte <= 90 or 97 <= byte <= 122
                      or byte in (45, 46, 95, 126, 42)) else f'%{byte:02X}'
        for byte in raw)

def _v5_valid_base_url(url):
    if not _valid_signing_url(url) or url.count('?') != 1:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if not _trusted_v5_path(parsed.path):
        return False
    pairs = _v5_query_pairs(parsed.query)
    if not pairs:
        return False
    device_ids = [value for name, value in pairs if name == 'device_id']
    return len(device_ids) == 1 and re.fullmatch(r'[1-9][0-9]{9,23}', device_ids[0]) is not None

def _v5_request_headers(headers):
    if not isinstance(headers, dict):
        return None
    stub = headers.get('x-ss-stub')
    if stub is not None and (not isinstance(stub, str) or re.fullmatch(r'[0-9A-Fa-f]{32}', stub) is None):
        return None
    # Cookies, tokens and account headers are never forwarded to the signer.
    return {'x-ss-stub': stub} if stub is not None else {}

def _v5_validated_response(result, base_url, body):
    def invalid():
        raise V5SigningError('Owned V5 signing service returned an invalid response')
    if not isinstance(result, dict) or set(result) != {'url', 'headers'}:
        invalid()
    final_url, signed = result.get('url'), result.get('headers')
    if not isinstance(final_url, str) or not isinstance(signed, dict):
        invalid()
    try:
        base, final = urlsplit(base_url), urlsplit(final_url)
        base_port, final_port = base.port, final.port
    except ValueError:
        invalid()
    if (final.scheme != 'https' or final.username is not None or final.password is not None
            or final.fragment or final.netloc != base.netloc or final.path != base.path
            or final_port not in (None, 443) or base_port not in (None, 443)):
        invalid()
    if base.query:
        if not final.query.startswith(base.query + '&'):
            invalid()
        tail = final.query[len(base.query) + 1:]
    else:
        tail = final.query
    tuned = re.fullmatch(r'ts=([0-9]{1,12})&_rticket=([0-9]{1,16})', tail)
    if tuned is None:
        invalid()
    timestamp, ticket = tuned.groups()
    expected_names = set(_V5_SECURITY_HEADERS) | {'x-ss-req-ticket'}
    if body is not None:
        expected_names.add('x-ss-stub')
    if set(signed) != expected_names:
        invalid()
    for value in signed.values():
        if (not isinstance(value, str) or len(value) > 8192
                or re.search(r'[\x00-\x1f\x7f]', value)):
            invalid()
    if signed['x-khronos'] != timestamp or signed['x-ss-req-ticket'] != ticket:
        invalid()
    if re.fullmatch(r'[0-9A-Fa-f]{52}', signed['x-gorgon']) is None:
        invalid()
    for name, byteorder in (('x-argus', 'little'), ('x-ladon', 'big')):
        try:
            raw = base64.b64decode(signed[name], validate=True)
        except Exception:
            invalid()
        if len(raw) != 4 or int.from_bytes(raw, byteorder) != int(timestamp):
            invalid()
    for name, minimum in (('x-helios', 36), ('x-medusa', 100)):
        try:
            raw = base64.b64decode(signed[name], validate=True)
        except Exception:
            invalid()
        if len(raw) < minimum:
            invalid()
    if body is not None:
        if signed['x-ss-stub'] != hashlib.md5(body).hexdigest().upper():
            invalid()
    elif 'x-ss-stub' in signed:
        invalid()
    return final_url, dict(signed)

def sign_v5(base_url, headers, body=None):
    """Sign one playback request and return the tuned URL plus signer-owned headers."""
    if not SIGN_SERVERS:
        raise V5SigningError('Owned V5 signing service is not configured')
    if not _v5_valid_base_url(base_url):
        raise V5SigningError('Invalid V5 signing request')
    request_headers = _v5_request_headers(headers)
    if request_headers is None or (body is not None and not isinstance(body, (bytes, bytearray))):
        raise V5SigningError('Invalid V5 signing request')
    raw_body = None if body is None else bytes(body)
    if raw_body is None:
        if request_headers:
            raise V5SigningError('Invalid V5 signing request')
    elif (request_headers.get('x-ss-stub') != hashlib.md5(raw_body).hexdigest().upper()):
        raise V5SigningError('Invalid V5 signing request')
    payload = {'url': base_url, 'headers': request_headers}
    if raw_body is not None:
        payload['body_base64'] = base64.b64encode(raw_body).decode('ascii')
    try:
        auth_headers = _sign_auth_headers()
    except RuntimeError:
        raise V5SigningError('Owned V5 signing service is unavailable') from None
    session = _sign_session()
    invalid_response = False
    for _ in range(len(SIGN_SERVERS)):
        base = _next_sign_server()
        try:
            response = session.post(base.rstrip('/') + '/sign-v5', json=payload,
                                    headers=auth_headers, timeout=15)
            response.raise_for_status()
            try:
                final_url, signed = _v5_validated_response(response.json(), base_url, raw_body)
            except V5SigningError:
                invalid_response = True
                continue
            return {'url': final_url, 'headers': signed}
        except V5SigningError:
            raise
        except Exception:
            continue
    if invalid_response:
        raise V5SigningError('Owned V5 signing service returned an invalid response')
    raise V5SigningError('Owned V5 signing service is unavailable')

_HQ_DEVICE_TYPE = os.environ.get('HG_DEVICE_TYPE') or 'V2364A'
_HQ_USER_AGENT = os.environ.get('HG_USER_AGENT') or 'com.phoenix.read/74732 (Linux; U; Android 15; zh_CN_#Hans; V2364A; Build/V417IR;tt-ok/3.12.13.20)'
try:
    if str(CFG['base_query'].get('device_type') or '').startswith('audit'):
        CFG['base_query']['device_type'] = _HQ_DEVICE_TYPE
    _ua = str(CFG['session_headers'].get('user-agent') or '')
    if not _ua or 'audit' in _ua.lower():
        CFG['session_headers']['user-agent'] = _HQ_USER_AGENT
except Exception:
    pass
_API_HOSTS = [h.strip() for h in os.environ.get('HG_API_HOSTS', '').split(',') if h.strip()] or ['api5-normal-sinfonlinea.fqnovel.com', 'api5-normal-sinfonlineb.fqnovel.com', 'api5-normal-sinfonlinec.fqnovel.com', 'reading.snssdk.com', 'api3-normal-sinfonlinea.fqnovel.com', 'api3-normal-sinfonlineb.fqnovel.com', 'api5-normal.fqnovel.com', 'api.fqnovel.com']
_api_host_pref = None
_PLAYBACK_API_HOSTS = []
_playback_host_pref = None
_PLAYBACK_ROUTES = []
_PLAYBACK_PROFILE = {}
_playback_route_health = {}
_playback_host_health = {}


def _default_playback_routes():
    return [
        {'id': 'player', 'kind': 'player_bucket', 'method': 'POST',
         'path': '/novel/player/multi_video_model/player/v1'},
        {'id': 'multi', 'kind': 'multi_bucket', 'method': 'POST',
         'path': '/novel/player/multi_video_model/v1/'},
        {'id': 'single', 'kind': 'single', 'method': 'POST',
         'path': '/novel/player/video_model/v1/'},
        {'id': 'tab-multi', 'kind': 'video_tab_multi', 'method': 'GET',
         'path': '/reading/bookapi/video_tab/multi_video_model/v1/'},
        {'id': 'tab-single', 'kind': 'video_tab_single', 'method': 'GET',
         'path': '/reading/bookapi/video_tab/video_model/v1/'},
    ]


def _playback_route_snapshot():
    """Return a per-request copy of configured routes, learned order first."""
    configured = globals().get('_PLAYBACK_ROUTES') or []
    routes = [dict(route) for route in configured
              if isinstance(route, dict) and route.get('kind') in
              ('player_bucket', 'multi_bucket', 'single', 'video_tab_multi', 'video_tab_single')]
    if not routes:
        routes = _default_playback_routes()
    health = globals().get('_playback_route_health')
    if not isinstance(health, dict) or not any(
            isinstance(item, dict) and item.get('successAt', 0) > 0 for item in health.values()):
        return routes
    now = time.time()
    indexed = list(enumerate(routes))

    def rank(item):
        index, route = item
        state = health.get(route.get('id'), {})
        if not isinstance(state, dict):
            state = {}
        failed = float(state.get('failUntil') or 0) > now
        return (1 if failed else 0, -float(state.get('successAt') or 0), index)

    return [route for _, route in sorted(indexed, key=rank)]


def _note_playback_route(route_id, success):
    if not isinstance(route_id, str) or not route_id:
        return
    health = globals().setdefault('_playback_route_health', {})
    if not isinstance(health, dict):
        health = {}
        globals()['_playback_route_health'] = health
    now = time.time()
    old = health.get(route_id) if isinstance(health.get(route_id), dict) else {}
    if success:
        health[route_id] = {'successAt': now, 'failUntil': 0.0}
    else:
        failures = min(int(old.get('failures') or 0) + 1, 6)
        health[route_id] = {
            'successAt': float(old.get('successAt') or 0),
            'failures': failures,
            'failUntil': now + min(1800, 60 * (2 ** (failures - 1))),
        }
    if len(health) > 32:
        for key, _ in sorted(health.items(), key=lambda item: float(
                (item[1] or {}).get('successAt') or 0))[:-32]:
            health.pop(key, None)


def _note_playback_host(host, success):
    if not isinstance(host, str) or not host:
        return
    health = globals().setdefault('_playback_host_health', {})
    if not isinstance(health, dict):
        health = {}
        globals()['_playback_host_health'] = health
    now = time.time()
    old = health.get(host) if isinstance(health.get(host), dict) else {}
    if success:
        health[host] = {'successAt': now, 'failUntil': 0.0}
    else:
        failures = min(int(old.get('failures') or 0) + 1, 6)
        health[host] = {
            'successAt': float(old.get('successAt') or 0),
            'failures': failures,
            'failUntil': now + min(1800, 60 * (2 ** (failures - 1))),
        }
    if len(health) > 64:
        for key, _ in sorted(health.items(), key=lambda item: float(
                (item[1] or {}).get('successAt') or 0))[:-64]:
            health.pop(key, None)


def _playback_host_transport_failure(error):
    """Only network/5xx failures inform host health; empty 200 and auth do not."""
    if isinstance(error, requests.RequestException):
        return True
    if isinstance(error, UpstreamResponseError):
        diagnostic = getattr(error, 'diagnostic', None)
        status = diagnostic.get('http_status') if isinstance(diagnostic, dict) else None
        return isinstance(status, int) and not isinstance(status, bool) and status >= 500
    return False


def configure_playback_runtime(config):
    """Install validated runtime routing data without replacing identity state."""
    global _PLAYBACK_API_HOSTS, _PLAYBACK_ROUTES, _PLAYBACK_PROFILE
    if not isinstance(config, dict):
        return False
    hosts = config.get('playbackHosts')
    routes = config.get('playbackRoutes')
    profile = config.get('playbackProfile')
    if isinstance(hosts, (list, tuple)):
        copied_hosts = [str(host) for host in hosts if isinstance(host, str) and host]
        if copied_hosts != _PLAYBACK_API_HOSTS:
            globals()['_playback_host_health'] = {}
        _PLAYBACK_API_HOSTS = copied_hosts
    if isinstance(routes, (list, tuple)):
        copied = [dict(route) for route in routes if isinstance(route, dict)]
        if copied != _PLAYBACK_ROUTES:
            globals()['_playback_route_health'] = {}
        _PLAYBACK_ROUTES = copied
    if isinstance(profile, dict):
        headers = profile.get('headers')
        _PLAYBACK_PROFILE = {
            **{key: value for key, value in profile.items() if key in ('versionCode', 'versionName')},
            **({'headers': dict(headers)} if isinstance(headers, dict) else {}),
        }
    return True

def _api_hosts_ordered():
    """主机尝试顺序: 上次成功的最前, 其次配置的主机, 再其它镜像。"""
    out = []
    if _api_host_pref:
        out.append(_api_host_pref)
    if HOST not in out:
        out.append(HOST)
    for _h in _API_HOSTS:
        if _h not in out:
            out.append(_h)
    return out

def _copy_playback_host_snapshot(hosts):
    if not isinstance(hosts,(tuple,list)) or not hosts or any(not isinstance(host,str) or not host for host in hosts):
        raise ValueError('host_snapshot must contain nonempty host strings')
    return tuple(hosts)

def playback_host_snapshot():
    """Freeze trusted remote priorities and current successful host for one source job."""
    ordered=[]
    if _playback_host_pref:
        ordered.append(_playback_host_pref)
    ordered.extend(_PLAYBACK_API_HOSTS or [])
    ordered.extend(_api_hosts_ordered())
    hosts=list(dict.fromkeys(ordered))
    health=globals().get('_playback_host_health')
    if (_playback_host_pref and isinstance(health,dict)
            and isinstance(health.get(_playback_host_pref),dict)
            and float(health[_playback_host_pref].get('failUntil') or 0) > time.time()
            and _playback_host_pref in hosts):
        hosts.remove(_playback_host_pref)
        hosts.append(_playback_host_pref)
    return _copy_playback_host_snapshot(hosts)

def _hq_apply_device_identity():
    path = os.path.join(os.environ['HG_DATA_DIR'], 'desktop-device.json')
    try:
        with open(path, encoding='utf-8') as handle:
            device = json.load(handle)
        if device.get('device_id'):
            CFG['base_query']['device_id'] = str(device['device_id'])
        if device.get('iid'):
            CFG['base_query']['iid'] = str(device['iid'])
        if device.get('cdid'):
            CFG['base_query']['cdid'] = str(device['cdid'])
        return bool(device.get('iid'))
    except (OSError, ValueError):
        return False
_HQ_IID_NEXT_TRY = [0.0]

def _hq_ensure_iid():
    """iid 缺了就补一次。首次启动时设备身份可能还没落盘（登录模块稍后才写），
    所以不能只在 import 时读一次；带 30s 退避，避免每个请求都碰磁盘。"""
    if CFG['base_query'].get('iid'):
        return
    if time.time() < _HQ_IID_NEXT_TRY[0]:
        return
    if not _hq_apply_device_identity():
        _HQ_IID_NEXT_TRY[0] = time.time() + 30
try:
    _hq_apply_device_identity()
except Exception:
    pass

# Playback model/detail endpoints reject requests whose query lacks a nonempty
# manifest_version_code with HTTP 200 and a zero-byte body. Verified by A/B on
# the same PC identity, signer and body: absent/empty -> 0 bytes, any nonempty
# value (1, 73932, 74332) -> real model. Keep it for player paths only so other
# API contracts are unchanged.
_PLAYBACK_QUERY_PATHS = ('/novel/player/',)
_PLAYBACK_MODEL_QUERY_PATHS = (
    '/novel/player/multi_video_model/',
    '/novel/player/video_model/',
)
_PLAYBACK_QUERY_KEYS = (
    'device_platform', 'os', 'ssmix', 'cdid', 'channel', 'aid', 'app_name',
    'version_code', 'version_name', 'manifest_version_code', 'update_version_code',
    'resolution', 'dpi', 'device_type', 'device_brand', 'language', 'os_api',
    'os_version', 'ac', 'is_64_runtime', 'is_64_device', 'host_abi',
    'dragon_device_type', 'pv_player', 'is_x86_device', 'compliance_status',
    'need_personal_recommend', 'player_so_load', 'is_android_pad_screen',
    'rom_version', 'iid', 'device_id', 'klink_egdi',
)

def identity_snapshot():
    """Capture the active tuple/profile once; never mutate CFG piecemeal."""
    loader = globals().get('identity_loader')
    return dict(loader()) if callable(loader) else None


def identity_query(snapshot):
    if not snapshot:
        return {}
    profile = snapshot.get('protocol_profile') or {}
    # The profile includes encoder/HTTP metadata which is not part of content query.
    omitted = {'package', 'user-agent', 'sdk_version', 'sdk_version_code', 'sdk_target_version', 'sdk_flavor', 'git_hash'}
    query = {key: str(value) for key, value in profile.items() if key not in omitted}
    query.update({key: str(snapshot[key]) for key in (
        'device_id', 'iid', 'cdid', 'normal_session_id', 'cold_start_session_id', 'klink_egdi',
    ) if snapshot.get(key)})
    return query


def build_url(path, extra=None, host=None, identity=None, now_ms=None, include_ticket=True,
              canonical_query=False):
    if not callable(globals().get('identity_loader')):
        _hq_ensure_iid()
    q = dict(CFG['base_query'])
    snapshot = identity if identity is not None else identity_snapshot()
    q.update(identity_query(snapshot))
    if _pool:
        q.update(_pool.current()['query'])
    if extra:
        q.update(extra)
    if path.startswith(_PLAYBACK_QUERY_PATHS) and not str(q.get('manifest_version_code') or ''):
        # Prefer the configured manifest code; fall back to the client version so
        # the parameter is still nonempty for older configs.
        q['manifest_version_code'] = str(q.get('manifest_version_code') or q.get('version_code') or '')
    if path.startswith(_PLAYBACK_MODEL_QUERY_PATHS):
        q = {key: q[key] for key in _PLAYBACK_QUERY_KEYS if key in q}
    if include_ticket:
        stamp = int(now_ms) if now_ms is not None else int(time.time() * 1000)
        q['ts'] = str(stamp // 1000)
        q['_rticket'] = str(stamp)
    # V5 playback uses encodeURIComponent plus !'() escaped, leaving '*' and
    # '~' literal. Every other request keeps the existing encoder unchanged.
    encoder = lambda value: requests.utils.quote(str(value), safe="*~" if canonical_query else "")
    qs = '&'.join((f"{encoder(k)}={encoder(v)}" for k, v in q.items()))
    return f'https://{host or HOST}{path}?{qs}'

def _is_playback_model_path(path):
    return isinstance(path, str) and path.startswith((
        '/novel/player/video_model/',
        '/novel/player/multi_video_model/',
        '/reading/bookapi/video_tab/',
    ))

def _requires_committed_identity(path):
    return isinstance(path, str) and (
        _is_playback_model_path(path) or path.startswith('/reading/bookapi/search/'))

def _request_identity(path):
    if _requires_committed_identity(path):
        loader = globals().get('committed_identity_loader')
        if not callable(loader):
            error = RuntimeError('Committed device identity is unavailable')
            error.code = 'IDENTITY_NOT_COMMITTED'
            raise error
        return loader()
    return identity_snapshot()

def _raise_if_identity_error(error):
    if getattr(error, 'code', None) in {
        'IDENTITY_NOT_COMMITTED', 'IDENTITY_CORRUPT', 'IDENTITY_STORAGE_UNAVAILABLE',
        'IDENTITY_BUSY', 'IDENTITY_SCHEMA_UNSUPPORTED',
    }:
        raise error


def _apply_playback_request_headers(headers, path, now_ms=None):
    """Complete the mobile playback request after session bindings and before signing."""
    if not _is_playback_model_path(path):
        return
    stamp = int(now_ms) if now_ms is not None else int(time.time() * 1000)
    now = str(stamp)
    headers['accept-encoding'] = 'gzip'
    headers['accept'] = 'application/json; charset=utf-8,application/x-protobuf'
    headers['content-type'] = 'application/json; charset=utf-8'
    headers['x-xs-from-web'] = '0'
    headers['x-ss-req-ticket'] = now
    reading_suffix = 100000000 + int(
        hashlib.sha256(f'{now}:{id(headers)}'.encode()).hexdigest()[:12], 16
    ) % 900000000
    headers['x-reading-request'] = f'{now}-{reading_suffix}'
    headers['x-vc-bdturing-sdk-version'] = '4.0.3.cn'
    headers['lc'] = '101'
    headers['sdk-version'] = '2'
    headers['passport-sdk-version'] = '5051452'
    headers['x-tt-store-region'] = 'cn-sc'
    headers['x-tt-store-region-src'] = 'uid'
    headers.pop('x-tt-request-tag', None)
    headers.pop('x-tt-dt', None)
    profile = globals().get('_PLAYBACK_PROFILE')
    extra = profile.get('headers') if isinstance(profile, dict) else None
    if isinstance(extra, dict):
        for name, value in extra.items():
            if (isinstance(name, str) and name in {
                    'accept', 'accept-encoding', 'content-type', 'lc', 'passport-sdk-version',
                    'sdk-version', 'x-vc-bdturing-sdk-version', 'x-xs-from-web',
                    'x-tt-store-region', 'x-tt-store-region-src'}
                    and isinstance(value, str) and value and len(value) <= 200):
                headers[name] = value


def _api_once(method, path, body, extra_query, signed=True, host=None):
    snapshot = _request_identity(path)
    now_ms = int(time.time() * 1000)
    url = build_url(path, extra_query, host, identity=snapshot, now_ms=now_ms,
                    include_ticket=True, canonical_query=False)
    headers = dict(CFG['session_headers'])
    profile = (snapshot or {}).get('protocol_profile') or {}
    if profile.get('user-agent'):
        headers['user-agent'] = profile['user-agent']
    if callable(session_loader):
        current = dict(session_loader() or {})
        for source, target in (('cookie', 'cookie'), ('token', 'x-tt-token')):
            value = current.get(source)
            if isinstance(value, str) and value:
                headers[target] = value
        if _is_playback_model_path(path) and headers.get('cookie') and (snapshot or {}).get('iid'):
            parts = []
            for part in headers['cookie'].split(';'):
                item = part.strip()
                if item and not item.lower().startswith('install_id='):
                    parts.append(item)
            parts.append('install_id=' + str(snapshot['iid']))
            headers['cookie'] = '; '.join(parts)
        current.clear()
    if _pool:
        _ua = _pool.current().get('user_agent')
        if _ua:
            headers['user-agent'] = _ua
        headers.pop('x-tt-token', None)
        headers.pop('cookie', None)
    headers['content-type'] = 'application/json; charset=utf-8'
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
        if path.startswith('/novel/player/'):
            data = gzip.compress(data, mtime=0)
            headers['content-encoding'] = 'gzip'
        headers['x-ss-stub'] = hashlib.md5(data).hexdigest().upper()
    _apply_playback_request_headers(headers, path, now_ms)
    if signed:
        headers.update(sign(url, headers, data))
    try:
        priority = (_is_playback_model_path(path) or path == '/novel/player/multi_video_detail/v1/'
                    or path == '/reading/bookapi/plan/v1/')
        SG.throttle.wait(priority=priority)
    except TypeError:
        SG.throttle.wait()
    r = http_request(method, url, data=data, headers=headers, timeout=30)
    try:
        j = r.json()
    except ValueError:
        raise UpstreamResponseError(r) from None
    try:
        SG.check_response(j)
    except (RiskControlError, AuthExpiredError) as error:
        code = j.get('code') if isinstance(j, dict) else None
        if code is None and isinstance(j, dict):
            code = j.get('Code')
        message = str(j.get('message') or j.get('Message') or '').lower() if isinstance(j, dict) else ''
        error.safe_response = {'http_status': r.status_code, 'code': code if isinstance(code, int) else None, 'known_risk_code': code in SG.RISK_CODES, 'known_auth_code': code in SG.AUTH_CODES, 'risk_keyword': any((word in message for word in SG.RISK_KEYWORDS)), 'auth_keyword': any((word in message for word in SG.AUTH_KEYWORDS))}
        if re.fullmatch('[\\u4e00-\\u9fffA-Za-z _.,:()\\-]{1,120}', message) and (not re.search('token|cookie|secret|authorization|password', message)):
            error.safe_response['message'] = message
        raise
    _api_once_code_upper = True
    return j

class UpstreamResponseError(RuntimeError):
    empty_model = False

    def __init__(self, response):
        self.diagnostic = {'http_status': int(response.status_code), 'body_bytes': len(response.content)}
        super().__init__('Upstream did not return JSON')
_HQ_TRANSIENT_CODES = {110001, 100001, 100002}
_HQ_TRANSIENT_TRIES = 2

def api(method, path, body=None, extra_query=None, max_retries=3, signed=True,
        max_hosts=None, host_offset=0, host_snapshot=None):
    """带签名的 API 调用,含重试退避 + 登录态自动刷新 + 多主机故障转移。
    signed=False: 免签(列表/榜单/筛选类接口红果不校验签名, 不占用签名后端)。

    本地维护: 上游 API 主机有多个等价镜像, 但签名与 host 绑定(签名覆盖完整 URL),
    所以每个主机各自现签。网络层失败(连接重置/空响应非 JSON)自动换下一个主机;
    风控与登录态错误跟主机无关 —— 换主机不会变好, 只会多打请求, 故不换。"""
    global _api_host_pref
    desktop = True
    last = None
    # Playback can bound its physical requests without changing host failover
    # for account/catalog callers or mutating the shared host/config state.
    if max_hosts is not None and (isinstance(max_hosts, bool) or not isinstance(max_hosts, int) or max_hosts < 1):
        raise ValueError('max_hosts must be a positive integer')
    if isinstance(host_offset, bool) or not isinstance(host_offset, int) or host_offset < 0:
        raise ValueError('host_offset must be a nonnegative integer')
    hosts = _api_hosts_ordered() if host_snapshot is None else list(_copy_playback_host_snapshot(host_snapshot))
    if host_offset and hosts:
        start = host_offset if host_offset < len(hosts) else 0
        hosts = hosts[start:] + hosts[:start]
    if max_hosts is not None:
        hosts = hosts[:max_hosts]
    for host in hosts:
        for attempt in range(max_retries):
            try:
                j = _api_once(method, path, body, extra_query, signed=signed, host=host)
                if _is_playback_model_path(path):
                    _note_playback_host(host, True)
                if _api_host_pref != host:
                    _api_host_pref = host
                    pass
                return j
            except AuthExpiredError as e:
                if desktop:
                    raise
                last = e
                pass
                refresh_session()
                time.sleep(1)
            except RiskControlError as e:
                last = e
                _code = None
                try:
                    _code = (getattr(e, 'safe_response', None) or {}).get('code')
                except Exception:
                    pass
                if _code in _HQ_TRANSIENT_CODES and attempt + 1 < _HQ_TRANSIENT_TRIES:
                    wait = 0.5 * (attempt + 1)
                    pass
                    time.sleep(wait)
                    continue
                if desktop:
                    raise
                wait = 2 ** attempt + 1
                pass
                time.sleep(wait)
            except (requests.RequestException, ValueError, UpstreamResponseError) as e:
                last = e
                if _is_playback_model_path(path) and _playback_host_transport_failure(e):
                    _note_playback_host(host, False)
                pass
                if not desktop:
                    time.sleep(1.5 * (attempt + 1))
                break
    raise last if last else RuntimeError('api 失败')

def _cover_tags(d):
    """提取封面角标(爆剧/新剧/独播…)。cover_tag_info_list 结构不定, 容错取文本。"""
    out = []
    for t in d.get('cover_tag_info_list') or []:
        if isinstance(t, dict):
            v = t.get('text') or t.get('content') or t.get('name') or t.get('tag_text') or t.get('title')
            if v:
                out.append(re.sub('<[^>]+>', '', str(v)))
        elif isinstance(t, str) and t:
            out.append(t)
    return out

def _parse_search_cell(cell, *, allow_unreleased=False):
    """从搜索的一个cell解析剧集条目; 非剧集(无集数)或无id返回 None。"""
    sid = cell.get('book_id') or cell.get('search_result_id')
    if not sid:
        return None
    vd = cell.get('video_detail') or {}
    vdata = cell.get('video_data')
    if isinstance(vdata, list) and vdata:
        vdata = vdata[0]
    elif not isinstance(vdata, dict):
        vdata = {}
    inner = vdata.get('video_detail') or {}
    ep = vd.get('episode_cnt') or vdata.get('episode_cnt') or inner.get('episode_cnt') or 0
    if not ep and not allow_unreleased:
        return None
    hl = cell.get('search_high_light', {}).get('title', {}).get('text')
    title = re.sub('<[^>]+>', '', str(hl or vd.get('series_title') or vdata.get('title') or inner.get('series_title') or '')).strip()[:200]
    from rank_metadata import season_summary
    summary = season_summary(vd) or season_summary(inner) or season_summary(vdata) or season_summary(cell)
    return {**summary, 'series_id': sid, 'title': title, 'episode_cnt': ep, 'score': vdata.get('score') or inner.get('score') or '', 'play_cnt': vdata.get('play_cnt') or inner.get('series_play_cnt') or 0, 'hot': vdata.get('rec_text') or '', 'copyright': vdata.get('copyright') or '', 'cover': vdata.get('cover') or inner.get('series_cover') or '', 'intro': (inner.get('series_intro') or vd.get('series_intro') or '')[:60], 'vid': vdata.get('vid') or '', 'duration': vdata.get('duration') or 0, 'horiz_cover': vdata.get('horiz_cover') or '', 'cover_tags': _cover_tags(vdata)}

def search_page(query, *, offset=0, passback='', search_id=''):
    """One official mobile drama page; only parsed public rows and native cursors survive."""
    params = {'query': query, 'tab_name': 'feed', 'tab_type': '29', 'search_source': '1',
              'offset': str(offset), 'count': '0', 'use_correct': 'false'}
    if passback:
        params['passback'] = passback
    if search_id:
        params['search_id'] = search_id
    tab = select_search_tab(api('GET', '/reading/bookapi/search/tab/v', extra_query=params))
    items, seen, complete = [], set(), True
    for cell in tab['data']:
        if not isinstance(cell, dict):
            complete = False
            continue
        try:
            item = _parse_search_cell(cell)
        except (AttributeError, TypeError, ValueError):
            complete = False
            continue
        if not item:
            continue
        sid = str(item.get('series_id') or '')
        if not re.fullmatch(r'[0-9]{8,24}', sid):
            complete = False
            continue
        if sid in seen:
            continue
        seen.add(sid)
        item['series_id'] = sid
        items.append(item)
    has_more = bool(tab.get('has_more'))
    next_offset = tab.get('next_offset')
    next_passback = str(tab.get('passback') or passback)
    next_search_id = str(tab.get('search_id') or search_id)
    if has_more and (next_offset is None or not tab['data'] or
                    (str(next_offset), next_passback, next_search_id) ==
                    (str(offset), str(passback), str(search_id))):
        has_more, complete = False, False
    return {'items': items, 'offset': next_offset if next_offset is not None else offset,
            'passback': next_passback, 'search_id': next_search_id,
            'hasMore': has_more, 'complete': complete}


def _suggest_episode_count(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        count = int(str(value).strip())
    except (TypeError, ValueError, OverflowError):
        return None
    return count if 0 <= count <= 100000 else None


class SuggestResponseError(RuntimeError):
    """The suggest endpoint returned an unusable response shape."""


def _parse_suggest_item(item):
    """Return (row, valid_series_item) for one query_result_v2 suggestion.

    Rich ``video_data`` rows can arrive under either word type; text-only rows
    are skipped, while a Book without verified video fields marks the result
    incomplete instead of being guessed into a drama.
    """
    if not isinstance(item, dict):
        return None, False
    vdata = item.get('video_data')
    if isinstance(vdata, list):
        vdata = vdata[0] if vdata else None
    if not isinstance(vdata, dict):
        # A plain autocomplete word is expected; a Book without video_data is
        # incomplete and should not be silently treated as a successful page.
        return None, item.get('word_type') != 2
    sid = vdata.get('series_id')
    if isinstance(sid, bool) or not isinstance(sid, (str, int)):
        return None, False
    if isinstance(sid, int):
        sid = str(sid)
    if not re.fullmatch(r'[0-9]{8,24}', sid):
        return None, False
    episode_count = _suggest_episode_count(vdata.get('episode_cnt'))
    if episode_count is None:
        return None, False
    raw_title = vdata.get('title') or item.get('name')
    if not isinstance(raw_title, str):
        return None, False
    title = re.sub('<[^>]+>', '', raw_title).strip()
    if not title:
        return None, False
    detail = {'episode_cnt': episode_count, 'series_title': title[:200],
              'series_intro': str(vdata.get('video_desc') or '')[:2000]}
    cell = {'book_id': sid, 'video_data': vdata, 'video_detail': detail,
            'sub_title_list': item.get('sub_title_list') or []}
    try:
        row = _parse_search_cell(cell, allow_unreleased=True)
    except (AttributeError, TypeError, ValueError):
        return None, False
    if not row or not row.get('title'):
        return None, False
    row['episode_cnt'] = episode_count
    if not row.get('cover'):
        pic_url = item.get('pic_url')
        if isinstance(pic_url, str) and pic_url.startswith('https://'):
            row['cover'] = pic_url
    return row, True


def _suggest_rows(query, limit):
    from search import SearchRows
    params = {'q': query, 'tab_name': 'feed', 'tab_type': '29', 'search_source': '1',
              'bookshelf_search_plan': '4', 'count': str(limit)}
    response = api('GET', '/reading/bookapi/search/suggest/v', extra_query=params)
    data = response.get('data') if isinstance(response, dict) else None
    raw = data.get('query_result_v2') if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise SuggestResponseError('Search suggestions response is unavailable')
    items, seen, complete = [], set(), True
    for raw_item in raw:
        try:
            row, valid = _parse_suggest_item(raw_item)
        except (AttributeError, TypeError, ValueError):
            row, valid = None, False
        if not valid:
            complete = False
            continue
        if row is None:
            continue
        sid = str(row.get('series_id') or '')
        if sid in seen:
            continue
        seen.add(sid)
        items.append(row)
        if len(items) >= limit:
            break
    return SearchRows(items, complete=complete)


def suggestions(query, max_items=8):
    """Fast official suggestion lookup with a bounded legacy tab fallback.

    The suggest endpoint returns rich Book rows first and lightweight text
    hints afterwards. Only Book rows with a numeric series id and episode
    field are accepted as playable drama suggestions. When no such row exists
    (or the endpoint fails), the previous drama tab lookup preserves results.
    """
    from search import SearchRows
    limit = max(1, min(int(max_items), 12))
    query = str(query or '').strip()
    if not 1 <= len(query) <= 80 or any(ord(char) < 32 for char in query):
        raise ValueError('Invalid search query')
    try:
        rows = _suggest_rows(query, limit)
    except (requests.RequestException, OSError, ValueError, TypeError,
            AttributeError, KeyError, UpstreamResponseError, SuggestResponseError):
        page = search_page(query)
        return SearchRows(page['items'][:limit], complete=page['complete'])
    if rows:
        return rows
    page = search_page(query)
    return SearchRows(page['items'][:limit], complete=page['complete'])


def search(query, max_items=None):
    """搜索剧集。原生剧集tab按 next_offset+passback+search_id 分页,
    这里循环翻页累计短剧结果, 直到 has_more=False 或达 max_items / 翻页上限。
    max_items 越小翻页越少越快(单 IP 顺序翻页是单次延迟主因); 默认走 HG_SEARCH_MAX_ITEMS(20)。
    """
    # Provider search owns the public result contract; importing lazily avoids
    # coupling module startup to its season-title parser.
    from search import SearchRows
    if max_items is None:
        max_items = int(os.environ.get('HG_SEARCH_MAX_ITEMS', '20'))
    max_items = max(1, min(max_items, 40))
    ck = SG.cache_key('search-drama-29', query, max_items)
    cached = SG.cache_get(ck)
    if cached is not None:
        return SearchRows(cached, complete=getattr(cached, 'complete', True))
    results, seen = ([], set())
    offset, passback, search_id = (0, '', '')
    cursors = {('0', '', '')}
    complete = True
    for _ in range(12):
        try:
            page = search_page(query, offset=offset, passback=passback, search_id=search_id)
        except Exception:
            # A later read failure must not erase the matches already obtained.
            # Keep the first-page failure visible to Provider's fixed error boundary.
            if not results:
                raise
            complete = False
            break
        complete = complete and page['complete']
        for item in page['items']:
            if item['series_id'] in seen:
                continue
            seen.add(item['series_id'])
            results.append(item)
        if not results and not complete:
            raise RuntimeError('Search response is unavailable')
        if len(results) >= max_items or not page['hasMore']:
            break
        next_offset = page['offset']
        next_passback = page['passback']
        next_search_id = page['search_id']
        cursor = (str(next_offset), str(next_passback), str(next_search_id))
        if cursor in cursors:
            complete = False
            break
        cursors.add(cursor)
        offset, passback, search_id = next_offset, next_passback, next_search_id
    else:
        complete = False
    result = SearchRows(results[:max_items], complete=complete)
    if result.complete:
        SG.cache_set(ck, result, ttl=600)
    return result

def _episodes_body(series_id):
    return {'biz_param': {'detail_page_version': 0, 'disable_digg_stat': False, 'disable_video_relate_book': False, 'image_shrink_datas_str': IMAGE_SHRINK, 'need_all_video_definition': False, 'need_mp4_align': False, 'screen_width_px': '900', 'source': 7, 'use_os_player': False, 'use_server_dns': False}, 'series_id': series_id}

def _parse_episode_detail(sid, vd):
    from rank_metadata import season_summary
    vd = vd or {}
    eps = []
    for e in vd.get('video_list', []):
        eps.append({'index': e.get('vid_index'), 'vid': e.get('vid'), 'title': e.get('title', '')[:30], 'duration': e.get('duration'), 'cover': e.get('episode_cover') or e.get('cover') or '', 'comment_count': e.get('comment_count', 0), 'digged_count': e.get('digged_count', 0)})
    eps.sort(key=lambda x: x['index'] or 0)
    first_ep_cover = next((e.get('cover') for e in eps if e.get('cover')), '')
    celebs = [{
        '演员': c.get('nickname'), '角色': c.get('role_name'), '头像': c.get('avatar'),
        '简介': (c.get('intro') or '')[:80], 'nickname': c.get('nickname'),
        'role_name': c.get('role_name'), 'role': c.get('role_name'), 'avatar': c.get('avatar'),
        'role_type': c.get('role_type'), 'celebrity_type': c.get('celebrity_type'),
        'sub_title': c.get('sub_title'),
    } for c in (vd.get('celebrities') or []) if isinstance(c, dict)]
    meta = {
        **season_summary(vd),
        'series_id': sid, 'title': vd.get('series_title', sid),
        'intro': vd.get('series_intro', ''), 'episode_cnt': vd.get('episode_cnt', len(eps)),
        'status': '完结' if vd.get('series_status') == 1 else '连载中',
        'play_cnt': vd.get('series_play_cnt', 0), 'followed_cnt': vd.get('followed_cnt', 0),
        'digg_cnt': vd.get('digg_cnt', 0), 'hot_score': vd.get('hot_score', 0),
        'create_time': vd.get('create_time', 0), 'online_time': vd.get('online_time', 0),
        'cover': vd.get('series_cover') or first_ep_cover,
        'category': re.findall('"name":"([^"]+)"', vd.get('category_schema', '')),
        'category_schema': vd.get('category_schema', ''),
        'sub_title_list': vd.get('series_sub_title_list') or vd.get('sub_title_list') or [],
        'secondary_infos': vd.get('secondary_infos') or [],
        'celebrities': celebs, 'content_type': vd.get('content_type'),
        'genre': vd.get('genre'), 'ai_usage_type': vd.get('ai_usage_type'),
        'score': vd.get('score', ''), 'score_cnt': vd.get('score_cnt', 0),
        'copyright': vd.get('copyright', ''), 'producerName': vd.get('producerName', ''),
        'book_comment_count': vd.get('book_comment_count', vd.get('comment_count', 0)),
    }
    return (meta, eps)

def get_episodes(series_id):
    sid = str(series_id)
    ck = SG.cache_key('episodes', sid)
    cached = SG.cache_get(ck)
    if cached is not None:
        return cached
    j = api('POST', '/novel/player/multi_video_detail/v1/', body=_episodes_body(sid))
    data = j.get('data', {})
    meta, eps = _parse_episode_detail(sid, data.get(sid, {}).get('video_data', {}))
    SG.cache_set(ck, (meta, eps), ttl=21600)
    return (meta, eps)

def book_stats(series_id):
    """Public book-level score/comment counters; missing fields are omitted."""
    sid = str(series_id)
    try:
        response = api('GET', '/reading/ugc/novel_comment/book/v',
                       extra_query={'book_id': sid, 'count': '1', 'offset': '0'},
                       max_retries=1, max_hosts=1, signed=True)
        if not isinstance(response, dict) or response.get('code') not in (0, '0'):
            raise RuntimeError('Book stats unavailable')
        data = response.get('data')
        if not isinstance(data, dict):
            raise RuntimeError('Book stats unavailable')
        out = {}
        info = data.get('book_info')
        score = info.get('score') if isinstance(info, dict) else None
        if isinstance(score, (str, int, float)) and not isinstance(score, bool):
            score = str(score).strip()[:20]
            if score and score not in ('0', '0.0'):
                out['score'] = score
        for raw_key, name in (('score_cnt', 'scoreCount'), ('comment_cnt', 'commentCount')):
            value = data.get(raw_key)
            if isinstance(value, bool) or value in (None, ''):
                continue
            try:
                number = int(str(value).strip())
            except (TypeError, ValueError, OverflowError):
                continue
            if number > 0:
                out[name] = number
        return out
    except Exception:
        return {}


def main_creators(series_id):
    """Public main-creator groups; producers are the first 出品方 entry."""
    sid = str(series_id)
    try:
        response = api('GET', '/reading/user/celebrity/list/v1/',
                       extra_query={'series_id': sid, 'list_type': '3', 'count': '20', 'offset': '0'},
                       max_retries=1, max_hosts=1, signed=True)
        if not isinstance(response, dict) or response.get('code') not in (0, '0'):
            raise RuntimeError('Main creators unavailable')
        data = response.get('data')
        groups = data.get('main_creator_user_list') if isinstance(data, dict) else None
        if not isinstance(groups, list):
            raise RuntimeError('Main creators unavailable')
        cast, producer, seen = [], '', set()
        for group in groups[:20]:
            if not isinstance(group, dict):
                continue
            group_type = str(group.get('group_type') or '').strip()[:40]
            users = group.get('ugc_user_infos') or group.get('user_infos') or []
            if not isinstance(users, list):
                continue
            for user in users[:50]:
                if not isinstance(user, dict):
                    continue
                base = user.get('base_info') if isinstance(user.get('base_info'), dict) else user
                name = str(base.get('user_name') or base.get('nickname') or base.get('name') or '').strip()[:80]
                if not name:
                    continue
                avatar = str(base.get('user_avatar') or base.get('avatar') or '').strip()
                role_name = str(base.get('role_name') or user.get('role_name') or '').strip()
                sub_title = str(base.get('sub_title') or user.get('sub_title') or '').strip()
                role = role_name or (sub_title if sub_title.startswith('饰') else '')
                if group_type == '出品方' and not producer:
                    producer = name
                if len(cast) >= 20:
                    continue
                entry = {'name': name}
                if group_type:
                    entry['kind'] = group_type
                if role:
                    entry['role'] = role[:80]
                if avatar.startswith(('https://', 'http://')):
                    entry['avatar'] = avatar[:2000]
                key = (name, group_type, role)
                if key in seen:
                    continue
                seen.add(key)
                cast.append(entry)
        out = {}
        if cast:
            out['cast'] = cast
        if producer:
            out['producer'] = producer
        return out
    except Exception:
        return {}


def get_episodes_batch(series_ids, batch_size=20):
    """批量取剧集元数据。multi_video_detail 支持 series_id 用逗号拼接；实测 20 个/批稳定，30 个会参数错误。"""
    ids, seen = ([], set())
    for sid in series_ids or []:
        sid = str(sid).strip()
        if sid and sid not in seen:
            seen.add(sid)
            ids.append(sid)
    batch_size = max(1, min(int(batch_size or 20), 20))
    out, failed = ({}, [])
    todo = []
    for sid in ids:
        cached = SG.cache_get(SG.cache_key('episodes', sid))
        if cached is not None:
            out[sid] = cached[0]
        else:
            todo.append(sid)
    for i in range(0, len(todo), batch_size):
        batch = todo[i:i + batch_size]
        try:
            j = api('POST', '/novel/player/multi_video_detail/v1/', body=_episodes_body(','.join(batch)))
            data = j.get('data', {}) or {}
            for sid in batch:
                vd = (data.get(sid) or {}).get('video_data') or {}
                if not vd:
                    failed.append({'series_id': sid, 'error': 'empty detail'})
                    continue
                meta, eps = _parse_episode_detail(sid, vd)
                SG.cache_set(SG.cache_key('episodes', sid), (meta, eps), ttl=21600)
                out[sid] = meta
        except Exception as e:
            failed.extend(({'series_id': sid, 'error': str(e)} for sid in batch))
    return (out, failed)

def video_model_tracks(model):
    """Accept both upstream model shapes; reject malformed tracks locally."""
    import base64
    from urllib.parse import urlsplit
    tracks = model.get('video_list', []) if isinstance(model, dict) else model
    if isinstance(tracks, dict):
        tracks = list(tracks.values())
    if not isinstance(tracks, list) or any((not isinstance(t, dict) for t in tracks)):
        error = ValueError('Unsupported video model shape')
        error.model_shape = {'model_type': type(model).__name__, 'tracks_type': type(tracks).__name__, 'element_types': sorted({type(t).__name__ for t in tracks}) if isinstance(tracks, list) else []}
        raise error
    normalized = []
    for source in tracks:
        track = dict(source)
        for field in ('main_url', 'backup_url', 'backup_url_1', 'backup_url_2', 'backup_url_3'):
            value = track.get(field)
            if not value:
                continue
            if not isinstance(value, str):
                raise ValueError('Invalid media URL type')
            if not value.startswith(('http://', 'https://')):
                try:
                    value = base64.b64decode(value, validate=True).decode('utf-8')
                except (ValueError, UnicodeError):
                    raise ValueError('Invalid encoded media URL') from None
            parsed = urlsplit(value)
            if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('Invalid media URL')
            track[field] = value
        for container, fields in (('video_meta', ('size', 'definition', 'codec_type', 'vwidth', 'vheight')), ('encrypt_info', ('encrypt', 'spade_a'))):
            nested = track.get(container)
            if nested is not None and (not isinstance(nested, dict)):
                raise ValueError('Invalid track metadata')
            track[container] = {**{key: source[key] for key in fields if key in source}, **(nested or {})}
        normalized.append(track)
    return normalized


def _playback_content_type(value):
    """Map available content metadata to the APK VideoContentType enum."""
    if isinstance(value, bool) or value is None or value == '':
        return 1004
    if isinstance(value, int):
        return value if 1 <= value <= 1007 else 1004
    text = str(value).strip().lower()
    if text.isdigit():
        number = int(text)
        return number if 1 <= number <= 1007 else 1004
    key = re.sub(r'[^a-z0-9]', '', text)
    return {
        'shortseriesplay': 1, 'shortplay': 1, 'sceneplay': 2,
        'expertrecommendbook': 3, 'pptrecommendbook': 4, 'movie': 5,
        'teleplay': 6, 'shortseries': 1, 'dramaseries': 1,
        'dropmaterial': 1000, 'pugc': 1001, 'unrealshortplay': 1002,
        'album': 1003, 'motioncomic': 1004, 'comicseries': 1004,
        'aiseries': 1004, 'aishortseries': 1004, 'famousscenevideo': 1005,
        'ugcpostvideo': 1006, 'unrealmotioncomic': 1007,
    }.get(key, 1004)


def _content_type_for(content_type, vid):
    value = content_type
    if isinstance(content_type, dict):
        value = content_type.get(str(vid), content_type.get(vid))
    return _playback_content_type(value)


def _playback_single_body(vid, content_type=None):
    return {
        'video_id': str(vid),
        'content_type': _playback_content_type(content_type),
        'biz_param': {
            'detail_page_version': 0,
            'device_level': 3,
            'disable_digg_stat': False,
            'disable_video_relate_book': False,
            'from_video_id': '',
            'need_all_video_definition': True,
            'need_mp4_align': False,
            'source': 1,
            'use_os_player': False,
            'use_server_dns': False,
            'video_platform': 3,
        },
    }


def _video_model_object(raw):
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return None
    if not isinstance(raw, dict):
        return None
    nested = raw.get('video_model')
    if nested is not None:
        return _video_model_object(nested)
    return raw if 'video_list' in raw else None


def _single_video_model(response, vid):
    """Extract only the exact requested video from the single-model response."""
    if not isinstance(response, dict):
        return None
    wanted = str(vid)
    data = response.get('data')
    nodes = [data]
    if isinstance(data, dict):
        rows = data.get('video_model_data')
        if isinstance(rows, dict):
            nodes.append(rows.get(wanted))
        nodes.append(data.get(wanted))
    nodes.append(response)
    for node in nodes:
        if not isinstance(node, dict):
            continue
        declared = node.get('video_id') or node.get('vid')
        if declared not in (None, '') and str(declared) != wanted:
            continue
        model = _video_model_object(node)
        if model is not None:
            return model
        nested = node.get('video_model')
        model = _video_model_object(nested)
        if model is not None:
            return model
    return None


def get_video_urls(vids, force=False):
    """批量取视频直链。返回 {vid: {"url":, "size":, "definition":}}
    每个vid的直链缓存5小时(url_expire约6h),命中则不重复调video_model,大幅降低风控。
    force=True 跳过缓存强制重取(续传时直链过期用)。"""
    out = {}
    todo = []
    for v in vids:
        c = None if force else SG.cache_get(SG.cache_key('vmodel', str(v)))
        if c is not None:
            out[str(v)] = c
        else:
            todo.append(v)
    for i in range(0, len(todo), 5):
        batch = [str(v) for v in todo[i:i + 5]]
        body = {'biz_param': {'detail_page_version': 0, 'device_level': 3, 'disable_digg_stat': False, 'disable_video_relate_book': False, 'need_all_video_definition': True, 'need_mp4_align': False, 'use_os_player': False, 'use_server_dns': False, 'video_platform': 1024}, 'mixed_video_id_map': {'1': batch}}
        _hq_got = {}
        for _hq_v in batch:
            try:
                _hq_j = api('GET', '/reading/bookapi/video_tab/video_model/v1/', extra_query={'video_id': str(_hq_v), 'need_all_video_definition': '1'})
                _hq_vm = (_hq_j.get('data') or {}).get('video_model')
                if _hq_vm:
                    _hq_got[str(_hq_v)] = {'video_model': _hq_vm}
            except Exception as error:
                _raise_if_identity_error(error)
                continue
        if not _hq_got:
            try:
                j = api('POST', '/novel/player/multi_video_model/v1/', body=body)
                _hq_got = j.get('data') or {}
            except V5SigningError:
                raise
            except (RiskControlError, UpstreamResponseError):
                _hq_got = {}
            except Exception as error:
                _raise_if_identity_error(error)
                _hq_got = {}
        if not _hq_got and batch:
            raise UpstreamResponseError(_HQEmptyResponse())
        for vid, v in _hq_got.items():
            vm = v.get('video_model')
            if not vm:
                continue
            vmj = json.loads(vm)
            best = None
            for item in video_model_tracks(vmj):
                meta = item.get('video_meta', {})
                size = meta.get('size', 0)
                if best is None or size > best['size']:
                    best = {'url': item.get('main_url'), 'backup': item.get('backup_url'), 'size': size, 'definition': meta.get('definition', '?'), 'shape': {key: type(item[key]).__name__ for key in ('video_meta', 'encrypt_info', 'main_url', 'size', 'definition', 'codec_type', 'vwidth', 'vheight', 'encrypt', 'spade_a', 'file_hash') if key in item}, 'url_is_http': str(item.get('main_url', '')).startswith(('https://', 'http://'))}
            if best:
                out[vid] = best
                SG.cache_set(SG.cache_key('vmodel', vid), best, ttl=18000)
    return out

def get_video_tracks(vids, force=False, batch_size=5, host_snapshot=None, content_type=None):
    """批量取每个vid的完整 video_list 轨道(含 main_url/backup_url/video_meta/encrypt_info.spade_a)。
    与 get_video_urls 不同: 保留 spade_a(离线解密必需) 和全部清晰度轨道(供选清晰度)。
    一次 5 个 vid(app 真实批量大小)→ 5 集只签 1 次, 大幅降签名/节流/风控压力。
    按 vid 缓存 5h(main_url url_expire 约6h); force=True 跳过缓存(URL过期续传用)。
    返回 {vid(str): [track,...]}; 未返回的 vid 不在结果里(调用方自行回退)。"""
    out, todo, seen = ({}, [], set())
    # Five official contracts are retained. A source round tries one host per
    # contract; a force refresh moves to the next host instead of rescanning all
    # mirrors. If those contracts return no model, bounded direct-model probes
    # on later mirrors recover host-specific route availability.
    host_offset = 1 if force else 0
    # Freeze once for all contracts. Provider.source supplies the same immutable
    # snapshot to normal/force rounds so catalog success cannot move affinity.
    host_snapshot = playback_host_snapshot() if host_snapshot is None else _copy_playback_host_snapshot(host_snapshot)
    for v in vids:
        v = str(v)
        if v in seen:
            continue
        seen.add(v)
        c = None if force else SG.cache_get(SG.cache_key('vmtracks', v))
        if c is not None:
            out[v] = c
        else:
            todo.append(v)
    bs = max(1, min(int(batch_size or 5), 5))
    for i in range(0, len(todo), bs):
        batch = todo[i:i + bs]
        batch_types = {_content_type_for(content_type, str(vid)) for vid in batch}
        batch_content_type = next(iter(batch_types)) if len(batch_types) == 1 else 1004
        # Captured 7.4.7.32 player contract: V2 scene route with gzip JSON and
        # native signing. The old multi route remains as a bounded fallback.
        biz_param = {
            'detail_page_version': 0,
            'device_level': 3,
            'disable_digg_stat': False,
            'disable_video_relate_book': False,
            'need_all_video_definition': True,
            'need_mp4_align': False,
            'use_os_player': False,
            'use_server_dns': True,
            'use_server_dns_scene': 'cold_start_stage',
            'video_platform': 1024,
        }
        body = {
            'biz_param': biz_param,
            'mixed_video_id_map': {str(batch_content_type): batch},
            'dr_scene': 'player',
        }
        _hq_got = {}
        def collect(value):
            if not isinstance(value, dict):
                return
            for key, entry in value.items():
                if not isinstance(entry, dict):
                    continue
                if str(key) in batch and entry.get('video_model'):
                    _hq_got[str(key)] = entry
                else:
                    collect(entry)
        def _is_empty_ok(error):
            diag = getattr(error, 'diagnostic', None)
            return isinstance(diag, dict) and diag.get('http_status') == 200 and diag.get('body_bytes') == 0
        _hq_empty_streak = 0
        def _failure_streak(error):
            return _hq_empty_streak + 1 if _is_empty_ok(error) else 0

        legacy = {
            'biz_param': {
                'detail_page_version': 0, 'device_level': 3,
                'disable_digg_stat': False, 'disable_video_relate_book': False,
                'need_all_video_definition': True, 'need_mp4_align': False,
                'use_os_player': False, 'use_server_dns': False,
                'video_platform': 1024,
            },
            'mixed_video_id_map': {str(batch_content_type): batch},
        }
        routes = _playback_route_snapshot()
        for _route in routes:
            _kind, _path = _route.get('kind'), _route.get('path')
            if not isinstance(_path, str) or not _path.startswith('/'):
                continue
            if _kind == 'player_bucket':
                before = len(_hq_got)
                try:
                    response = api('POST', _path, body=body,
                        max_retries=1, max_hosts=1, host_offset=host_offset, host_snapshot=host_snapshot)
                    _hq_empty_streak = 0
                    collect(response.get('data') or {})
                    for _hq_v in batch:
                        if str(_hq_v) in _hq_got:
                            continue
                        model = _single_video_model(response, str(_hq_v))
                        if isinstance(model, dict) and video_model_tracks(model):
                            _hq_got[str(_hq_v)] = {'video_model': json.dumps(model, ensure_ascii=False)}
                    _note_playback_route(_route.get('id'), len(_hq_got) > before)
                except (RiskControlError, AuthExpiredError, V5SigningError):
                    raise
                except Exception as error:
                    _raise_if_identity_error(error)
                    _hq_empty_streak = _failure_streak(error)
                    _note_playback_route(_route.get('id'), False)
            elif _kind == 'multi_bucket':
                if len(_hq_got) >= len(batch):
                    continue
                before = len(_hq_got)
                try:
                    response = api('POST', _path, body=legacy,
                        max_retries=1, max_hosts=1, host_offset=host_offset, host_snapshot=host_snapshot)
                    _hq_empty_streak = 0
                    collect(response.get('data') or {})
                    _note_playback_route(_route.get('id'), len(_hq_got) > before)
                except (RiskControlError, AuthExpiredError, V5SigningError):
                    raise
                except Exception as error:
                    _raise_if_identity_error(error)
                    _hq_empty_streak = _failure_streak(error)
                    _note_playback_route(_route.get('id'), False)
            elif _kind == 'single':
                _attempted = _succeeded = False
                for _hq_v in batch:
                    if str(_hq_v) in _hq_got:
                        continue
                    _attempted = True
                    try:
                        response = api('POST', _path,
                            body=_playback_single_body(str(_hq_v), _content_type_for(content_type, str(_hq_v))),
                            max_retries=1, max_hosts=1, host_offset=host_offset, host_snapshot=host_snapshot)
                        _hq_empty_streak = 0
                        model = _single_video_model(response, str(_hq_v))
                        if isinstance(model, dict) and video_model_tracks(model):
                            _hq_got[str(_hq_v)] = {'video_model': json.dumps(model, ensure_ascii=False)}
                            _succeeded = True
                    except (RiskControlError, AuthExpiredError, V5SigningError):
                        raise
                    except Exception as error:
                        _raise_if_identity_error(error)
                        _hq_empty_streak = _failure_streak(error)
                if _attempted:
                    _note_playback_route(_route.get('id'), _succeeded)
            elif _kind == 'video_tab_multi':
                _attempted = _succeeded = False
                for _hq_v in batch:
                    if str(_hq_v) in _hq_got or _hq_empty_streak >= 2:
                        continue
                    _attempted = True
                    try:
                        _hq_j = api('GET', _path,
                            extra_query={'video_id': str(_hq_v), 'video_id_type': '0',
                                'device_level': '1', 'need_all_video_definition': '1',
                                'need_mp4_align': '0', 'use_os_player': '0',
                                'video_platform': '1024', 'source': '0', 'from_video_id': ''},
                            max_retries=1, max_hosts=1, host_offset=host_offset, host_snapshot=host_snapshot)
                        _hq_empty_streak = 0
                        _hq_data = _hq_j.get('data') if isinstance(_hq_j, dict) else None
                        if isinstance(_hq_data, dict):
                            _hq_rows = _hq_data.get('video_model_data')
                            if not isinstance(_hq_rows, dict):
                                _hq_rows = _hq_data
                            _hq_entry = _hq_rows.get(str(_hq_v)) if isinstance(_hq_rows, dict) else None
                            _hq_model = _hq_entry.get('video_model') if isinstance(_hq_entry, dict) else None
                            if isinstance(_hq_model, str):
                                try:
                                    _hq_model = json.loads(_hq_model)
                                except ValueError:
                                    _hq_model = None
                            if isinstance(_hq_model, dict) and video_model_tracks(_hq_model):
                                _hq_got[str(_hq_v)] = {'video_model': json.dumps(_hq_model, ensure_ascii=False)}
                                _succeeded = True
                    except (RiskControlError, AuthExpiredError, V5SigningError):
                        raise
                    except Exception as error:
                        _raise_if_identity_error(error)
                        _hq_empty_streak = _failure_streak(error)
                if _attempted:
                    _note_playback_route(_route.get('id'), _succeeded)
            elif _kind == 'video_tab_single':
                _attempted = _succeeded = False
                for _hq_v in batch:
                    if str(_hq_v) in _hq_got:
                        continue
                    _attempted = True
                    try:
                        _hq_j = api('GET', _path,
                            extra_query={'video_id': str(_hq_v), 'need_all_video_definition': '1'},
                            max_retries=1, max_hosts=1, host_offset=host_offset, host_snapshot=host_snapshot)
                        _hq_empty_streak = 0
                        _hq_vm = (_hq_j.get('data') or {}).get('video_model')
                        if _hq_vm:
                            _hq_got[str(_hq_v)] = {'video_model': _hq_vm}
                            _succeeded = True
                    except (RiskControlError, AuthExpiredError, V5SigningError):
                        raise
                    except Exception as error:
                        _raise_if_identity_error(error)
                        _hq_empty_streak = _failure_streak(error)
                        continue
                if _attempted:
                    _note_playback_route(_route.get('id'), _succeeded)
            if len(_hq_got) >= len(batch):
                break
        _tab_single_routes = [route for route in routes
                              if route.get('kind') == 'video_tab_single'
                              and isinstance(route.get('path'), str)]
        if not _hq_got and force and host_snapshot and _tab_single_routes:
            # Some active mirrors no longer serve batch player routes while the
            # signed per-video route remains live. Probe at most four later hosts
            # (one request each), accepting only a model for the requested VID.
            _scan_path = _tab_single_routes[0]['path']
            _hq_scan_start = host_offset + 1
            _hq_scan_limit = 0 if _hq_empty_streak >= 3 else (2 if _hq_empty_streak >= 2 else 4)
            _hq_scan_end = min(len(host_snapshot), _hq_scan_start + _hq_scan_limit)
            for _hq_offset in range(_hq_scan_start, _hq_scan_end):
                try:
                    _hq_j = api('GET', _scan_path,
                        extra_query={'video_id': str(batch[0]), 'need_all_video_definition': '1'},
                        max_retries=1, max_hosts=1, host_offset=_hq_offset, host_snapshot=host_snapshot)
                    _hq_empty_streak = 0
                    _hq_data = _hq_j.get('data') if isinstance(_hq_j, dict) else None
                    _hq_model = _hq_data.get('video_model') if isinstance(_hq_data, dict) else None
                    if isinstance(_hq_model, str):
                        try:
                            _hq_model = json.loads(_hq_model)
                        except ValueError:
                            _hq_model = None
                    if isinstance(_hq_model, dict) and video_model_tracks(_hq_model):
                        _hq_got[str(batch[0])] = {'video_model': json.dumps(_hq_model, ensure_ascii=False)}
                        _note_playback_route(_tab_single_routes[0].get('id'), True)
                        break
                except (RiskControlError, AuthExpiredError, V5SigningError):
                    raise
                except Exception as error:
                    _raise_if_identity_error(error)
                    continue
        if not _hq_got and batch:
            error = UpstreamResponseError(_HQEmptyResponse())
            error.empty_model = _hq_empty_streak >= 2
            raise error
        for vid, v in _hq_got.items():
            vm = v.get('video_model')
            if not vm:
                continue
            _hq_vmj = json.loads(vm) if isinstance(vm, str) else vm
            tracks = video_model_tracks(_hq_vmj)
            _hq_fb = _hq_vmj.get('fallback_api')
            if _hq_fb:
                for _hqt in tracks:
                    _hqt['_hq_fallback_api'] = _hq_fb
            if tracks:
                out[str(vid)] = tracks
                SG.cache_set(SG.cache_key('vmtracks', str(vid)), tracks, ttl=18000)
                global _playback_host_pref
                if _api_host_pref:
                    _playback_host_pref = _api_host_pref
    return out
import uuid, datetime

def _is_today_ts(ts):
    """unix秒是否为今天(中国时区UTC+8)"""
    if not ts:
        return False
    d = (datetime.datetime.utcfromtimestamp(ts) + datetime.timedelta(hours=8)).date()
    now = (datetime.datetime.utcnow() + datetime.timedelta(hours=8)).date()
    return d == now
COMIC_RANK_CELL = '7470092475068071998'
RANK_BOARDS = {'recommend': 'comic_series_hot_rank', 'hot': 'comic_series_hot_play', 'new': 'comic_series_new_rank'}
RANK_NAMES = {'recommend': '漫剧推荐榜', 'hot': '漫剧热播榜', 'new': '漫剧新剧榜'}
FEED_TAB_TYPE = '26'
FEED_STREAM = 20
FEED_MAX_PAGES = 12

def _feed_page(session, offset):
    """拉一页（6 条），返回 (session, next_offset, has_more, items)。"""
    from rank_metadata import season_summary
    q = {'tab_type': FEED_TAB_TYPE, 'tab_index': '0', 'offset': str(max(0, int(offset or 0))), 'stream_count': str(FEED_STREAM), 'client_req_type': '2', 'client_template': '2', 'screen_width_px': '1350'}
    if session:
        q['session_id'] = str(session)
    j = api('GET', '/reading/bookapi/bookmall/tab/v', extra_query=q, signed=SIGN_LIST)
    tabs = (j.get('data') or {}).get('tab_item') or []
    tab = tabs[0] if tabs else {}
    cells = tab.get('cell_data') or []
    inner = cells[0].get('cell_data') or [] if cells else []
    out = []
    for c in inner:
        for v in c.get('video_data') or []:
            sid = v.get('series_id') or v.get('book_id')
            if not sid:
                continue
            out.append({**season_summary(v), 'seriesId': str(sid), 'title': str(v.get('title') or v.get('book_name') or ''), 'cover': v.get('cover') or v.get('thumb_url') or '', 'intro': str(v.get('video_desc') or v.get('intro') or '')[:80], 'actors': v.get('actors') if isinstance(v.get('actors'), list) else [], 'tags': v.get('tags') if isinstance(v.get('tags'), list) else [], 'episodeCount': int(v.get('episode_cnt') or 0), 'webAccessibleEpisodes': int(v.get('accessible_episode_cnt') or 0), 'hotText': str(v.get('rec_text') or '')})
    nxt = tab.get('next_offset')
    nxt = int(nxt) if nxt is not None else int(offset or 0) + 1
    return (str(tab.get('session_id') or session or ''), nxt, bool(tab.get('has_more')), out)

def feed(session='', offset=0, limit=30):
    """个性化推荐流（App 首页「推荐」）。

    首次 session=""、offset=0；之后把上次返回的 session/offset 带回即可续翻。
    上游一页固定 6 条，这里按需连续翻页凑够 limit 条（去重后）。
    返回 {"session","offset","has_more","items"}；session/offset 是**下一次**的游标。
    """
    want = max(1, int(limit or 30))
    items, seen = ([], set())
    cur_sess, cur_off = (str(session or ''), max(0, int(offset or 0)))
    has_more = True
    for _ in range(FEED_MAX_PAGES):
        sess, nxt, more, page = _feed_page(cur_sess, cur_off)
        cur_sess = sess or cur_sess
        if nxt <= cur_off:
            has_more = False
            break
        cur_off = nxt
        for it in page:
            if it['seriesId'] in seen:
                continue
            seen.add(it['seriesId'])
            items.append(it)
        has_more = more
        if len(items) >= want:
            break
        if not more:
            continue
    return {'session': cur_sess, 'offset': cur_off, 'has_more': has_more, 'items': items[:want]}

def rank(board='recommend', limit=30):
    """获取漫剧榜单。board: recommend/hot/new。返回排名列表。"""
    ck = SG.cache_key('rank', board, limit)
    cached = SG.cache_get(ck)
    if cached is not None:
        return cached
    sub = RANK_BOARDS.get(board, board)
    results, offset, sess = ([], 0, str(uuid.uuid4()))
    while len(results) < limit:
        q = {'cell_id': COMIC_RANK_CELL, 'tab_type': '26', 'client_req_type': '2', 'client_template': '2', 'screen_width_px': '1350', 'selected_items': 'comic_series_rank', 'sub_selected_items': sub, 'session_uuid': sess}
        if offset:
            q['offset'] = str(offset)
        j = api('GET', '/reading/bookapi/bookmall/cell/change/v', extra_query=q, signed=SIGN_LIST)
        cv = j.get('data', {}).get('cell_view', {})
        cells = cv.get('cell_data', [])
        if not cells:
            break
        for item in cells:
            v = item.get('video_data')
            if isinstance(v, list):
                v = v[0] if v else {}
            sid = v.get('series_id') or v.get('book_id')
            if not sid:
                continue
            results.append({'rank': len(results) + 1, 'series_id': str(sid), 'title': v.get('title', ''), 'episode_cnt': v.get('episode_cnt', 0), 'score': v.get('score', ''), 'play_cnt': v.get('play_cnt', 0), 'hot': v.get('rec_text') or '', 'copyright': v.get('copyright', ''), 'cover': v.get('cover', ''), 'intro': (v.get('video_desc') or '')[:50]})
        if not cv.get('has_more'):
            break
        offset = cv.get('next_offset', offset + len(cells))
    results = results[:limit]
    SG.cache_set(ck, results, ttl=1800)
    return results
GENRES = {'short_play': ('default', 'short_play'), 'comic_series': ('comic_series', 'comic_series'), 'ai_series': ('ai_series', 'ai_series')}
GENRE_NAMES = {'short_play': '短剧', 'comic_series': '漫剧', 'ai_series': 'AI短剧'}

def latest(genre='short_play', only_today=True, max_items=120, stop_ids=None, refresh=False):
    """最新上架。
    - 短剧(short_play): 官方有'今日上新'标签。only_today=True 精确返回今日上新(扫描多页,
      整页无今日才停,处理交错); False 返回最新上架全部。
    - 漫剧/AI(comic_series/ai_series): 官方无'今日'粒度(最细7天)且不暴露上线时间,
      统一返回'7天内上新·最新上架'(days_7筛选+上线时间降序,顶部最新)。only_today 不影响结果,
      item.today 字段对这两类恒为 False(无法判定)。
    """
    if genre not in GENRES:
        raise ValueError(f'genre必须是 {list(GENRES)}')
    scene, g = GENRES[genre]
    tag_today = genre == 'short_play'
    online_time = [] if tag_today else ['days_7']
    want_today = tag_today and only_today
    out, shown, offset, pages, done = ([], [], 0, 0, False)
    while len(out) < max_items and pages < 20:
        body = {'filter_ids': ','.join(shown), 'req_scene': scene, 'offset': offset, 'need_selector_panel': False, 'limit': 18, 'select_items': {'category_dim_epoch': [], 'online_time': online_time, 'gender': [], 'category_dim_role': [], 'genre': [g], 'sort': ['online_time'], 'category_dim_theme': []}, 'session_id': '', 'req_type': 'only_content', 'client_req_type': 3}
        j = api('POST', '/reading/distribution/category/landpage/v', body=body, signed=SIGN_LIST)
        items = j.get('data', {}).get('video_data', [])
        if not items:
            break
        page_today = 0
        for it in items:
            sid = str(it.get('series_id'))
            if stop_ids and sid in stop_ids:
                done = True
                break
            shown.append(sid)
            subs = [s.get('content') for s in it.get('sub_title_list') or []]
            is_today = '今日上新' in subs
            if is_today:
                page_today += 1
            cats = []
            for nm in re.findall('"name":"([^"]+)"', it.get('category_schema', '')):
                if nm and nm not in cats:
                    cats.append(nm)
            if not cats:
                for s in subs:
                    if not s or s == '今日上新' or re.match('^[\\d.]+万', s) or ('播放' in s) or re.match('^\\d+集$', s):
                        continue
                    if s not in cats:
                        cats.append(s)
            if want_today and (not is_today):
                continue
            out.append({'series_id': sid, 'title': it.get('title', ''), 'episode_cnt': it.get('episode_cnt', 0), 'score': it.get('score', ''), 'play_cnt': it.get('play_cnt', 0), 'cover': it.get('cover', ''), 'category': ' / '.join(cats), 'today': is_today, 'copyright': it.get('copyright', ''), 'premiere': (it.get('tag_info') or {}).get('text', ''), 'intro': (it.get('video_desc') or '')[:50]})
            if len(out) >= max_items:
                break
        pages += 1
        if done:
            break
        if want_today and page_today == 0:
            break
        if not j.get('data', {}).get('has_more', True):
            break
        offset += len(items)
    return out
FILTER_CATE = {'脑洞': 'cate_755', '奇幻': 'cate_6', '剧情': 'cate_316', '玄幻': 'cate_7', '末世': 'cate_68', '豪门': 'cate_936', '科幻': 'cate_1092', '冒险': 'cate_1182', '重生': 'cate_36', '穿越': 'cate_37', '逆袭': 'cate_739', '异能': 'cate_598', '系统': 'cate_19', '反转': 'cate_756', '娱乐圈': 'cate_43', '总裁': 'cate_29', '架空': 'cate_452', '都市': 'cate_1', '古代': 'cate_758', '异界': 'cate_599', '校园': 'cate_4', '职场': 'cate_127', '年代': 'cate_79', '乡村': 'cate_11', '民国': 'cate_390'}
FILTER_SORT = {'最新上架': 'online_time', '最新': 'online_time', '最高热度': 'hot_score', '热度': 'hot_score', 'hot': 'hot_score', '最高收藏': 'hot_collect', '收藏': 'hot_collect'}
FILTER_GENDER = {'男频': '1', '男': '1', '女频': '0', '女': '0'}
FILTER_DAYS = {'7': 'days_7', '14': 'days_14', '30': 'days_30', '90': 'days_90', '7天内上新': 'days_7', '14天内上新': 'days_14', '30天内上新': 'days_30', '90天内上新': 'days_90'}
FILTER_STATUS = {'已完结': 'creation_status_0', '完结': 'creation_status_0', '连载中': 'creation_status_1', '连载': 'creation_status_1'}

def _ids(val, mapping):
    """单值或列表 -> id 列表; 名称按 mapping 映射, 已是 id/未知则原样透传。"""
    if val is None or val == '':
        return []
    vals = val if isinstance(val, (list, tuple)) else [val]
    out = []
    for v in vals:
        v = str(v).strip()
        if v:
            out.append(mapping.get(v, v))
    return out

def filters(genre='short_play'):
    """取某体裁的实时筛选面板。返回 [{type,row_name,selection_type,items:[{id,name}]}]。
    type 即 select_items 的键，包含题材/设定/背景、受众和上新时间；
    漫剧还提供 category_dim_art_style 与 creation_status。"""
    scene, g = GENRES.get(genre, ('default', 'short_play'))
    body = {'filter_ids': '', 'req_scene': scene, 'offset': 0, 'limit': 1, 'need_selector_panel': True, 'req_type': 'default', 'client_req_type': 3, 'select_items': {'category_dim_epoch': [], 'online_time': [], 'gender': [], 'category_dim_role': [], 'genre': [g], 'sort': [], 'category_dim_theme': []}, 'session_id': ''}
    rows = api('POST', '/reading/distribution/category/landpage/v', body=body, signed=SIGN_LIST).get('data', {}).get('selector_rows', [])
    return [{'type': r.get('type'), 'row_name': r.get('row_name'), 'selection_type': r.get('selection_type'), 'items': [{'id': it.get('selector_item_id'), 'name': it.get('show_name')} for it in r.get('items', [])]} for r in rows]

def browse(genre='short_play', theme=None, setting=None, background=None, sort='online_time', gender=None, days=None, status=None, max_items=120, *, style=None):
    """按筛选条件浏览短剧/漫剧/AI短剧。各维度可传中文名或 id(cate_xxx)，单值或列表(多选)。
    - genre   体裁: short_play/comic_series/ai_series
    - theme   主题: 脑洞/奇幻/剧情/玄幻/末世/豪门/科幻/冒险 ...
    - setting 设定: 重生/穿越/逆袭/异能/系统/反转/娱乐圈/总裁 ...
    - background 背景: 架空/都市/古代/异界/校园/职场/年代/乡村/民国 ...
    - sort    排序: 最新上架(online_time)/最高热度(hot_score)/最高收藏(hot_collect)
    - gender  受众: 男频(1)/女频(0)
    - days    时间: 7/14/30/90 (天内上新)
    - status  状态(仅漫剧): 已完结/连载中
    - style   画风(仅漫剧): filters 返回的原始选项 ID
    全部可选项见 filters(genre)。返回 [{series_id,title,episode_cnt,score,play_cnt,cover,category,intro}]。"""
    from rank_metadata import season_summary
    if genre not in GENRES:
        raise ValueError(f'genre 必须是 {list(GENRES)}')
    scene, g = GENRES[genre]
    sel = {'genre': [g], 'category_dim_theme': _ids(theme, FILTER_CATE), 'category_dim_role': _ids(setting, FILTER_CATE), 'category_dim_epoch': _ids(background, FILTER_CATE), 'sort': _ids(sort, FILTER_SORT) or ['online_time'], 'gender': _ids(gender, FILTER_GENDER), 'creation_status': _ids(status, FILTER_STATUS), 'online_time': _ids(days, FILTER_DAYS)}
    if style:
        sel['category_dim_art_style'] = _ids(style, FILTER_CATE)
    out, shown, offset, pages = ([], [], 0, 0)
    while len(out) < max_items and pages < 20:
        body = {'filter_ids': ','.join(shown), 'req_scene': scene, 'offset': offset, 'need_selector_panel': False, 'limit': 18, 'select_items': sel, 'session_id': '', 'req_type': 'only_content', 'client_req_type': 3}
        j = api('POST', '/reading/distribution/category/landpage/v', body=body, signed=SIGN_LIST)
        items = j.get('data', {}).get('video_data', [])
        if not items:
            break
        for it in items:
            sid = str(it.get('series_id'))
            shown.append(sid)
            cats = []
            for nm in re.findall('"name":"([^"]+)"', it.get('category_schema', '')):
                if nm and nm not in cats:
                    cats.append(nm)
            out.append({'series_id': sid, 'title': it.get('title', ''), 'episode_cnt': it.get('episode_cnt', 0), 'score': it.get('score', ''), 'play_cnt': it.get('play_cnt', 0), 'cover': it.get('cover', ''), 'copyright': it.get('copyright', ''), 'category': ' / '.join(cats), 'intro': (it.get('video_desc') or '')[:50], 'vid': it.get('vid') or '', 'comment_count': it.get('comment_count', 0), 'duration': it.get('duration') or 0, 'horiz_cover': it.get('horiz_cover') or '', **season_summary(it), 'cover_tags': _cover_tags(it), 'sub_title_list': it.get('sub_title_list') or [], 'secondary_info_list': it.get('secondary_info_list') or [], 'rec_text_item': it.get('rec_text_item') or {}})
            if len(out) >= max_items:
                break
        pages += 1
        if not j.get('data', {}).get('has_more', True):
            break
        offset += len(items)
    return out

def browse_page(genre='short_play', theme=None, setting=None, background=None,
                sort='hot_score', offset=0, shown=None, *, gender=None, days=None, status=None, style=None):
    """One real category page with the vendor's offset and exclusion list."""
    if genre not in GENRES:
        raise ValueError('Unknown genre')
    scene, g = GENRES[genre]
    selected = {'genre': [g], 'category_dim_theme': _ids(theme, FILTER_CATE),
                'category_dim_role': _ids(setting, FILTER_CATE),
                'category_dim_epoch': _ids(background, FILTER_CATE),
                'sort': [sort], 'gender': _ids(gender, FILTER_GENDER) if gender else [],
                'creation_status': _ids(status, FILTER_STATUS) if status else [],
                'online_time': _ids(days, FILTER_DAYS) if days else []}
    if style:
        selected['category_dim_art_style'] = _ids(style, FILTER_CATE)
    from rank_metadata import season_summary
    seen = list(shown or [])
    body = {'filter_ids': ','.join(seen), 'req_scene': scene, 'offset': offset,
            'need_selector_panel': False, 'limit': 18, 'select_items': selected,
            'session_id': '', 'req_type': 'only_content', 'client_req_type': 3}
    data = api('POST', '/reading/distribution/category/landpage/v', body=body,
               signed=SIGN_LIST).get('data', {})
    videos = data.get('video_data') or []
    items = []
    for video in videos:
        categories = list(dict.fromkeys(re.findall(r'"name"\s*:\s*"([^"]+)"',
                                                    video.get('category_schema') or '')))
        items.append({**season_summary(video), 'series_id': str(video.get('series_id') or ''),
                      'title': video.get('title') or '', 'episode_cnt': video.get('episode_cnt') or 0,
                      'score': video.get('score') or '', 'cover': video.get('cover') or '',
                      'category': categories, 'intro': (video.get('video_desc') or '')[:2000],
                      'play_cnt': video.get('play_cnt') or 0,
                      'comment_count': video.get('comment_count') or 0,
                      'copyright': video.get('copyright') or '',
                      'sub_title_list': video.get('sub_title_list') or [],
                      'secondary_info_list': video.get('secondary_info_list') or [],
                      'rec_text_item': video.get('rec_text_item') or {}})
    return {'items': items, 'offset': offset + len(videos),
            'shown': list(dict.fromkeys(seen + [row['series_id'] for row in items]))[-500:],
            'hasMore': bool(videos) and bool(data.get('has_more', True))}

class _HQEmptyResponse:
    status_code = 200
    content = b''
