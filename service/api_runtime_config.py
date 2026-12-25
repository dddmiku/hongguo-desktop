"""Validated, data-only playback routing updates from the public project manifest.

The manifest can reorder official API hosts, reorder or replace known playback
route contracts, and update a small allowlist of playback request headers. It
never carries URLs, query strings, credentials, signing material or executable
code. Invalid or unreachable updates preserve the last validated cache and the
baked-in defaults. Raw GitHub is preferred; pinned ghproxy and jsDelivr
mirrors are only used as validated, no-redirect fallbacks.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import time
from urllib.parse import urlsplit
import urllib.error
import urllib.request

try:
    import network
except ImportError:
    from . import network

MANIFEST_URL = "https://raw.githubusercontent.com/dddmiku/hongguo-desktop/main/service/api-runtime.json"
MANIFEST_HOST = "raw.githubusercontent.com"
MANIFEST_CDN_URLS = (
    "https://ghproxy.net/https://raw.githubusercontent.com/dddmiku/hongguo-desktop/main/service/api-runtime.json",
    "https://gh-proxy.com/https://raw.githubusercontent.com/dddmiku/hongguo-desktop/main/service/api-runtime.json",
    "https://cdn.jsdelivr.net/gh/dddmiku/hongguo-desktop@main/service/api-runtime.json",
    "https://fastly.jsdelivr.net/gh/dddmiku/hongguo-desktop@main/service/api-runtime.json",
)
MANIFEST_SOURCES = ((MANIFEST_URL, True),) + tuple((url, False) for url in MANIFEST_CDN_URLS)
CACHE_NAME = "api-host-cache.json"
DEFAULT_REFRESH_SECONDS = 15 * 60
MIN_REFRESH_SECONDS = 5 * 60
MAX_REFRESH_SECONDS = 6 * 60 * 60
MAX_MANIFEST_BYTES = 16384
MAX_REMOTE_HOSTS = 8
MAX_ROUTES = 8
_OFFICIAL_HOST = re.compile(r"(?:api[a-z0-9-]*\.fqnovel\.com|reading\.snssdk\.com)\Z", re.ASCII)
_ROUTE_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}\Z", re.ASCII)
_ROUTE_PATH = re.compile(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*/?\Z", re.ASCII)
_VERSION_CODE = re.compile(r"[1-9][0-9]{0,11}\Z", re.ASCII)
_VERSION_NAME = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,3}\Z", re.ASCII)
_ROUTE_RULES = {
    "player_bucket": ("POST", "/novel/player/multi_video_model/"),
    "multi_bucket": ("POST", "/novel/player/multi_video_model/"),
    "single": ("POST", "/novel/player/video_model/"),
    "video_tab_multi": ("GET", "/reading/bookapi/video_tab/multi_video_model/"),
    "video_tab_single": ("GET", "/reading/bookapi/video_tab/video_model/"),
}
_PROFILE_HEADERS = frozenset((
    "accept", "accept-encoding", "content-type", "lc", "passport-sdk-version",
    "sdk-version", "x-vc-bdturing-sdk-version", "x-xs-from-web",
    "x-tt-store-region", "x-tt-store-region-src",
))
BUILTIN_PLAYBACK_ROUTES = (
    {"id": "player", "kind": "player_bucket", "method": "POST",
     "path": "/novel/player/multi_video_model/player/v1"},
    {"id": "multi", "kind": "multi_bucket", "method": "POST",
     "path": "/novel/player/multi_video_model/v1/"},
    {"id": "single", "kind": "single", "method": "POST",
     "path": "/novel/player/video_model/v1/"},
    {"id": "tab-multi", "kind": "video_tab_multi", "method": "GET",
     "path": "/reading/bookapi/video_tab/multi_video_model/v1/"},
    {"id": "tab-single", "kind": "video_tab_single", "method": "GET",
     "path": "/reading/bookapi/video_tab/video_model/v1/"},
)


def _valid_host(value):
    return isinstance(value, str) and len(value) <= 253 and value == value.strip().lower() and bool(_OFFICIAL_HOST.fullmatch(value))


def _clean_hosts(values, *, limit):
    if not isinstance(values, (list, tuple)) or len(values) > limit:
        return None
    result = []
    for value in values:
        if not _valid_host(value):
            return None
        if value not in result:
            result.append(value)
    return result


def _clean_routes(values):
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= MAX_ROUTES:
        return None
    result = []
    ids = set()
    paths = set()
    for value in values:
        if not isinstance(value, dict) or set(value) != {"id", "kind", "method", "path"}:
            return None
        identifier, kind = value.get("id"), value.get("kind")
        method, path = value.get("method"), value.get("path")
        if (not isinstance(identifier, str) or not _ROUTE_ID.fullmatch(identifier)
                or identifier in ids or kind not in _ROUTE_RULES):
            return None
        expected_method, prefix = _ROUTE_RULES[kind]
        if (method != expected_method or not isinstance(path, str) or len(path) > 160
                or not _ROUTE_PATH.fullmatch(path) or not path.startswith(prefix)
                or (method, path) in paths):
            return None
        ids.add(identifier)
        paths.add((method, path))
        result.append({"id": identifier, "kind": kind, "method": method, "path": path})
    return result


def _clean_profile(value):
    if not isinstance(value, dict) or set(value) - {"headers", "versionCode", "versionName"}:
        return None
    result = {}
    if "versionCode" in value:
        code = value["versionCode"]
        if not isinstance(code, str) or not _VERSION_CODE.fullmatch(code):
            return None
        result["versionCode"] = code
    if "versionName" in value:
        name = value["versionName"]
        if not isinstance(name, str) or len(name) > 32 or not _VERSION_NAME.fullmatch(name):
            return None
        result["versionName"] = name
    if "headers" in value:
        headers = value["headers"]
        if not isinstance(headers, dict) or len(headers) > len(_PROFILE_HEADERS):
            return None
        cleaned = {}
        for name, header_value in headers.items():
            if (not isinstance(name, str) or name != name.lower() or name not in _PROFILE_HEADERS
                    or not isinstance(header_value, str) or not 1 <= len(header_value) <= 200
                    or any(ord(ch) < 32 or ord(ch) > 126 for ch in header_value)):
                return None
            cleaned[name] = header_value
        result["headers"] = cleaned
    return result


def _clean_refresh(value):
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if MIN_REFRESH_SECONDS <= value <= MAX_REFRESH_SECONDS else None


def _clone_routes(routes):
    return [dict(route) for route in routes]


def _clone_profile(profile):
    profile = profile or {}
    return {**profile, **({"headers": dict(profile.get("headers") or {})} if "headers" in profile else {})}


def _builtin_routes(routes):
    cleaned = _clean_routes(routes if routes is not None else BUILTIN_PLAYBACK_ROUTES)
    return cleaned if cleaned is not None else _clone_routes(BUILTIN_PLAYBACK_ROUTES)


def _builtin_profile(profile):
    cleaned = _clean_profile(profile) if profile is not None else None
    return cleaned or {}


def _record_metadata(reply):
    headers = getattr(reply, "headers", None)
    getter = getattr(headers, "get", None)
    if not callable(getter):
        return None, None
    etag, modified = getter("ETag"), getter("Last-Modified")
    return (
        etag if isinstance(etag, str) and 1 <= len(etag) <= 256 else None,
        modified if isinstance(modified, str) and 1 <= len(modified) <= 128 else None,
    )


def _manifest_url_matches(value, expected):
    if not isinstance(value, str) or value != expected:
        return False
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return False
    return (parsed.scheme == "https" and parsed.username is None
            and parsed.password is None and port is None
            and not parsed.query and not parsed.fragment)


def _read_cache(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(value, dict) or value.get("schemaVersion") != 1:
            return None
        revision = value.get("revision")
        fetched = value.get("fetchedAt")
        hosts = _clean_hosts(value.get("playbackHosts"), limit=MAX_REMOTE_HOSTS)
        routes = _clean_routes(value["playbackRoutes"]) if "playbackRoutes" in value else None
        profile = _clean_profile(value["playbackProfile"]) if "playbackProfile" in value else None
        refresh = _clean_refresh(value.get("refreshSeconds")) if "refreshSeconds" in value else DEFAULT_REFRESH_SECONDS
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            return None
        if isinstance(fetched, bool) or not isinstance(fetched, (int, float)) or fetched < 0 or hosts is None:
            return None
        if (("playbackRoutes" in value and routes is None)
                or ("playbackProfile" in value and profile is None) or refresh is None):
            return None
        etag, modified = value.get("etag"), value.get("lastModified")
        return {
            "schemaVersion": 1, "revision": revision, "fetchedAt": float(fetched),
            "playbackHosts": hosts, "playbackRoutes": routes, "playbackProfile": profile,
            "refreshSeconds": refresh,
            "etag": etag if isinstance(etag, str) and len(etag) <= 256 else None,
            "lastModified": modified if isinstance(modified, str) and len(modified) <= 128 else None,
        }
    except (OSError, ValueError, TypeError):
        return None


def _config_from_record(record, builtin_hosts, builtin_routes, builtin_profile, builtin_refresh):
    hosts = list(dict.fromkeys((record["playbackHosts"] if record else []) + builtin_hosts))
    routes = record["playbackRoutes"] if record and record.get("playbackRoutes") is not None else builtin_routes
    profile = record["playbackProfile"] if record and record.get("playbackProfile") is not None else builtin_profile
    refresh = record["refreshSeconds"] if record else builtin_refresh
    return {
        "schemaVersion": 1, "revision": record["revision"] if record else 0,
        "fetchedAt": record["fetchedAt"] if record else 0.0,
        "playbackHosts": hosts, "playbackRoutes": _clone_routes(routes),
        "playbackProfile": _clone_profile(profile), "refreshSeconds": refresh,
    }


def cached_playback_config(data_dir, builtin_hosts, builtin_routes=None, builtin_profile=None,
                           builtin_refresh=DEFAULT_REFRESH_SECONDS):
    """Use a validated, last-known config immediately; never block app startup."""
    builtin = _clean_hosts(list(builtin_hosts or []), limit=64) or []
    routes = _builtin_routes(builtin_routes)
    profile = _builtin_profile(builtin_profile)
    refresh = _clean_refresh(builtin_refresh) or DEFAULT_REFRESH_SECONDS
    cache = _read_cache(Path(data_dir) / CACHE_NAME)
    return _config_from_record(cache, builtin, routes, profile, refresh)


def _write_cache(path, record):
    path.parent.mkdir(parents=True, exist_ok=True)
    pending = path.with_suffix(path.suffix + ".partial")
    try:
        pending.write_text(json.dumps(record, separators=(",", ":")), encoding="utf-8")
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


def load_playback_config(data_dir, builtin_hosts, builtin_routes=None, builtin_profile=None,
                         builtin_refresh=DEFAULT_REFRESH_SECONDS, *, opener=None, now=None):
    """Refresh stale routing data; failure preserves validated cache and defaults."""
    data_dir = Path(data_dir)
    builtin = _clean_hosts(list(builtin_hosts or []), limit=64) or []
    routes = _builtin_routes(builtin_routes)
    profile = _builtin_profile(builtin_profile)
    default_refresh = _clean_refresh(builtin_refresh) or DEFAULT_REFRESH_SECONDS
    path = data_dir / CACHE_NAME
    cached = _read_cache(path)
    current = float(time.time() if now is None else now)
    ttl = cached["refreshSeconds"] if cached else default_refresh
    age = current - float(cached["fetchedAt"]) if cached else float("inf")
    if cached and 0 <= age < ttl:
        return _config_from_record(cached, builtin, routes, profile, default_refresh)
    fetcher = opener or _open_manifest
    for source_url, conditional in MANIFEST_SOURCES:
        try:
            validators = bool(conditional and cached and
                              (cached.get("etag") or cached.get("lastModified")))
            response = (fetcher(source_url, etag=cached.get("etag"),
                                last_modified=cached.get("lastModified"))
                        if validators else fetcher(source_url))
            with response as reply:
                status = int(getattr(reply, "status", 0))
                if status == 304 and conditional and cached and validators:
                    etag, modified = _record_metadata(reply)
                    record = {**cached, "fetchedAt": current,
                              "etag": etag or cached.get("etag"),
                              "lastModified": modified or cached.get("lastModified")}
                    _write_cache(path, record)
                    return _config_from_record(record, builtin, routes, profile, default_refresh)
                if status != 200:
                    raise ValueError("manifest status invalid")
                if not _manifest_url_matches(reply.geturl(), source_url):
                    raise ValueError("manifest redirect rejected")
                raw = reply.read(MAX_MANIFEST_BYTES + 1)
                etag, modified = _record_metadata(reply) if conditional else (None, None)
            if len(raw) > MAX_MANIFEST_BYTES:
                raise ValueError("manifest oversized")
            value = json.loads(raw.decode("utf-8"))
            if not isinstance(value, dict) or value.get("schemaVersion") != 1:
                raise ValueError("manifest schema invalid")
            revision = value.get("revision")
            hosts = _clean_hosts(value.get("playbackHosts"), limit=MAX_REMOTE_HOSTS)
            if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1 or not hosts:
                raise ValueError("manifest values invalid")
            if cached and revision < cached["revision"]:
                raise ValueError("manifest rollback rejected")
            next_routes = routes
            next_profile = profile
            if "playbackRoutes" in value:
                next_routes = _clean_routes(value["playbackRoutes"])
                if next_routes is None:
                    raise ValueError("manifest routes invalid")
            elif cached and cached.get("playbackRoutes") is not None:
                next_routes = cached["playbackRoutes"]
            if "playbackProfile" in value:
                next_profile = _clean_profile(value["playbackProfile"])
                if next_profile is None:
                    raise ValueError("manifest profile invalid")
            elif cached and cached.get("playbackProfile") is not None:
                next_profile = cached["playbackProfile"]
            next_refresh = (_clean_refresh(value["refreshSeconds"]) if "refreshSeconds" in value
                            else (cached["refreshSeconds"] if cached else default_refresh))
            if next_refresh is None:
                raise ValueError("manifest refresh invalid")
            if (cached and revision == cached["revision"]
                    and cached.get("playbackRoutes") is not None
                    and (hosts != cached["playbackHosts"]
                         or next_routes != cached["playbackRoutes"]
                         or next_profile != cached["playbackProfile"]
                         or next_refresh != cached["refreshSeconds"])):
                raise ValueError("manifest changed at the same revision")
            record = {
                "schemaVersion": 1, "revision": revision, "fetchedAt": current,
                "playbackHosts": hosts, "playbackRoutes": _clone_routes(next_routes),
                "playbackProfile": _clone_profile(next_profile), "refreshSeconds": next_refresh,
                "etag": etag, "lastModified": modified,
            }
            _write_cache(path, record)
            return _config_from_record(record, builtin, routes, profile, default_refresh)
        except Exception:
            continue
    return _config_from_record(cached, builtin, routes, profile, default_refresh)


def cached_playback_hosts(data_dir, builtin_hosts):
    """Backward-compatible host-only view for older callers and diagnostics."""
    return cached_playback_config(data_dir, builtin_hosts)["playbackHosts"]


def load_playback_hosts(data_dir, builtin_hosts, *, opener=None, now=None):
    """Backward-compatible host-only refresh."""
    return load_playback_config(data_dir, builtin_hosts, opener=opener, now=now)["playbackHosts"]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        return None


def _open_manifest(url, *, etag=None, last_modified=None):
    headers = {"Accept": "application/json", "User-Agent": "hongguo-desktop-api-config"}
    if isinstance(etag, str) and etag:
        headers["If-None-Match"] = etag
    if isinstance(last_modified, str) and last_modified:
        headers["If-Modified-Since"] = last_modified
    request = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(network.urllib_proxy_handler(), _NoRedirect())
    try:
        return opener.open(request, timeout=2.5)
    except urllib.error.HTTPError as error:
        if error.code == 304:
            return error
        raise
