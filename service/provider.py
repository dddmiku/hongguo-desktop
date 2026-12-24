"""Content and account boundary for the new desktop client.

片单季数：沿用 SeasonResolver；校验可见作品 ID → 批量取公开摘要 → 返回按 ID 映射的可选字段。
由 gateway 调用，依赖现有 SDK，不创建额外账号或落盘观看记录。

The vendor directory contains protocol leaves only. This module owns models,
cache policy, request budgets, cancellation and the explicit cloud write policy.
"""
from __future__ import annotations

import base64
from collections import OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
import ctypes
import hashlib
import hmac
import importlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests
import network
import danmaku as danmaku_contract
import rank_metadata
from favorite_sync import set_favorite as reconcile_favorite
from api_runtime_config import cached_playback_hosts, load_playback_hosts
from progress_contract import build_playback_progress_item, build_progress_item, epoch_seconds, mobile_position_seconds
from source_download import SourceDownloader
from seasons import SeasonResolver
from search import SearchRows, rank_results, search_series
from web_search import OfficialWebSearch
from qr_login import QrLoginManager, QrLoginError
from series_rankings import RANK_GENRES, read_rank_page
from device_identity import DeviceIdentityStore, IdentityError
from device_registration import DeviceRegistrar, CandidateValidator, IdentityWorker, REGISTRATION_PROFILE
from catalog_store import CatalogResponseCache, CatalogStateStore, response_key, state_key


GENRES = {"short_play", "comic_series", "ai_series"}
ACCOUNT_UID_MAX_LENGTH = 512
QUALITIES = {"auto", "1080p", "720p", "540p", "480p", "360p"}
SORTS = {"online_time", "hot_score", "hot_collect"}
CODECS = {"bytevc1", "hevc", "h265", "hvc1", "avc1", "h264"}
# A continuation token only bridges a user's next page click; the desktop UI
# refreshes itself when a token does expire, so keep it alive across normal
# reading pauses without holding ranking state forever.
PAGINATION_TTL_SECONDS = 3600
DETAIL_ENRICH_TIMEOUT = 8.0
RECOMMEND_BATCH = 30
RECOMMEND_FEED_BATCH = 18
RECOMMEND_STATE_TTL = 7 * 86400


# Fixed protocol salt for the official playback URL envelope; no account material.
_PROTOCOL_SALT = bytes.fromhex('4dd4c2e6b83162090e52b3c7a6733ba41cb2462b829ab58a196b39db57177524f49baf7f08e8d68d26a72e37c1a95a2f1f05a51892aef2949732b62a38aadd58')


def decode_playback_url(value_base64, seed_base64) -> str | None:
    """Decode an official URL envelope; return None on malformed/unsupported input."""
    if not isinstance(value_base64, str) or not isinstance(seed_base64, str):
        return None
    from Crypto.Cipher import AES
    import struct
    import binascii
    try:
        cipher = base64.b64decode(''.join(value_base64.split()), validate=True)
        seed = base64.b64decode(''.join(seed_base64.split()), validate=True)
        if len(seed) != 32 or len(cipher) < 20 or (len(cipher) - 4) % 16:
            return None
        if struct.unpack('<HH', cipher[:4]) != (0x00A8, 1):
            return None
        first = hashlib.sha512(seed).digest()
        material = hashlib.sha512(first + _PROTOCOL_SALT).digest()
        plain = AES.new(material[:16], AES.MODE_CBC, material[16:32]).decrypt(cipher[4:])
        padding = plain[-1]
        if not 1 <= padding <= 16 or plain[-padding:] != bytes([padding]) * padding:
            return None
        text = plain[:-padding].decode('utf-8', errors='strict')
        return text or None
    except (ValueError, TypeError, UnicodeError, binascii.Error):
        return None


class ProviderError(Exception):
    def __init__(self, code: str, message: str, status: int = 502):
        self.code, self.message, self.status = code, message, status
        super().__init__(message)


def identifier(value) -> str:
    text = str(value or "")
    if not re.fullmatch(r"[0-9]{8,24}", text):
        raise ProviderError("INPUT_INVALID", "剧集标识不正确", 400)
    return text


def number(value, default=0):
    try:
        return max(0, int(value or default))
    except (TypeError, ValueError, OverflowError):
        return default


def normalize_series(raw: dict) -> dict:
    sid = identifier(raw.get("id") or raw.get("seriesId") or raw.get("series_id") or raw.get("book_id"))
    tags = rank_metadata.tags(raw)
    metadata = rank_metadata.metadata(raw)
    actors = raw.get("actors") or raw.get("celebrities") or []
    actors = [str(item.get("演员") or item.get("nickname") or "") if isinstance(item, dict)
              else str(item) for item in actors] if isinstance(actors, list) else []
    if not any(actors):
        actors = [entry["name"] for entry in metadata.get("cast", [])]
    cover = str(raw.get("cover") or raw.get("thumb_url") or "")
    result = {"id": sid, "title": str(raw.get("title") or raw.get("book_name") or "未命名短剧")[:200],
            "cover": cover if cover.startswith("https://") else "", "intro": str(raw.get("intro") or "")[:2000],
            "totalEpisodes": number(raw.get("totalEpisodes") or raw.get("episodeCount") or raw.get("episode_cnt")),
            "tags": tags, "actors": [actor for actor in actors if actor][:20],
            "score": metadata.pop("score", str(raw.get("score") or "")[:20])}
    result.update(metadata)
    content_type = raw.get("content_type")
    if content_type in (None, "", 0, "0", False):
        content_type = raw.get("genre")
    if content_type not in (None, "", 0, "0", False):
        result["contentType"] = content_type
    return result


class SessionVault:
    """Current-user DPAPI storage; plaintext credentials never reach disk."""
    def __init__(self, path):
        self.path = Path(path)
        self.lock = threading.RLock()

    @staticmethod
    def _crypt(data, decrypt=False):
        if os.name != "nt":
            raise ProviderError("ACCOUNT_STORAGE_UNAVAILABLE", "当前系统无法安全保存登录态", 503)

        class Blob(ctypes.Structure):
            _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.POINTER(ctypes.c_ubyte))]

        buffer = ctypes.create_string_buffer(data)
        source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
        output = Blob()
        library = ctypes.WinDLL("crypt32.dll", winmode=0x00000800, use_last_error=True)
        free = ctypes.WinDLL("kernel32.dll", winmode=0x00000800).LocalFree
        free.argtypes, free.restype = [ctypes.c_void_p], ctypes.c_void_p
        if decrypt:
            operation = library.CryptUnprotectData
            operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
        else:
            operation = library.CryptProtectData
            operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_wchar_p, ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32, ctypes.POINTER(Blob)]
        operation.restype = ctypes.c_int
        ok = operation(ctypes.byref(source), None if decrypt else "Hongguo Desktop", None, None, None,
                       1, ctypes.byref(output))  # CRYPTPROTECT_UI_FORBIDDEN
        if not ok:
            raise ProviderError("ACCOUNT_STORAGE_FAILED", "无法安全读取或保存登录态", 500)
        try:
            return ctypes.string_at(output.data, output.size)
        finally:
            free(output.data)

    def load(self):
        with self.lock:
            try:
                encrypted = self.path.read_bytes()
                if not encrypted.startswith(b"HGV1") or len(encrypted) > 131072:
                    return {}
                value = json.loads(self._crypt(encrypted[4:], decrypt=True))
                return value if isinstance(value, dict) else {}
            except (OSError, ValueError, ProviderError):
                return {}

    def save(self, value):
        with self.lock:
            serialized = json.dumps(value or {}, ensure_ascii=False).encode("utf-8")
            if len(serialized) > 65536:
                raise ProviderError("ACCOUNT_STORAGE_FAILED", "登录态内容过大，未能保存", 500)
            encrypted = b"HGV1" + self._crypt(serialized)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            pending = self.path.with_suffix(self.path.suffix + ".partial")
            try:
                pending.write_bytes(encrypted)
                os.replace(pending, self.path)
            except OSError:
                raise ProviderError("ACCOUNT_STORAGE_FAILED", "无法安全保存登录态", 500) from None
            finally:
                pending.unlink(missing_ok=True)
            return dict(value or {})

    def clear(self):
        return self.save({})


class RequestCache:
    """Bounded TTL cache with one fetch per key and no cached failures."""
    def __init__(self, capacity=256):
        self.capacity = capacity
        self.values = OrderedDict()
        self.running = set()
        self.condition = threading.Condition()

    def get(self, key, ttl, loader, *, cacheable=None):
        with self.condition:
            while key in self.running:
                self.condition.wait(timeout=30)
            entry = self.values.get(key)
            if entry and entry[0] > time.monotonic():
                self.values.move_to_end(key)
                return entry[1]
            self.running.add(key)
        try:
            value = loader()
            if cacheable is None or cacheable(value):
                with self.condition:
                    self.values[key] = (time.monotonic() + ttl, value)
                    self.values.move_to_end(key)
                    while len(self.values) > self.capacity:
                        self.values.popitem(last=False)
            return value
        finally:
            with self.condition:
                self.running.discard(key)
                self.condition.notify_all()

    def clear(self):
        with self.condition:
            self.values.clear()

    def invalidate(self, key):
        with self.condition:
            self.values.pop(key, None)


class CatalogCache:
    """Public discovery only: validated disk cache, single refresh and stale-on-error."""
    def __init__(self, path, capacity=12, max_age=3 * 86400):
        self.path, self.capacity, self.max_age = Path(path), capacity, max_age
        self.values = OrderedDict()
        self.running, self.errors, self.retry_at = set(), {}, {}
        self.condition = threading.Condition()
        self.closed = False
        try:
            if self.path.stat().st_size > 1024 * 1024:
                return
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            if saved.get("schema") != 1 or not isinstance(saved.get("entries"), dict):
                return
            now = time.time()
            for key, entry in list(saved["entries"].items())[-capacity:]:
                if not isinstance(key, str) or not re.fullmatch(r"discover:(?:short_play|comic_series|ai_series)(?::[01])?", key) or not isinstance(entry, dict):
                    continue
                at = float(entry.get("at", 0))
                if not math.isfinite(at) or not 0 <= now - at <= max_age:
                    continue
                items = self._items(entry.get("items"))
                if items:
                    self.values[key] = {"at": at, "items": items}
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    @staticmethod
    def _items(rows):
        if not isinstance(rows, list):
            return []
        values, seen = [], set()
        for row in rows[:100]:
            if not isinstance(row, dict):
                continue
            try:
                value = normalize_series(row)
            except (ProviderError, TypeError, ValueError):
                continue
            if value["id"] not in seen:
                seen.add(value["id"])
                values.append(value)
        return values

    def _persist(self):
        now = time.time()
        for key in list(self.values):
            if now - self.values[key]["at"] > self.max_age:
                self.values.pop(key, None)
        while len(self.values) > self.capacity:
            self.values.popitem(last=False)
        pending = self.path.with_suffix(".json.part")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            pending.write_text(json.dumps({"schema": 1, "entries": self.values}, ensure_ascii=False), encoding="utf-8")
            pending.replace(self.path)
        except OSError:
            # Discovery remains usable when the cache directory cannot be written.
            pass
        finally:
            try:
                pending.unlink(missing_ok=True)
            except OSError:
                pass

    def _view(self, key, cached=True):
        entry = self.values[key]
        return {"items": entry["items"], "cached": cached,
                "stale": time.time() - entry["at"] >= 120,
                "updating": key in self.running, "updatedAt": entry["at"],
                **({"warning": self.errors[key]} if key in self.errors else {})}

    def _fetch(self, key, loader):
        try:
            items = self._items(loader())
            if not items:
                raise ProviderError("CATALOG_EMPTY", "当前片单暂时不可用，请稍后刷新")
            with self.condition:
                if self.closed:
                    raise ProviderError("SERVICE_STOPPING", "播放服务正在退出", 503)
                self.values[key] = {"at": time.time(), "items": items}
                self.values.move_to_end(key)
                self.errors.pop(key, None)
                self.retry_at.pop(key, None)
                self._persist()
        except Exception:
            with self.condition:
                self.errors[key] = "片单更新暂时失败，已保留上次内容"
                self.retry_at[key] = time.monotonic() + 10
            raise
        finally:
            with self.condition:
                self.running.discard(key)
                self.condition.notify_all()

    def get(self, key, loader, refresh=False):
        with self.condition:
            if self.closed:
                raise ProviderError("SERVICE_STOPPING", "播放服务正在退出", 503)
            entry = self.values.get(key)
            if entry and time.time() - entry["at"] > self.max_age:
                self.values.pop(key, None)
                entry = None
            if entry and not refresh:
                self.values.move_to_end(key)
                if (time.time() - entry["at"] >= 120 and key not in self.running
                        and time.monotonic() >= self.retry_at.get(key, 0)):
                    self.running.add(key)
                    def update():
                        try:
                            self._fetch(key, loader)
                        except Exception:
                            pass
                    threading.Thread(target=update, name="catalog-refresh", daemon=True).start()
                return self._view(key)
            if key in self.running:
                while key in self.running and not self.closed:
                    self.condition.wait(1)
                if self.closed:
                    raise ProviderError("SERVICE_STOPPING", "播放服务正在退出", 503)
                if key in self.values:
                    return self._view(key)
                raise ProviderError("CATALOG_UNAVAILABLE", "当前片单暂时不可用，请重试")
            self.running.add(key)
        try:
            self._fetch(key, loader)
        except Exception:
            with self.condition:
                if key in self.values:
                    return self._view(key)
            raise
        with self.condition:
            return self._view(key, cached=False)

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()


class Provider:
    def __init__(self, data_dir: Path, sdk=None, account=None, *, web_search=None):
        self.data_dir = Path(data_dir).resolve()
        self.source_dir = self.data_dir / "source-cache"
        self.source_dir.mkdir(parents=True, exist_ok=True)
        self._playback_pref_path = self.data_dir / "playback-preference.json"
        self._playback_pref_lock = threading.RLock()
        self.sdk, self.account = sdk, account
        self.web_search = web_search
        self.source_downloader=SourceDownloader(lambda *args,**kwargs:self.sdk.http_request(*args,**kwargs))
        self.cache = RequestCache()
        self._mobile_empty_until = 0.0
        self._playback_preferences = self._load_playback_preferences()
        self._prefer_website_until = float(self._playback_preferences.get("preferWebsiteUntil") or 0.0)
        self.seasons = SeasonResolver(self.sdk, self.detail_core, self._read,
            search_fallback=web_search.candidates if web_search and callable(getattr(web_search,'candidates',None)) else None,
            store_path=self.data_dir / "season-summary-cache.json")
        self.catalog_cache = CatalogCache(self.data_dir / "catalog-cache.json")
        self.catalog_responses = CatalogResponseCache(self.data_dir / "catalog-cache-v2",
                                                       fresh_age=300, max_age=14 * 86400)
        self.detail_responses = CatalogResponseCache(self.data_dir / "detail-cache-v2",
                                                      capacity=256, max_bytes=64 * 1024 * 1024,
                                                      fresh_age=300, max_age=14 * 86400)
        self.catalog_state = CatalogStateStore(self.data_dir / "catalog-state")
        self._source_guard = threading.Condition()
        self._sources_running = set()
        self._leases = {}
        self._write_lock = threading.Lock()
        self.qr_login = QrLoginManager(self.account, self._commit_qr_session,
            lambda: self.account._session_identity(self.account.load_session() or {}))
        self._last_progress = {}
        self._cooldown_until = 0.0
        self._closed = threading.Event()
        self._history_cursor_key = secrets.token_bytes(32)

    @classmethod
    def from_runtime(cls, data_dir, runtime_dir, signer_url, signer_token=None):
        data_dir, runtime_dir = Path(data_dir).resolve(), Path(runtime_dir).resolve()
        signer_token = "" if signer_token is None else signer_token
        if signer_token and (not isinstance(signer_token, str)
                             or re.fullmatch(r"[0-9a-f]{64}", signer_token) is None):
            raise ValueError("Invalid signer authorization")
        data_dir.mkdir(parents=True, exist_ok=True)
        os.environ.update(HG_DATA_DIR=str(data_dir), HG_RUNTIME_DIR=str(runtime_dir),
                          HONGGUO_DATA_DIR=str(data_dir), HONGGUO_CONTENT_CONFIG=str(data_dir / "content-config.json"),
                          SIGN_SERVER=signer_url, IMPERSONATE="", DEVICE_POOL_SIZE="0")
        names = ["REDIS_URL", "API_KEYS", "HONGGUO_PROXY", "HONGGUO_ACCOUNT_FILE", "HONGGUO_DEVICE_FILE",
                 "HONGGUO_MFA_FILE", "HONGGUO_ACCOUNT_LOG"]
        if network.proxy_mode() != "system":
            names += ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]
        for name in names:
            os.environ.pop(name, None)
        config = {"api_host": "api5-normal-sinfonlineb.fqnovel.com", "base_query": {
            "ac": "wifi", "channel": "update_64", "aid": "8662", "app_name": "novelread",
            "version_code": "73932", "version_name": "7.3.9.32",
            "device_platform": "android", "os": "android", "ssmix": "a",
            "device_type": "25053RT47C", "device_brand": "Redmi", "language": "zh",
            "os_api": "36", "os_version": "16", "manifest_version_code": "73932",
            "resolution": "1280*2772", "dpi": "520", "update_version_code": "73932",
            "host_abi": "arm64-v8a", "dragon_device_type": "phone", "pv_player": "73932",
            "compliance_status": "0", "need_personal_recommend": "1", "player_so_load": "1",
            "is_android_pad_screen": "0"}, "session_headers": {
            "user-agent": "com.phoenix.read/73932 (Linux; U; Android 16; zh_CN; 25053RT47C; Build/BP2A.250605.031.A3; Cronet/TTNetVersion:04657795 2026-01-23 QuicVersion:c67e9834 2025-09-08)",
            "x-tt-store-region": "cn", "x-tt-store-region-src": "did", "passport-sdk-version": "50561"}}
        (data_dir / "content-config.json").write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        sdk = importlib.import_module("vendor.hongguo")
        sdk.SUPPORTS_RELATED_PLAN = True
        # Install the per-launch token before any background identity worker
        # can start signing requests.
        sdk.SIGN_SERVERS = [signer_url] if signer_url else []
        sdk.SIGN_TOKEN = signer_token
        # Never honor a stale legacy proxy override; HG_PROXY_MODE is the only
        # desktop network policy, including for a process that reused a module.
        sdk.HONGGUO_PROXY = ""
        # Load only previously validated host priorities synchronously, then
        # refresh the small data-only manifest in the background. A GitHub
        # outage never blocks service startup or prevents use of built-in routes.
        sdk._PLAYBACK_API_HOSTS = cached_playback_hosts(data_dir, sdk._API_HOSTS)
        account = importlib.import_module("vendor.desktop_account")
        sdk.FEED_MAX_PAGES = 4
        # The category endpoint now returns an empty HTTP 200 when unsigned.
        # Verified with identical payloads: signed requests return real content.
        sdk.SIGN_LIST = True
        vault = SessionVault(data_dir / "account-session.dpapi")
        sdk.session_loader = vault.load
        mfa_vault = SessionVault(data_dir / "account-mfa.dpapi")
        account.load_session, account.save_session = vault.load, vault.save
        account.save_mfa = lambda value: mfa_vault.save({**value, "at": value.get("at") or time.time()})
        def load_mfa():
            value = mfa_vault.load()
            return value if time.time() - number(value.get("at")) < 900 else {}
        account.load_mfa, account.clear_mfa = load_mfa, mfa_vault.clear
        def clear_session():
            mfa_vault.clear()
            return vault.clear()
        account.clear_session = clear_session
        provider = cls(data_dir, sdk, account, web_search=OfficialWebSearch())
        legacy_profile = {**config['base_query'], 'user-agent': config['session_headers']['user-agent']}
        blocked = Path(__file__).resolve().parent / 'legacy-device-hashes.json'
        try:
            forbidden_hashes = json.loads(blocked.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            forbidden_hashes = {}
        identity = DeviceIdentityStore(data_dir, profile=REGISTRATION_PROFILE, legacy_profile=legacy_profile,
                                       forbidden_hashes=forbidden_hashes)
        provider.device_identity_store = identity
        provider.device_identity_worker = None
        sdk.identity_loader = identity.active_identity
        sdk.committed_identity_loader = identity.committed_identity
        account.identity_loader = identity.active_identity
        account.identity_runtime_available = None
        try:
            current = vault.load()
            required = bool(current.get('cookie') or current.get('token'))
            current.clear()
            identity.prepare(require_session_validation=required)
            validation = CandidateValidator(sdk, account, write_lock=provider._write_lock, stop=provider._closed)
            def identity_committed():
                provider.cache.clear()
                provider.seasons.clear()
                provider._last_progress.clear()
                sdk._api_host_pref = None
                sdk._playback_host_pref = None
                try:
                    from vendor import safeguards
                    with safeguards._cache_lock:
                        safeguards._cache.clear()
                except Exception:
                    pass
            registrar = DeviceRegistrar(runtime_dir, data=data_dir / 'registration-temp')
            account.identity_runtime_available = registrar.available()
            if account.identity_runtime_available:
                worker = IdentityWorker(identity, registrar, validation,
                                        require_session_validation=required,
                                        commit_guard=validation.commit_guard, committed=identity_committed)
                provider.device_identity_worker = worker
                worker.start()
            else:
                # Keep the durable seed pending without spending a registration
                # reservation when the packaged encoder is incomplete.
                registrar.close()
        except IdentityError:
            # UI/gateway readiness remains independent of external registration.
            # The store's credential-free status exposes a recoverable error.
            pass
        def refresh_playback_hosts():
            while not provider._closed.is_set():
                try:
                    sdk._PLAYBACK_API_HOSTS = load_playback_hosts(data_dir, sdk._API_HOSTS)
                except Exception:
                    pass
                if provider._closed.wait(6 * 60 * 60):
                    break
        threading.Thread(target=refresh_playback_hosts, name="playback-host-config", daemon=True).start()
        return provider

    def _load_playback_preferences(self):
        try:
            value = json.loads(self._playback_pref_path.read_text(encoding="utf-8"))
            if not isinstance(value, dict):
                return {}
            until = value.get("preferWebsiteUntil")
            return {
                "preferWebsiteUntil": float(until) if isinstance(until, (int, float)) and until > time.time() else 0.0,
            }
        except Exception:
            return {}

    def _save_playback_preferences(self):
        with self._playback_pref_lock:
            try:
                self._playback_pref_path.parent.mkdir(parents=True, exist_ok=True)
                pending = self._playback_pref_path.with_name(self._playback_pref_path.name + ".part")
                pending.write_text(json.dumps(self._playback_preferences, ensure_ascii=False), encoding="utf-8")
                pending.replace(self._playback_pref_path)
            except Exception:
                pass

    def _reset_playback_preferences(self):
        self._mobile_empty_until = 0.0
        self._prefer_website_until = 0.0
        with self._playback_pref_lock:
            self._playback_preferences = {}
            self._save_playback_preferences()
        reset = getattr(self.web_search, "reset_fallback_state", None)
        if callable(reset):
            try:
                reset()
            except Exception:
                pass

    def _read(self, label, loader):
        if self._closed.is_set():
            raise ProviderError("SERVICE_STOPPING", "播放服务正在退出", 503)
        try:
            return loader()
        except ProviderError:
            raise
        except requests.Timeout:
            raise ProviderError("UPSTREAM_TIMEOUT", f"{label}连接超时，请稍后重试", 504) from None
        except Exception as error:
            if getattr(error, "empty_model", False):
                wrapped = ProviderError("UPSTREAM_UNAVAILABLE", f"暂时无法{label}，请稍后重试", 503)
                wrapped.empty_model = True
                raise wrapped from None
            # A fresh install registers its device in the background. If the
            # user opens Discover before that completes, wait for the bounded
            # one-shot initialization instead of leaving the page stuck on a
            # transient error that requires a manual reload.
            if (getattr(error, "code", None) == "IDENTITY_NOT_COMMITTED"
                    and self._wait_for_identity()):
                try:
                    return loader()
                except ProviderError:
                    raise
                except requests.Timeout:
                    raise ProviderError("UPSTREAM_TIMEOUT", f"{label}连接超时，请稍后重试", 504) from None
                except Exception:
                    pass
            raise ProviderError("UPSTREAM_UNAVAILABLE", f"暂时无法{label}，请稍后重试") from None

    def _cursor_get(self, key):
        value = self.cache.get(key, PAGINATION_TTL_SECONDS, lambda: None,
                               cacheable=lambda item: item is not None)
        if value is None:
            value = self.catalog_state.get(state_key(*key))
            if value is not None:
                self.cache.get(key, PAGINATION_TTL_SECONDS, lambda: value,
                               cacheable=lambda item: item is not None)
        return value

    def _cursor_put(self, key, value, ttl=PAGINATION_TTL_SECONDS):
        self.cache.get(key, ttl, lambda: value, cacheable=lambda item: item is not None)
        self.catalog_state.set(state_key(*key), value, ttl)

    def _cursor_exists(self, key):
        value = self.cache.get(key, PAGINATION_TTL_SECONDS, lambda: None,
                               cacheable=lambda item: item is not None)
        return value is not None or self.catalog_state.exists(state_key(*key))

    def _wait_for_identity(self, timeout=15.0):
        worker = getattr(self, "device_identity_worker", None)
        wait = getattr(worker, "wait", None)
        if not callable(wait):
            return False
        try:
            return bool(wait(timeout))
        except Exception:
            return False

    @staticmethod
    def _genre(genre):
        if genre not in GENRES:
            raise ProviderError("INPUT_INVALID", "内容类型不正确", 400)
        return genre

    @staticmethod
    def _gender(value):
        gender = str(value or "")
        if gender not in {"", "0", "1"}:
            raise ProviderError("INPUT_INVALID", "内容受众偏好不正确", 400)
        return gender

    @staticmethod
    def _list(rows):
        result, seen = [], set()
        for row in rows or []:
            try:
                series = normalize_series(row)
            except (ProviderError, AttributeError):
                continue
            if series["id"] not in seen:
                seen.add(series["id"])
                result.append(series)
        return result

    def home(self, genre="short_play", cursor="", mode="discover", refresh=False, gender=""):
        self._genre(genre)
        if mode not in {"discover", "recommend"}:
            raise ProviderError("INPUT_INVALID", "推荐页面不正确", 400)
        gender = self._gender(gender)
        if mode == "discover":
            key = "discover:" + genre + (":" + gender if gender else "")
            options = {"gender": gender} if gender else {}
            page = self.catalog_cache.get(key,
                lambda: self._read("读取片单", lambda: self._list(self.sdk.browse(genre, sort="hot_score", max_items=30, **options))),
                refresh=refresh)
            return {**page, "hasMore": False, "cursor": ""}
        if not isinstance(cursor, str) or len(cursor) > 1024:
            raise ProviderError("INPUT_INVALID", "推荐游标已失效，请刷新", 400)
        if gender:
            return self._gender_recommend(genre, gender, cursor, refresh)
        if genre == "short_play":
            return self._recommend_feed(genre, cursor, refresh)
        return self._recommend_browse(genre, gender, cursor, refresh)

    @staticmethod
    def _feed_cursor(session, offset):
        return base64.urlsafe_b64encode(json.dumps({"session": session, "offset": offset},
                    separators=(",", ":")).encode()).decode().rstrip("=")

    def _recommend_feed(self, genre, cursor, refresh):
        if cursor:
            try:
                state = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
                session, offset = str(state["session"]), int(state["offset"])
                if not 0 <= offset <= 100000 or len(session) > 512:
                    raise ValueError()
            except Exception:
                raise ProviderError("INPUT_INVALID", "推荐游标已失效，请刷新", 400) from None
            def read_more():
                response = self._read("读取推荐", lambda: self.sdk.feed(session=session, offset=offset, limit=RECOMMEND_FEED_BATCH))
                items = self._list(response.get("items") or [])
                next_offset = number(response.get("offset"))
                next_session = str(response.get("session") or session)[:512]
                # 滚动续页也推进换一批的游标，避免之后的换一批重复已展示作品。
                state_key = ("recommend-feed", genre, "")
                saved = self.catalog_state.get(state_key)
                seen = list(saved.get("seen") or []) if isinstance(saved, dict) else []
                for item in items:
                    if item["id"] not in seen:
                        seen.append(item["id"])
                self.catalog_state.set(state_key, {"session": next_session, "offset": next_offset,
                                                   "seen": seen[-400:], "exhausted": response.get("has_more") is False},
                                       RECOMMEND_STATE_TTL)
                next_cursor = self._feed_cursor(next_session, next_offset)
                return {"items": items, "hasMore": bool(items) and next_offset > offset,
                        "cursor": next_cursor if next_offset > offset else ""}
            return self.cache.get(("home", "recommend", cursor), 30, read_more)
        key = ("recommend-feed-page", genre, "")
        if refresh:
            self.cache.invalidate(key)
        return self.cache.get(key, 30, lambda: self._recommend_feed_batch(genre))

    def _recommend_feed_batch(self, genre):
        state_key = ("recommend-feed", genre, "")
        state = self.catalog_state.get(state_key)
        session, offset, seen, exhausted = "", 0, [], False
        if isinstance(state, dict):
            session = str(state.get("session") or "")[:512]
            offset = max(0, number(state.get("offset")))
            seen = [str(value) for value in (state.get("seen") or []) if isinstance(value, (str, int))][-400:]
            exhausted = bool(state.get("exhausted"))
        if exhausted:
            # 推荐流已经翻到底：换一批从头再来，允许重新出现早先的作品。
            session, offset, seen, exhausted = "", 0, [], False
        want = RECOMMEND_FEED_BATCH
        items, ids, restarted, has_more = [], set(), False, True
        for _ in range(4):
            response = self._read("读取推荐", lambda: self.sdk.feed(session=session, offset=offset, limit=want))
            rows = self._list(response.get("items") or [])
            next_session = str(response.get("session") or session)[:512]
            next_offset = number(response.get("offset"))
            progressed = bool(rows) and (next_offset > offset or next_session != session)
            duplicates = 0
            for item in rows:
                if item["id"] in ids or item["id"] in seen:
                    duplicates += 1
                    continue
                seen.append(item["id"])
                ids.add(item["id"])
                items.append(item)
                if len(items) >= want:
                    break
            if progressed:
                session, offset = next_session, next_offset
            has_more = response.get("has_more") is not False
            if len(items) >= want:
                break
            if not progressed or not rows:
                if restarted:
                    break
                session, offset, seen, restarted = "", 0, [], True
                continue
            if duplicates == 0:
                # 这一批上游返回的都是新作品，无需额外翻页。
                break
            if restarted:
                break
            # 与之前批次有重叠时，继续沿新游标取下一段补足。
            if not has_more:
                if restarted:
                    break
                session, offset, seen, restarted = "", 0, [], True
        exhausted = not has_more and len(items) < want
        self.catalog_state.set(state_key, {"session": session, "offset": offset,
                                          "seen": seen[-400:], "exhausted": exhausted}, RECOMMEND_STATE_TTL)
        next_cursor = self._feed_cursor(session, offset) if items else ""
        return {"items": items, "hasMore": bool(items) and not exhausted,
                "cursor": next_cursor if bool(items) and not exhausted else ""}

    def _recommend_browse(self, genre, gender, cursor, refresh):
        if cursor:
            raise ProviderError("INPUT_INVALID", "推荐游标已失效，请刷新", 400)
        key = ("recommend-browse-page", genre, gender or "")
        if refresh:
            self.cache.invalidate(key)
        page_reader = getattr(self.sdk, "browse_page", None)
        if not callable(page_reader):
            def legacy():
                options = {"gender": gender} if gender else {}
                return {"items": self._list(self._read("读取推荐", lambda: self.sdk.browse(
                            genre, sort="hot_score", max_items=RECOMMEND_BATCH, **options))),
                        "hasMore": False, "cursor": ""}
            return self.cache.get(key, 30, legacy)
        return self.cache.get(key, 30, lambda: self._recommend_browse_batch(genre, gender, page_reader))

    def _recommend_browse_batch(self, genre, gender, page_reader):
        """按热榜游标连续切批：每次换一批取下一段未展示过的分类页作品。"""
        state_key = ("recommend-browse", genre, gender or "")
        state = self.catalog_state.get(state_key)
        offset, shown, seen, buffer, exhausted = 0, [], [], [], False
        if isinstance(state, dict):
            offset = max(0, number(state.get("offset")))
            shown = [str(value) for value in (state.get("shown") or []) if isinstance(value, (str, int))][-500:]
            seen = [str(value) for value in (state.get("seen") or []) if isinstance(value, (str, int))][-500:]
            buffer = [row for row in (state.get("buffer") or []) if isinstance(row, dict) and row.get("id")]
            exhausted = bool(state.get("exhausted"))
        if exhausted:
            offset, shown, seen, exhausted = 0, [], [], False
        items, ids, restarted = [], set(), False
        for _ in range(12):
            while buffer and len(items) < RECOMMEND_BATCH:
                row = buffer.pop(0)
                sid = str(row.get("id") or "")
                if not sid or sid in ids:
                    continue
                ids.add(sid)
                seen.append(sid)
                items.append(row)
            if len(items) >= RECOMMEND_BATCH:
                break
            if exhausted:
                if restarted:
                    break
                offset, shown, seen, exhausted, restarted = 0, [], [], False, True
            data = self._read("读取推荐", lambda: page_reader(
                genre, sort="hot_score", offset=offset, shown=shown,
                **({"gender": gender} if gender else {})))
            rows = self._list(data.get("items") or [])
            next_offset = number(data.get("offset"))
            next_shown = [str(value) for value in (data.get("shown") or shown)][-500:]
            progressed = bool(rows) and (next_offset > offset or next_shown != shown)
            if not progressed:
                if restarted:
                    break
                offset, shown, seen, exhausted, restarted = 0, [], [], False, True
                continue
            offset, shown = next_offset, next_shown
            exhausted = data.get("hasMore") is False
            added = 0
            for item in rows:
                if item["id"] in ids or item["id"] in seen:
                    continue
                buffer.append(item)
                added += 1
            if restarted and added == 0:
                break
        self.catalog_state.set(state_key, {
            "offset": offset, "shown": shown, "seen": seen[-500:],
            "buffer": buffer[:RECOMMEND_BATCH], "exhausted": exhausted,
        }, RECOMMEND_STATE_TTL)
        return {"items": items[:RECOMMEND_BATCH], "hasMore": False, "cursor": ""}

    def _gender_recommend(self, genre, gender, cursor, refresh):
        if not isinstance(cursor, str) or len(cursor) > 1024:
            raise ProviderError("INPUT_INVALID", "推荐游标已失效，请刷新", 400)
        page_reader = getattr(self.sdk, "browse_page", None)
        if not page_reader:
            key = ("home-gender-fallback", genre, gender)
            if refresh:
                self.cache.invalidate(key)
            def read():
                if cursor:
                    raise ProviderError("CURSOR_EXPIRED", "推荐片单已更新，请刷新后继续", 400)
                rows = self._read("读取推荐", lambda: self.sdk.browse(
                    genre, sort="hot_score", gender=gender, max_items=30))
                return {"items": self._list(rows), "hasMore": False, "cursor": ""}
            return self.cache.get(key, 30, read)
        key = ("home-gender-page", genre, gender, cursor)
        if refresh:
            self.cache.invalidate(key)
        def load():
            offset, shown = 0, []
            if cursor:
                old = self.cache.get(("home-gender-cursor", cursor), PAGINATION_TTL_SECONDS, lambda: None)
                if not isinstance(old, dict) or old.get("scope") != [genre, gender]:
                    raise ProviderError("CURSOR_EXPIRED", "推荐片单已更新，请刷新后继续", 400)
                try:
                    offset, shown = int(old["offset"]), list(old["shown"])
                except (KeyError, TypeError, ValueError):
                    raise ProviderError("CURSOR_EXPIRED", "推荐片单已更新，请刷新后继续", 400) from None
                if offset < 0 or offset > 10000 or len(shown) > 500 or any(not isinstance(item, str) for item in shown):
                    raise ProviderError("CURSOR_EXPIRED", "推荐片单已更新，请刷新后继续", 400)
            else:
                rotation_key = ("recommend-gender-page", genre, gender)
                rotation = self.catalog_state.get(rotation_key)
                if isinstance(rotation, dict) and not rotation.get("exhausted"):
                    offset = max(0, number(rotation.get("offset")))
                    shown = [str(item) for item in (rotation.get("shown") or []) if isinstance(item, (str, int))][-500:]
            data = self._read("读取推荐", lambda: page_reader(
                genre, sort="hot_score", offset=offset, shown=shown, gender=gender))
            items = self._list(data.get("items") or [])
            if not cursor and not items and (offset or shown):
                # 分类页已翻到末尾：下一次换一批回到开头。
                offset, shown = 0, []
                data = self._read("读取推荐", lambda: page_reader(
                    genre, sort="hot_score", offset=0, shown=[], gender=gender))
                items = self._list(data.get("items") or [])
            if not cursor:
                self.catalog_state.set(("recommend-gender-page", genre, gender), {
                    "offset": number(data.get("offset")),
                    "shown": [str(item) for item in (data.get("shown") or shown)][-500:],
                    "exhausted": data.get("hasMore") is False,
                }, RECOMMEND_STATE_TTL)
            has_more = bool(data.get("hasMore")) and bool(items)
            next_cursor = ""
            if has_more:
                next_cursor = secrets.token_hex(12)
                state = {"scope": [genre, gender], "offset": data.get("offset", offset + len(items)),
                         "shown": data.get("shown", shown)}
                self.cache.get(("home-gender-cursor", next_cursor), PAGINATION_TTL_SECONDS, lambda: state)
            return {"items": items, "hasMore": has_more, "cursor": next_cursor}
        return self.cache.get(key, 30, load)

    def search(self, query, cursor='', refresh=False):
        query = str(query or "").strip()
        if not 1 <= len(query) <= 80 or any(ord(char) < 32 for char in query):
            raise ProviderError("INPUT_INVALID", "请输入 1–80 个字的剧名", 400)
        if hasattr(self.sdk, 'search_page'):
            return self._search_page(query, cursor, refresh)
        def fetch(term):
            def read():
                rows = self._read("搜索短剧", lambda: self.sdk.search(term, max_items=40))
                return SearchRows(self._list(rows), complete=getattr(rows, 'complete', True))
            return self.cache.get(("search", term), 120,
                read, cacheable=lambda rows: rows.complete)
        try:
            return search_series(query, fetch)
        except ProviderError as original:
            if self.web_search is None:
                raise
            try:
                rows = self._list(self.web_search.search(query))
                if not rows:
                    raise original
                return {'items': rank_results(query, rows), 'source': 'official-web',
                        'warning': '手机搜索暂时未能连接，已使用官网结果，可刷新重新查询'}
            except Exception:
                raise original from None

    def _search_page(self, query, cursor='', refresh=False):
        key=('search-page', query, cursor)
        if refresh:
            self.cache.invalidate(key)
        def load():
            continuation=None
            if cursor:
                continuation=self.cache.get(('search-cursor',cursor),PAGINATION_TTL_SECONDS,lambda:None)
                if not continuation or continuation['query']!=query:
                    raise ProviderError('CURSOR_EXPIRED','搜索结果已更新，请刷新后继续',400)
            old=continuation or {'offset':0,'passback':'','search_id':'','seen':[]}
            try:
                response=self._read('搜索短剧',lambda:self.sdk.search_page(query,offset=old['offset'],
                    passback=old['passback'],search_id=old['search_id']))
            except ProviderError as original:
                if cursor or self.web_search is None:
                    raise
                try:
                    rows=self._list(self.web_search.search(query))
                    if not rows:raise original
                    return {'items':rank_results(query,rows),'hasMore':False,'cursor':'','source':'official-web',
                            'warning':'手机搜索暂时未能连接，已使用官网结果，可刷新重新查询'}
                except Exception:
                    raise original from None
            seen=set(old['seen'])
            items=[item for item in self._list(response['items']) if item['id'] not in seen]
            next_cursor=''
            has_more=bool(response['hasMore']) and bool(items)
            if has_more:
                seen.update(item['id'] for item in items)
                if len(seen)>5000:
                    has_more=False
                else:
                    next_cursor=secrets.token_hex(12)
                    next_state={'query':query,'offset':response['offset'],'passback':response['passback'],
                                'search_id':response['search_id'],'seen':list(seen)}
                    self.cache.get(('search-cursor',next_cursor),PAGINATION_TTL_SECONDS,lambda:next_state)
            warning='' if response.get('complete',True) else '部分搜索结果暂未补齐，可刷新重新查询'
            if response['hasMore'] and not items:
                warning='搜索服务重复返回已有结果，已保留作品，可刷新重试'
            return {'items':rank_results(query,items),'hasMore':has_more,'cursor':next_cursor,'source':'mobile-drama',
                    **({'warning':warning} if warning else {})}
        return self.cache.get(key,60,load,cacheable=lambda result:'warning' not in result)

    def search_suggestions(self, query):
        query = str(query or '').strip()
        if not 1 <= len(query) <= 80 or any(ord(char) < 32 for char in query):
            raise ProviderError('INPUT_INVALID', '请输入 1–80 个字的剧名', 400)
        def load():
            if self.web_search is not None:
                try:
                    rows = self._list(self.web_search.suggestions(query, max_items=8))
                    return {'items': rank_results(query, rows, limit=8), 'source': 'official-web'}
                except Exception:
                    pass
            read = getattr(self.sdk, 'suggestions', None)
            rows = self._read('搜索短剧', lambda: read(query, max_items=8) if read else self.sdk.search(query, max_items=8))
            return {'items': rank_results(query, self._list(rows), limit=8), 'source': 'mobile',
                    **({'warning': '部分搜索结果暂未补齐'} if not getattr(rows, 'complete', True) else {})}
        return self.cache.get(('suggestions', query), 30, load, cacheable=lambda result: 'warning' not in result)

    def rank(self, board="hot", genre="short_play", cursor="", refresh=False, limit=None,
             gender="", panel="", background=""):
        if genre != "series":
            self._genre(genre)
        boards = RANK_GENRES.get(genre, {}).get("boards", {})
        if board not in boards:
            raise ProviderError("INPUT_INVALID", "榜单不正确", 400)
        if not isinstance(cursor, str) or len(cursor) > 80:
            raise ProviderError("INPUT_INVALID", "榜单分页不正确", 400)
        if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 99):
            raise ProviderError("INPUT_INVALID", "榜单每页数量不正确", 400)
        gender = self._gender(gender)
        for label, value in (("榜单分类", panel), ("榜单背景", background)):
            if not isinstance(value, str) or len(value) > 512 or (
                    value and not re.fullmatch(r"[A-Za-z0-9_/-]{1,80}(?:,[A-Za-z0-9_/-]{1,80}){0,11}", value)):
                raise ProviderError("INPUT_INVALID", label + "筛选不正确", 400)
        batch = limit if limit is not None else 0
        key = response_key("rank", genre, board, cursor, batch, panel, background, gender)
        def load():
            return self._rank_page(genre, board, cursor, refresh, batch_size=limit,
                                   panel=panel, background=background, gender=gender)
        result = self.catalog_responses.get(key, load, refresh=refresh)
        if result.get("cursor") and not self._cursor_exists(("rank-cursor", result["cursor"])):
            # The cached prefix outlived its cursor state (for example after a
            # long pause). Refresh once instead of returning a page that cannot
            # continue; the fresh response starts a new resumable session.
            self.catalog_responses.invalidate(key)
            result = self.catalog_responses.get(key, load, refresh=True)
        if result.get("cursor"):
            result["resumable"] = True
        return result

    @staticmethod
    def _selector_has_gender(filters, gender):
        groups = filters.get("groups") if isinstance(filters, dict) else None
        if not isinstance(groups, list):
            return False
        wanted = "gender_male" if gender == "1" else "gender_female"
        for group in groups:
            if not isinstance(group, dict) or (group.get("name") != "综合" and group.get("type") != "other"):
                continue
            ids = {item.get("id") for item in group.get("items", []) if isinstance(item, dict)}
            if wanted in ids:
                return True
        return False

    @staticmethod
    def _panel_parts(panel):
        return [part for part in str(panel or "").split(",") if part]

    @staticmethod
    def _panel_has_gender(panel):
        return any(part in ("gender_male", "gender_female") for part in str(panel or "").split(","))

    @staticmethod
    def _panel_with_gender(panel, gender):
        wanted = "gender_male" if gender == "1" else "gender_female"
        parts = [part for part in str(panel or "").split(",") if part]
        if wanted not in parts:
            parts.append(wanted)
        return ",".join(parts)

    @staticmethod
    def _allowed_old_panels(panel, gender):
        base = frozenset(part for part in str(panel or "").split(",") if part)
        allowed = {base}
        if gender and not Provider._panel_has_gender(panel):
            wanted = "gender_male" if gender == "1" else "gender_female"
            allowed.add(frozenset(base | {wanted}))
        return allowed

    def _rank_page(self, genre, board, cursor, refresh, batch_size=None,
                   panel="", background="", gender=""):
        key = ("rank-page", genre, board, panel, background, gender, cursor, batch_size)
        if refresh:
            self.cache.invalidate(key)

        def fetch(continuation, panel_value):
            response = self._read("读取排行榜", lambda: read_rank_page(
                self.sdk, genre, board, continuation, panel=panel_value, background=background))
            return response

        def load():
            old, filters = None, None
            effective_panel = panel
            if cursor:
                old = self._cursor_get(("rank-cursor", cursor))
                if (not isinstance(old, dict) or old.get("genre") != genre or old.get("board") != board
                        or old.get("gender", "") != gender or old.get("background", "") != background):
                    raise ProviderError("CURSOR_EXPIRED", "榜单已更新，请刷新后继续", 400)
                old_panel = old.get("panel", "")
                old_parts = frozenset(self._panel_parts(old_panel))
                if old_parts not in self._allowed_old_panels(panel, gender):
                    raise ProviderError("CURSOR_EXPIRED", "榜单已更新，请刷新后继续", 400)
                effective_panel = old_panel
                filters = old.get("filters")
            seen = set(old["seen"]) if old else set()
            continuation = old["continuation"] if old else None
            items, warning, has_more = [], "", False
            first_response = None
            if not cursor and gender and not self._panel_has_gender(panel):
                # The selector tells us whether "综合" actually offers a
                # gender option; never inject an unsupported selector id.
                probe = fetch(None, panel)
                filters = probe.get("filters") or filters
                if self._selector_has_gender(filters, gender):
                    effective_panel = self._panel_with_gender(panel, gender)
                    first_response = fetch(None, effective_panel)
                    filters = first_response.get("filters") or filters
                else:
                    effective_panel = panel
                    first_response = probe
            if batch_size is None:
                # Keep the one-upstream-page contract for direct callers. Skip
                # a bounded run of duplicate/invalid cells without declaring a
                # broken upstream complete.
                for attempt in range(3):
                    if attempt == 0 and first_response is not None:
                        response, first_response = first_response, None
                    else:
                        response = fetch(continuation, effective_panel)
                    filters = response.get("filters") or filters
                    items = [item for item in self._list(response["items"]) if item["id"] not in seen]
                    has_more, continuation = response["hasMore"], response["continuation"]
                    warning = response["warning"]
                    if items or not has_more:
                        break
                if has_more and not items:
                    has_more = False
                    warning = "榜单服务重复返回已有作品，已保留片单，请刷新重试"
                if has_more:
                    seen.update(item["id"] for item in items)
            else:
                # The desktop asks for up to 99 works at a time. Official pages
                # are smaller, so aggregate cursors here and preserve overflow.
                target = min(99, max(1, int(batch_size)))
                pending = list(old.get("pending", [])) if old else []
                upstream_more = bool(old.get("upstream_more", True)) if old else True
                scanned, stalled = 0, 0
                while len(items) < target:
                    while pending and len(items) < target:
                        item = pending.pop(0)
                        if item["id"] not in seen:
                            items.append(item)
                            seen.add(item["id"])
                    if len(items) >= target or not upstream_more or scanned >= 20:
                        break
                    if first_response is not None:
                        response, first_response = first_response, None
                    else:
                        response = fetch(continuation, effective_panel)
                    filters = response.get("filters") or filters
                    scanned += 1
                    continuation = response["continuation"]
                    upstream_more = bool(response["hasMore"])
                    warning = response["warning"]
                    page_items, page_ids = [], set()
                    for item in self._list(response["items"]):
                        if item["id"] in seen or item["id"] in page_ids:
                            continue
                        page_ids.add(item["id"])
                        page_items.append(item)
                    remaining = target - len(items)
                    items.extend(page_items[:remaining])
                    seen.update(item["id"] for item in page_items[:remaining])
                    pending = page_items[remaining:]
                    stalled = stalled + 1 if not page_items else 0
                    if warning:
                        upstream_more = False
                        break
                    if stalled >= 3:
                        upstream_more = False
                        warning = "榜单服务重复返回已有作品，已保留片单，请刷新重试"
                        break
                has_more = bool(pending) or upstream_more
            next_cursor = ""
            if has_more:
                if len(seen) > 5000:
                    has_more = False
                    warning = "本次浏览作品较多，请刷新榜单继续查看"
                else:
                    next_cursor = secrets.token_hex(12)
                    state = {"genre": genre, "board": board, "panel": effective_panel,
                             "background": background, "gender": gender,
                             "seen": list(seen), "continuation": continuation}
                    if filters:
                        state["filters"] = filters
                    if batch_size is not None:
                        state.update({"pending": pending, "upstream_more": upstream_more})
                    self._cursor_put(("rank-cursor", next_cursor), state)
            body = {"items": items, "hasMore": has_more, "cursor": next_cursor}
            if filters:
                body["filters"] = filters
            if warning:
                body["warning"] = warning
            return body
        return self.cache.get(key, 120, load, cacheable=lambda result: "warning" not in result)

    def filters(self, genre="short_play"):
        self._genre(genre)
        key = response_key("filters", genre)
        cached = self.catalog_responses.get(
            key,
            lambda: {"rows": self.cache.get(
                ("filters", genre), 600,
                lambda: self._read("读取筛选条件", lambda: self.sdk.filters(genre)))},
            fresh_age=600)
        rows = cached.get("rows") if isinstance(cached, dict) else []
        groups = []
        labels = {"category_dim_theme": "题材", "category_dim_role": "设定", "category_dim_epoch": "背景",
                  "category_dim_art_style": "画风", "gender": "受众",
                  "creation_status": "连载状态", "online_time": "上新时间"}
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict) or row.get("type") not in labels:
                continue
            options, seen = [], set()
            candidates = row.get("items")
            for option in candidates[:160] if isinstance(candidates, list) else []:
                if not isinstance(option, dict):
                    continue
                raw_id = option.get("id")
                name = str(option.get("name") or "").strip()[:80]
                value = str(raw_id) if raw_id is not None and not isinstance(raw_id, bool) else ""
                if name and not name.startswith(("全部", "不限")) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value) and value not in seen:
                    options.append({"id": value, "name": name})
                    seen.add(value)
            if options:
                groups.append({"type": row["type"], "name": labels[row["type"]], "items": options})
        themes = next((group["items"] for group in groups if group["type"] == "category_dim_theme"), [])
        return {"items": [], "filters": {"themes": [item["name"] for item in themes],
                                            "themeOptions": themes, "groups": groups}}

    def browse(self, genre="short_play", sort="hot_score", theme="", setting="", background="", cursor="", refresh=False,
               *, gender="", days="", status="", style=""):
        self._genre(genre)
        if sort not in SORTS or any(not isinstance(value, str) or len(value) > 80 for value in (theme, setting, background, cursor, gender, days, status, style)):
            raise ProviderError("INPUT_INVALID", "筛选条件不正确", 400)
        filters = self.filters(genre)["filters"]
        selected = {"category_dim_theme": theme, "category_dim_role": setting, "category_dim_epoch": background,
                    "gender": gender, "online_time": days, "creation_status": status, "category_dim_art_style": style}
        for kind, value in selected.items():
            if value and not any(group["type"] == kind and any(item["id"] == value for item in group["items"]) for group in filters["groups"]):
                raise ProviderError("INPUT_INVALID", "这项筛选已更新，请重新选择", 400)
        scope = (genre, sort, theme, setting, background, gender, days, status, style)
        extra = {key: value for key, value in {"gender": gender, "days": days, "status": status, "style": style}.items() if value}

        def read():
            offset, shown = 0, []
            if cursor:
                continuation = self._cursor_get(("browse-cursor", cursor))
                if (not continuation
                        or tuple(continuation.get("scope") or []) != scope):
                    raise ProviderError("CURSOR_EXPIRED", "片单已更新，请刷新后继续浏览", 400)
                offset, shown = continuation["offset"], continuation["shown"]
            page_reader = getattr(self.sdk, "browse_page", None)
            if page_reader:
                data = self._read("读取片单", lambda: page_reader(genre, sort=sort, theme=theme or None,
                    setting=setting or None, background=background or None, offset=offset, shown=shown, **extra))
                items, has_more = self._list(data.get("items") or []), bool(data.get("hasMore"))
            else:
                items = self._read("读取片单", lambda: self._list(self.sdk.browse(genre, sort=sort,
                    theme=theme or None, setting=setting or None, background=background or None, max_items=50, **extra)))
                data, has_more = {}, False
            next_cursor = ""
            if has_more and items:
                next_cursor = secrets.token_hex(12)
                self._cursor_put(("browse-cursor", next_cursor), {"scope": scope,
                    "offset": data["offset"], "shown": data["shown"]})
            return {"items": items, "filters": filters, "hasMore": has_more and bool(items), "cursor": next_cursor}

        key = response_key("browse", *scope, cursor)
        if refresh:
            self.catalog_responses.invalidate(key)
        result = self.catalog_responses.get(key, read, refresh=refresh)
        if result.get("cursor") and not self._cursor_exists(("browse-cursor", result["cursor"])):
            self.catalog_responses.invalidate(key)
            result = self.catalog_responses.get(key, read, refresh=True)
        if result.get("cursor"):
            result["resumable"] = True
        return result

    def detail_core(self, series_id):
        """Episodes and container metadata only; never waits for public enrichment."""
        sid = identifier(series_id)
        def read():
            meta, rows = self.sdk.get_episodes(sid)
            episodes = [{"index": number(row.get("index")), "vid": identifier(row.get("vid")),
                         "title": str(row.get("title") or f"第 {number(row.get('index'))} 集")[:100],
                         "duration": number(row.get("duration"))} for row in rows if number(row.get("index"))]
            meta = meta if isinstance(meta, dict) else {}
            title = str(meta.get("title") or meta.get("series_title") or "").strip()
            has_title = bool(title and title != sid)
            meaningful = has_title or any(meta.get(key) for key in (
                "intro", "series_intro", "cover", "series_cover",
                "episode_cnt", "tags", "category", "actors", "celebrities", "cast",
                "score", "hot_score", "play_cnt", "series_play_cnt", "followed_cnt", "digg_cnt",
            ))
            if not episodes and not meaningful:
                # Reservation/upcoming entries can have no playable episodes yet.
                # Keep the empty shell so enrichment/list metadata may still open
                # the detail page; a truly unknown id stays a 404 in detail().
                return {"series": None, "episodes": []}
            raw = {**meta, "id": sid}
            series = normalize_series(raw)
            if not has_title:
                series["title"] = ""
            return {"series": series, "episodes": episodes}
        key = response_key("detail", sid)
        result = self.detail_responses.get(
            key, lambda: self._read("读取剧集", read),
            cacheable=lambda value: value.get("series") is not None)
        return {"series": result.get("series"), "episodes": result.get("episodes") or []}

    def detail_enrichment(self, series_id):
        """Public score/comment/creator metadata, cached separately from the episode list."""
        return self._detail_enrichment(identifier(series_id))

    def detail_fast(self, series_id):
        """Detail dialog payload: episodes arrive without waiting for slow enrichment."""
        sid = identifier(series_id)
        core = self.detail_core(sid)
        if core.get("series") is None:
            # Rare empty shell: keep the legacy lookup so unknown ids still 404
            # and upcoming entries may resolve through public enrichment.
            return self.detail(sid)
        return core

    def detail(self, series_id):
        sid = identifier(series_id)
        core = self.detail_core(sid)
        enrichment = self._detail_enrichment(sid)
        if core.get("series") is None:
            if not enrichment:
                raise ProviderError("SERIES_NOT_FOUND", "这部剧暂时没有可播放的剧集", 404)
            base = normalize_series({"id": sid, "title": ""})
            base["title"] = ""
            return {"series": {**base, **enrichment}, "episodes": []}
        if not enrichment:
            return core
        return {**core, "series": {**core["series"], **enrichment}}

    def _detail_enrichment(self, sid):
        stats_reader = getattr(self.sdk, "book_stats", None)
        creators_reader = getattr(self.sdk, "main_creators", None)
        if not callable(stats_reader) and not callable(creators_reader):
            return {}

        def load():
            results = {}

            def run(key, reader):
                try:
                    value = reader(sid)
                    if isinstance(value, dict):
                        results[key] = value
                except Exception:
                    pass

            threads = []
            for key, reader in (("stats", stats_reader), ("creators", creators_reader)):
                if not callable(reader):
                    continue
                thread = threading.Thread(target=run, args=(key, reader),
                                          name="detail-enrichment-" + key, daemon=True)
                thread.start()
                threads.append(thread)
            deadline = time.monotonic() + DETAIL_ENRICH_TIMEOUT
            for thread in threads:
                thread.join(max(0.0, deadline - time.monotonic()))
            out = {}
            stats = results.get("stats") or {}
            score = stats.get("score")
            if isinstance(score, str) and score.strip():
                out["score"] = score.strip()[:20]
            for name in ("scoreCount", "commentCount"):
                value = stats.get(name)
                if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                    out[name] = value
            creators = results.get("creators") or {}
            cast = creators.get("cast")
            if isinstance(cast, list) and cast:
                out["cast"] = cast
                actors = [entry.get("name") for entry in cast
                          if isinstance(entry, dict) and isinstance(entry.get("name"), str)]
                if actors:
                    out["actors"] = actors[:20]
            producer = creators.get("producer")
            if isinstance(producer, str) and producer.strip():
                out["producer"] = producer.strip()[:120]
            return out

        return self.cache.get(("detail-enrichment", sid), 600, load,
                              cacheable=lambda value: bool(value))

    def next_season(self, series_id, refresh=False):
        return self.seasons.resolve(identifier(series_id), refresh=refresh)

    def season_overview(self, series_id, refresh=False, summary_only=False):
        return self.seasons.overview(identifier(series_id), refresh=refresh, summary_only=bool(summary_only))

    def season_summaries(self, ids):
        if not isinstance(ids, list) or not 1 <= len(ids) <= 20:
            raise ProviderError("INPUT_INVALID", "单批季数查询限 1 至 20 部", 400)
        return self.seasons.summaries([identifier(value) for value in ids])

    def comments(self, series_id, episode, cursor=0):
        sid = identifier(series_id)
        if (not 1 <= number(episode) <= 100000 or isinstance(cursor, bool)
                or not isinstance(cursor, (str, int)) or not 1 <= len(str(cursor)) <= 4096
                or any(ord(char) < 32 for char in str(cursor))
                or (str(cursor).lstrip("-").isdigit() and not 0 <= int(cursor) <= 1000000)):
            raise ProviderError("INPUT_INVALID", "评论页码不正确", 400)
        target = next((row for row in self.detail_core(sid)["episodes"] if row["index"] == int(episode)), None)
        if not target:
            raise ProviderError("EPISODE_NOT_FOUND", "这集不存在", 404)
        credentials = dict(self.account.load_session() or {})
        identity = self.account._session_identity(credentials)
        def read():
            body = {"comment_source": 4, "server_channel": 18, "group_type": 30, "comment_type": 4,
                "sort": 1, "count": 20, "cursor": str(cursor), "business_param": {
                    "book_id": sid, "item_id": target["vid"], "need_count": True, "req_type": 0}}
            # The shared transport signs the exact body bytes and carries this session.
            data = self.account._json(self.account._call("POST",
                f"/novel/commentapi/comment/list/{target['vid']}/v1/", body=body, session=credentials))
            if self.account._account_changed(credentials):
                raise ProviderError("ACCOUNT_CHANGED", "账号已切换，请重试读取评论", 409)
            if not isinstance(data, dict) or data.get("code") not in (0, "0") or not isinstance(data.get("data"), dict):
                raise ProviderError("COMMENTS_UNAVAILABLE", "评论暂时无法加载，请稍后重试")
            data = data["data"]
            info = data.get("common_list_info")
            if not isinstance(info, dict) or not isinstance(data.get("data_list"), list):
                raise ProviderError("COMMENTS_UNAVAILABLE", "评论暂时无法加载，请稍后重试")
            next_cursor = info.get("cursor", 0)
            has_more = bool(info.get("has_more"))
            if (isinstance(next_cursor, bool) or not isinstance(next_cursor, (str, int))
                    or not 1 <= len(str(next_cursor)) <= 4096
                    or any(ord(char) < 32 for char in str(next_cursor))
                    or (has_more and str(next_cursor) in ("0", str(cursor)))):
                raise ProviderError("COMMENTS_UNAVAILABLE", "评论暂时无法加载，请稍后重试")
            items = []
            for item in data.get("data_list") or []:
                comment = item.get("comment") or {}
                common = comment.get("common") or {}
                user = (common.get("user_info") or {}).get("base_info") or {}
                stamp = number(common.get("create_timestamp"))
                items.append({"id": str(comment.get("comment_id") or ""),
                    "text": str((common.get("content") or {}).get("text") or ""),
                    "nickname": str(user.get("user_name") or "匿名"), "avatar": str(user.get("user_avatar") or ""),
                    "likes": number((comment.get("stat") or {}).get("digg_count")),
                    "time": datetime.fromtimestamp(stamp, timezone.utc).isoformat() if stamp else ""})
            return {"items": items, "total": number(info.get("total")), "cursor": next_cursor,
                    "hasMore": has_more}
        return self.cache.get(("comments", identity, sid, int(episode), str(cursor)), 30, lambda: self._read("读取评论", read))

    def danmaku(self, series_id, episode, position=0, duration=0, refresh=False):
        sid = identifier(series_id)
        if isinstance(episode, bool) or not isinstance(episode, int) or not 1 <= episode <= 100000:
            raise ProviderError("INPUT_INVALID", "弹幕集数不正确", 400)
        try:
            danmaku_contract.milliseconds(position)
            danmaku_contract.milliseconds(duration)
        except ValueError:
            raise ProviderError("INPUT_INVALID", "弹幕播放位置不正确", 400) from None
        detail = self.detail_core(sid)
        target = next((row for row in detail["episodes"] if row["index"] == episode), None)
        if not target:
            raise ProviderError("EPISODE_NOT_FOUND", "这集不存在", 404)
        full_duration = duration or target.get("duration") or 0
        credentials = dict(self.account.load_session() or {})
        identity = self.account._session_identity(credentials)
        key = ("danmaku", identity, sid, episode, int(position // 30), full_duration)
        def read():
            request = danmaku_contract.list_request(sid, target["vid"], position, full_duration)
            response = self.account._json(self.account._call("POST",
                f"/novel/commentapi/comment/list/{target['vid']}/v1/", body=request, session=credentials))
            if self.account._account_changed(credentials):
                raise ProviderError("ACCOUNT_CHANGED", "账号已切换，请重试读取弹幕", 409)
            try:
                return danmaku_contract.page(response, sid, target["vid"], position, full_duration)
            except ValueError:
                raise ProviderError("DANMAKU_UNAVAILABLE", "手机弹幕暂时无法加载，请稍后重试") from None
        if refresh: self.cache.invalidate(key)
        return self.cache.get(key, 60, lambda: self._read("读取手机弹幕", read))

    def session(self, credentials=None):
        value = self.account.public_session() if credentials is None else self.account.public_session(credentials)
        public = {"loggedIn": bool(value.get("loggedIn")), "uid": str(value.get("uid") or ""),
                  "nickname": str(value.get("userName") or ""), "avatar": "", "mobile": str(value.get("mobile") or "")}
        if (value.get("loggedIn") is False and value.get("deviceReady") is False
                and getattr(self.account, "identity_runtime_available", None) is False):
            public["deviceInitializationPaused"] = True
        return public

    def _commit_qr_session(self, candidate, origin_identity):
        with self._write_lock:
            if origin_identity != self.account._session_identity(self.account.load_session() or {}):
                raise ProviderError("ACCOUNT_CHANGED", "账号已切换，已取消之前的扫码登录", 409)
            if not candidate.get("uid") or not (candidate.get("cookie") or candidate.get("token")):
                raise QrLoginError("QR_MOBILE_SESSION_UNAVAILABLE", "扫码账号暂时无法连接手机数据，请重试")
            self.account.save_session(candidate)
            self.account.clear_mfa()
            self.cache.clear()
            self.seasons.clear()
            self._reset_playback_preferences()
            self._last_progress.clear()
            return self.session()

    def _require_login(self, credentials=None):
        session = self.session(credentials)
        if not session["loggedIn"]:
            raise ProviderError("LOGIN_REQUIRED", "请先登录红果账号", 401)
        return session

    def _expect_uid(self, expected_uid, credentials=None):
        session = self._require_login(credentials)
        if not isinstance(expected_uid, str) or not expected_uid or session["uid"] != expected_uid:
            raise ProviderError("ACCOUNT_CHANGED", "账号已切换，已取消旧账号的操作", 409)
        return session

    def import_session(self, payload):
        """Private migration boundary, called by Electron main; no cloud writes."""
        if not isinstance(payload, dict):
            raise ProviderError("INPUT_INVALID", "登录态格式不正确", 400)
        allowed = {"uid": ACCOUNT_UID_MAX_LENGTH, "token": 8192, "cookie": 16384, "user_name": 200,
                   "mobile": 20, "avatar": 2000, "saved_at": 32}
        session = {}
        for key, limit in allowed.items():
            value = payload.get(key)
            if value is None:
                continue
            if not isinstance(value, (str, int, float)) or len(str(value)) > limit or any(ord(char) < 32 for char in str(value)):
                raise ProviderError("INPUT_INVALID", "登录态格式不正确", 400)
            session[key] = value
        uid = session.get("uid")
        if (not isinstance(uid, str) or not re.fullmatch(r"[A-Za-z0-9#_+./=-]+", uid)
                or not any(isinstance(session.get(key), str) and session[key].strip() for key in ("token", "cookie"))):
            raise ProviderError("INPUT_INVALID", "旧版本没有可迁移的有效登录态", 400)
        with self._write_lock:
            current = self.account.load_session() or {}
            if (isinstance(current.get("uid"), str) and current["uid"]
                    and any(isinstance(current.get(key), str) and current[key].strip() for key in ("token", "cookie"))):
                if current["uid"] != uid:
                    raise ProviderError("ACCOUNT_CHANGED", "新客户端已有登录账号，未覆盖现有登录态", 409)
                # A repeated migration cannot replace an existing valid session.
                return self.session()
            self.account.save_session(session)
            self.cache.clear()
            self._reset_playback_preferences()
            self._last_progress.clear()
        return self.session()

    def _login_failure_hint(self, result, fallback):
        # Keep upstream messages private. Only the locally detected device
        # failure can replace the generic login error with a local hint.
        if result.get('error_code') == 'device':
            if getattr(self.account, 'identity_runtime_available', None) is False:
                return self.account.DEVICE_RUNTIME_HINT
            return self.account.DEVICE_HINT
        return fallback

    def send_code(self, mobile):
        if not re.fullmatch(r"1[3-9][0-9]{9}", str(mobile)):
            raise ProviderError("INPUT_INVALID", "手机号格式不正确", 400)
        result = self._read("发送验证码", lambda: self.account.send_code(mobile))
        if not result.get("ok"):
            hint = self._login_failure_hint(result, "验证码暂时无法发送，请稍后重试")
            raise ProviderError("SMS_SEND_FAILED", hint, 400)
        return {"sent": True, "retryAfter": number(result.get("retryTime"), 60)}

    def _mfa_public(self, context):
        directions = []
        for way in context.get("verifyWays") or []:
            if not isinstance(way, dict) or way.get("way") != "mobile_up_sms_verify":
                continue
            recipient, text = str(way.get("channelMobile") or ""), str(way.get("smsContent") or "")
            if re.fullmatch(r"\+?[0-9]{3,24}", recipient) and 1 <= len(text) <= 256 and not any(ord(char) < 32 for char in text):
                directions.append({"recipient": recipient, "text": text})
        return {"mfaRequired": True, "challengeId": str(context.get("_challenge_id") or ""),
                "mobile": self.account.mask_mobile(context.get("_login_mobile", "")),
                "requiresManualSms": True, "directions": directions,
                "message": "使用登录手机号的系统短信应用发送以下文字，然后在电脑完成验证。无需安装红果手机应用。"}

    def _mfa_context_for(self, mobile, challenge_id=""):
        context = self.account.load_mfa() or {}
        if not context or not context.get("_challenge_id") or time.time() - number(context.get("at")) >= 900:
            raise ProviderError("MFA_EXPIRED", "安全验证已过期，请返回重新登录", 409)
        if (context.get("_login_mobile") != mobile or
                (challenge_id and context.get("_challenge_id") != challenge_id) or
                context.get("_origin_identity") != self.account._session_identity(self.account.load_session() or {})):
            raise ProviderError("ACCOUNT_CHANGED", "登录账号或验证步骤已改变，请重新登录", 409)
        return context

    def mfa_send(self, mobile, code="", challenge_id=""):
        """Expose the carrier SMS instruction on an explicit click; never fake SIM sending."""
        if not re.fullmatch(r"1[3-9][0-9]{9}", str(mobile)):
            raise ProviderError("INPUT_INVALID", "手机号格式不正确", 400)
        with self._write_lock:
            context = self._mfa_context_for(mobile, challenge_id)
            challenge = self._mfa_public(context)
            if not challenge["directions"]:
                raise ProviderError("MFA_UNSUPPORTED", "服务端未提供可用的短信安全验证指引，请返回重新登录", 409)
            return {"sent": False, "retryAfter": 0, **challenge}

    def mfa_verify(self, mobile, code, challenge_id=""):
        if not re.fullmatch(r"1[3-9][0-9]{9}", str(mobile)) or not re.fullmatch(r"[0-9]{4,8}", str(code)):
            raise ProviderError("INPUT_INVALID", "手机号或原短信验证码格式不正确", 400)
        with self._write_lock:
            context = self._mfa_context_for(mobile, challenge_id)
            result = self._read("完成短信安全验证", lambda: self.account.verify_mfa(mobile, code))
            if result.get("ok"):
                self.cache.clear()
                self._reset_playback_preferences()
                self._last_progress.clear()
                return self.session()
            if context.get("_origin_identity") != self.account._session_identity(self.account.load_session() or {}):
                raise ProviderError("ACCOUNT_CHANGED", "登录账号已改变，请重新登录", 409)
            if result.get("pending"):
                current = self.account.load_mfa() or context
                current.update(_login_mobile=mobile, _origin_identity=context["_origin_identity"],
                               _challenge_id=context["_challenge_id"])
                self.account.save_mfa(current)
                return {**self._mfa_public(current), "pending": True,
                        "message": "尚未确认收到验证短信，请确认已发送并稍后再试"}
            raise ProviderError("MFA_FAILED", "安全验证未通过，请检查原验证码或返回重新登录", 400)

    def login(self, mobile, code):
        if not re.fullmatch(r"1[3-9][0-9]{9}", str(mobile)) or not re.fullmatch(r"[0-9]{4,8}", str(code)):
            raise ProviderError("INPUT_INVALID", "手机号或验证码格式不正确", 400)
        with self._write_lock:
            origin_identity = self.account._session_identity(self.account.load_session() or {})
            result = self._read("登录账号", lambda: self.account.sms_login(mobile, code))
            if result.get("mfaRequired"):
                if origin_identity != self.account._session_identity(self.account.load_session() or {}):
                    raise ProviderError("ACCOUNT_CHANGED", "登录账号已改变，请重新登录", 409)
                context = self.account.load_mfa() or result.get("mfa") or {}
                context.update(_login_mobile=mobile, _origin_identity=origin_identity, _challenge_id=secrets.token_hex(16))
                self.account.save_mfa(context)
                return self._mfa_public(context)
            if not result.get("ok"):
                hint = self._login_failure_hint(result, "登录未成功，请检查验证码是否正确或已过期")
                raise ProviderError("LOGIN_FAILED", hint, 400)
            self.cache.clear()
            self._reset_playback_preferences()
            self._last_progress.clear()
        return self.session()

    def logout(self):
        with self._write_lock:
            self.account.clear_session()
            self.cache.clear()
            self._reset_playback_preferences()
            self._last_progress.clear()
        return self.session()

    def _history_cursor(self, state):
        encoded = base64.urlsafe_b64encode(json.dumps(state, separators=(",", ":")).encode()).decode().rstrip("=")
        digest = hmac.new(self._history_cursor_key, encoded.encode(), hashlib.sha256).hexdigest()
        return encoded + "." + digest

    def _history_state(self, cursor, uid, identity):
        initial = {"v": 1, "uid": uid, "identity": identity, "offset": 0, "previous": "", "page": 0}
        if not cursor:
            return initial
        try:
            if not isinstance(cursor, str) or len(cursor) > 2048:
                raise ValueError()
            encoded, digest = cursor.rsplit(".", 1)
            expected = hmac.new(self._history_cursor_key, encoded.encode(), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(digest, expected):
                raise ValueError()
            state = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))
            if (state.get("v") != 1 or not isinstance(state.get("offset"), int)
                    or not 0 <= state["offset"] <= 1000000 or not isinstance(state.get("page"), int)
                    or not 0 <= state["page"] <= 100 or not re.fullmatch("[a-f0-9]{64}", state.get("previous", ""))):
                raise ValueError()
            if state.get("uid") != uid or state.get("identity") != identity:
                raise ProviderError("ACCOUNT_CHANGED", "账号已切换，请重新同步历史", 409)
            return state
        except ProviderError:
            raise
        except (ValueError, TypeError, AttributeError, KeyError):
            raise ProviderError("HISTORY_CURSOR_INVALID", "历史同步位置已失效，请重新同步", 400) from None

    def history(self, cursor="", limit=100, refresh=False, expected_uid=None):
        """Read one real server page, retaining every returned row and original times."""
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ProviderError("INPUT_INVALID", "历史页大小不正确", 400)
        credentials = dict(self.account.load_session() or {})
        session = self._expect_uid(expected_uid, credentials) if expected_uid is not None else self._require_login(credentials)
        identity = self.account._session_identity(credentials)
        state = self._history_state(cursor, session["uid"], identity)
        key = ("history-page", session["uid"], identity, state["offset"], limit)
        if refresh:
            self.cache.invalidate(key)
        def read():
            response = self.account.remote_history_page(offset=state["offset"], limit=limit, session=credentials)
            if (response.get("accountChanged") or self.account._account_changed(credentials)
                    or self.session()["uid"] != session["uid"]):
                raise ProviderError("ACCOUNT_CHANGED", "账号已切换，请重新同步", 409)
            if not response.get("ok"):
                raise ProviderError("HISTORY_UNAVAILABLE", "云端历史暂时无法读取，请稍后继续同步")
            return response
        try:
            response = self.cache.get(key, 15, lambda: self._read("读取历史", read))
        except ProviderError as error:
            if not cursor or error.code == "ACCOUNT_CHANGED":
                raise
            return {"items": [], "total": 0, "hasMore": True, "nextCursor": cursor,
                    "complete": False, "warning": "这页历史暂时未同步，已保留现有记录，可稍后继续"}
        if self.account._account_changed(credentials) or self.session()["uid"] != session["uid"]:
            raise ProviderError("ACCOUNT_CHANGED", "账号已切换，请重新同步", 409)
        raw = response.get("items") or []
        if not isinstance(raw, list):
            raise ProviderError("HISTORY_UNAVAILABLE", "云端历史格式暂时不可用")
        fingerprint = str(response.get("fingerprint") or hashlib.sha256(json.dumps(raw, sort_keys=True).encode()).hexdigest())
        if state["previous"] and fingerprint == state["previous"]:
            return {"items": [], "total": number(response.get("total")), "hasMore": False,
                    "nextCursor": None, "complete": False,
                    "warning": "服务端重复返回上一页，已保留当前历史，请稍后重新同步"}
        items = {}
        for row in raw:
            if not isinstance(row, dict):
                continue
            sid = row.get("book_id_str") or row.get("book_id") or row.get("seriesId")
            try:
                series = normalize_series({**row, "id": sid, "episodeCount": row.get("episode_cnt") or row.get("total")})
            except (ProviderError, TypeError, ValueError):
                continue
            try:
                stamp = max(0, float(row.get("read_timestamp_ms") if "read_timestamp_ms" in row else row.get("updatedAt") or 0))
                if not math.isfinite(stamp):
                    stamp = 0
                if "read_timestamp_ms" in row or stamp > 1e12:
                    stamp /= 1000
            except (TypeError, ValueError, OverflowError):
                stamp = 0
            item = {"series": series,
                    "episode": number(row.get("vid_index") or row.get("chapter_index") or row.get("episode"), 1),
                    "position": mobile_position_seconds(row.get("current_play_position") or row.get("position") or 0),
                    # Mobile `duration` may describe the entire series, not this episode.
                    "duration": 0, "watchedAt": stamp, "uid": session["uid"]}
            previous = items.get(series["id"])
            if previous is None or item["watchedAt"] > previous["watchedAt"]:
                items[series["id"]] = item
        has_more = bool(raw) and bool(response.get("hasMore"))
        warning = ""
        if has_more and state["page"] >= 100:
            has_more = False
            warning = "本轮历史同步请求较多，已保留所有已收到记录，可稍后重新同步"
        next_cursor = self._history_cursor({**state, "offset": number(response.get("nextOffset"), state["offset"] + len(raw)),
                    "previous": fingerprint, "page": state["page"] + 1}) if has_more else None
        return {"items": sorted(items.values(), key=lambda item: item["watchedAt"], reverse=True),
                "total": number(response.get("total")), "hasMore": has_more, "nextCursor": next_cursor,
                "complete": not has_more and not warning, **({"warning": warning} if warning else {})}

    def favorites(self, expected_uid=None):
        credentials = dict(self.account.load_session() or {})
        session = self._expect_uid(expected_uid, credentials) if expected_uid is not None else self._require_login(credentials)
        identity = self.account._session_identity(credentials)

        def ensure_current():
            if self.account._account_changed(credentials) or self.session()["uid"] != session["uid"]:
                raise ProviderError("ACCOUNT_CHANGED", "账号已切换，请重新同步", 409)

        def read():
            response = self.account.remote_favorites(session=credentials)
            ensure_current()
            if not response.get("ok"):
                raise ProviderError("FAVORITES_UNAVAILABLE", "云端收藏暂时无法读取，请稍后重试")
            return self._list(response.get("items"))

        items = self.cache.get(("favorites", session["uid"], identity), 15, lambda: self._read("读取收藏", read))
        ensure_current()
        return {"items": items}

    def _remote_playback_progress(self, sid, session):
        """Read fresh resume data for one series; this POST is a read-only RPC."""
        response = self.account._json(self.account._call(
            "POST", "/reading/bookapi/read_progress/get/v", body={"book_ids": {"2": [int(sid)]}}, session=session))
        if not isinstance(response, dict) or response.get("code") not in (0, "0"):
            raise ProviderError("CLOUD_READ_FAILED", "暂时读不到云端续播进度，已保留待同步记录")
        rows = response.get("video_data")
        if not isinstance(rows, list):
            raise ProviderError("CLOUD_READ_FAILED", "云端续播进度格式暂时不可用，已保留待同步记录")
        matches = []
        for row in rows:
            if not isinstance(row, dict) or str(row.get("series_id") or "") != sid:
                continue
            stamp, position, episode = row.get("last_watch_time"), row.get("current_play_time"), row.get("vid_index")
            if (any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
                    or value < 0 for value in (stamp, position, episode))
                    or not 1 <= episode <= 100000 or int(episode) != episode or position > 86400000
                    or not re.fullmatch(r"[0-9]{8,24}", str(row.get("vid") or ""))):
                raise ProviderError("CLOUD_READ_FAILED", "云端续播进度格式暂时不可用，已保留待同步记录")
            matches.append({"episode": int(episode), "vid": str(row["vid"]), "position": position,
                            "updatedAt": stamp})
        if rows and not matches:
            raise ProviderError("CLOUD_READ_FAILED", "云端未返回目标剧的续播进度，已保留待同步记录")
        return max(matches, key=lambda row: row["updatedAt"], default={"episode": 0, "vid": "", "position": 0, "updatedAt": 0})

    @staticmethod
    def _replay_superseded(cloud, item, stamp_ms):
        # Millisecond rounding of the same partially completed action must not
        # prevent repairing its second store. Episode size is not recency.
        delta = stamp_ms - item["read_timestamp_ms"]
        if delta > 1:
            return True
        if delta < -1:
            return False
        episode = number(cloud.get("episode"))
        if episode and episode != item["vid_index"]:
            return True
        vid = cloud.get("vid")
        if vid and str(vid) != str(item["vid"]):
            return True
        position = cloud.get("position") or 0
        if isinstance(position, bool) or not isinstance(position, (int, float)) or not math.isfinite(position) or position < 0:
            raise ProviderError("CLOUD_READ_FAILED", "云端进度格式暂时不可用，已保留待同步记录")
        return episode == item["vid_index"] and position > item["current_play_position"] + 1

    def progress(self, payload):
        """Only a direct playback action may write cloud progress. No guard or bulk push."""
        if not isinstance(payload, dict) or not isinstance(payload.get("series"), dict):
            raise ProviderError("INPUT_INVALID", "播放进度格式不正确", 400)
        for key in ("episode", "position", "duration", "watchedAt"):
            value = payload.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))
                                      or not math.isfinite(value) or value < 0):
                raise ProviderError("INPUT_INVALID", "播放进度格式不正确", 400)
        expected = self._expect_uid(payload.get("expectedUid"))
        series = payload.get("series") or {}
        sid = identifier(series.get("id"))
        episode = number(payload.get("episode"))
        position, duration = float(payload.get("position") or 0), float(payload.get("duration") or 0)
        intent = payload.get("intent", "active")
        watched_at = epoch_seconds(payload.get("watchedAt"))
        if not 1 <= episode <= 100000 or intent not in {"active", "replay", "backfill"} or watched_at > time.time() + 60:
            raise ProviderError("INPUT_INVALID", "播放进度格式不正确", 400)
        if position > 86400 or duration > 86400:
            raise ProviderError("INPUT_INVALID", "播放进度超出有效范围", 400)
        if intent == "backfill":
            return {"synced": False, "skipped": True, "reason": "历史同步只读取云端，不自动改写云端进度"}
        with self._write_lock:
            self._expect_uid(expected["uid"])
            session = dict(self.account.load_session() or {})
            uid = self.account._session_identity(session)
            previous = self._last_progress.get((uid, sid))
            if previous and previous[0] == (episode, position) and time.monotonic() - previous[1] < 15:
                return {"synced": True, "skipped": True}
            if time.monotonic() < self._cooldown_until:
                raise ProviderError("SYNC_COOLDOWN", "云端同步正在冷却，请稍后重试", 429)
            if self.account._account_changed(session):
                raise ProviderError("ACCOUNT_CHANGED", "账号已切换，已取消旧账号的同步", 409)
            detail = self.detail_core(sid)
            target = next((row for row in detail["episodes"] if row["index"] == episode), None)
            if not target:
                raise ProviderError("EPISODE_NOT_FOUND", "这集不存在", 404)
            item = build_progress_item(series, episode, target["vid"], position, duration, watched_at,
                                       detail["series"].get("totalEpisodes") or len(detail["episodes"]))
            if intent == "replay":
                if not payload.get("watchedAt"):
                    raise ProviderError("INPUT_INVALID", "旧进度缺少观看时间，已取消重试", 400)
                # One fresh snapshot serves all retries in this short batch.
                self.cache.get(("replay-cloud", expected["uid"]), 5,
                               lambda: self._read("核对云端进度", lambda: self.account._history_all_cached(force=True)))
                cloud = self._read("核对云端进度", lambda: self.account.remote_progress(sid))
                if not isinstance(cloud, dict) or not cloud.get("ok"):
                    raise ProviderError("CLOUD_READ_FAILED", "暂时读不到云端进度，已跳过旧进度重试")
                self._expect_uid(expected["uid"])
                if self.account._account_changed(session):
                    raise ProviderError("ACCOUNT_CHANGED", "账号已切换，已取消旧账号的同步", 409)
                try:
                    cloud_stamp_ms = round(epoch_seconds(cloud.get("updatedAt") or 0) * 1000)
                except ValueError:
                    raise ProviderError("CLOUD_READ_FAILED", "云端进度时间暂时不可用，已保留待同步记录") from None
                if self._replay_superseded(cloud, item, cloud_stamp_ms):
                    return {"synced": True, "skipped": True, "reason": "云端进度已更新，已忽略旧进度重试"}
                playback = self._read("核对云端续播进度", lambda: self._remote_playback_progress(sid, session))
                self._expect_uid(expected["uid"])
                if self.account._account_changed(session):
                    raise ProviderError("ACCOUNT_CHANGED", "账号已切换，已取消旧账号的同步", 409)
                if self._replay_superseded(playback, item, playback["updatedAt"]):
                    return {"synced": True, "skipped": True, "reason": "云端续播进度已更新，已忽略旧进度重试"}

            def write(label, endpoint, body):
                self._expect_uid(expected["uid"])
                if self.account._account_changed(session):
                    raise ProviderError("ACCOUNT_CHANGED", "账号已切换，已取消旧账号的同步", 409)
                result = self._read(label, lambda: self.account._json(self.account._call(
                    "POST", endpoint, body=body, session=session)))
                if not isinstance(result, dict) or result.get("code") not in (0, "0"):
                    if isinstance(result, dict) and result.get("code") in (100, "100"):
                        self._cooldown_until = time.monotonic() + 90
                        raise ProviderError("SYNC_COOLDOWN", "云端同步正在冷却，请稍后重试", 429)
                    raise ProviderError("SYNC_FAILED", "播放进度尚未完全同步，已保留待同步记录")
                data = result.get("data")
                if isinstance(data, dict) and data.get("update_fail_datas"):
                    raise ProviderError("SYNC_FAILED", "这次播放进度没有保存成功，已保留待同步记录")

            write("同步观看历史", "/reading/bookapi/read_history/update/v", {"update_datas": [item]})
            write("同步续播进度", "/reading/bookapi/read_progress/upload/v",
                  {"books": [build_playback_progress_item(item)], "write_mode": 1})
            self._expect_uid(expected["uid"])
            if self.account._account_changed(session):
                raise ProviderError("ACCOUNT_CHANGED", "账号已切换，已取消旧账号的同步", 409)
            self._last_progress[(uid, sid)] = ((episode, position), time.monotonic())
            self.cache.clear()
            return {"synced": True, "episode": episode}

    def favorite(self, series_id, favorite, expected_uid=None):
        self._expect_uid(expected_uid)
        sid = identifier(series_id)
        with self._write_lock:
            self._expect_uid(expected_uid)
            def read():
                self._expect_uid(expected_uid)
                result = self.account.remote_favorites()
                self._expect_uid(expected_uid)
                return result
            def write(sid, value):
                self._expect_uid(expected_uid)
                result = self.account.set_favorite(sid, value)
                self._expect_uid(expected_uid)
                return result
            def reconcile():
                try:
                    return reconcile_favorite(sid, bool(favorite), read, write)
                except ValueError as error:
                    raise ProviderError("FAVORITE_FAILED", str(error)) from None
            result = self._read("同步收藏", reconcile)
            self.cache.clear()
        return {"synced": True, "favorite": bool(favorite)}

    def _cancel(self, cancelled):
        if self._closed.is_set() or (cancelled and cancelled()):
            raise ProviderError("MEDIA_CANCELLED", "播放准备已取消", 409)

    @staticmethod
    def _media_url(value):
        if not isinstance(value, str):
            return None
        if not value.startswith("https://"):
            try:
                value = base64.b64decode(value).decode()
            except Exception:
                return None
        parsed = urlsplit(value)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            return None
        try:
            if not ipaddress.ip_address(parsed.hostname).is_global:
                return None
        except ValueError:
            pass
        if parsed.hostname in {"localhost", "localhost.localdomain"}:
            return None
        return value

    def _compatible_tracks(self, vid, tracks, cancelled):
        def compatible(rows):
            return [track for track in rows if isinstance(track, dict)
                    and str((track.get("video_meta") or {}).get("codec_type") or "hevc").lower() in CODECS]

        supported = compatible(tracks)
        if supported:
            return supported
        endpoint = None
        for track in tracks:
            value = track.get("_hq_fallback_api") if isinstance(track, dict) else None
            if isinstance(value, dict):
                value = value.get("fallback_api")
            try:
                value = self._media_url(value)
                parsed = urlsplit(value) if value else None
            except ValueError:
                continue
            if parsed and (parsed.hostname == "snssdk.com" or parsed.hostname.endswith(".snssdk.com")
                           or parsed.hostname == "bytedance.com" or parsed.hostname.endswith(".bytedance.com")):
                # The model pins ByteVC2 file IDs. Request the official HEVC
                # rendition while retaining its authorization and other flags.
                query = [(key, val) for key, val in parse_qsl(parsed.query, keep_blank_values=True)
                         if key not in {"force_fids", "codec_type"}]
                query.append(("codec_type", "1"))
                endpoint = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, urlencode(query), ""))
                break
        if not endpoint:
            return []

        def read():
            self._cancel(cancelled)
            with self.sdk.http_request("GET", endpoint, timeout=(10, 15), allow_redirects=False,
                                       headers={"Accept": "application/json"}) as response:
                response.raise_for_status()
                if response.status_code != 200 or len(response.content) > 1024 * 1024:
                    raise ValueError("Invalid compatible playback response")
                payload = response.json()
            self._cancel(cancelled)
            if not isinstance(payload, dict) or payload.get("code") != 0:
                raise ValueError("Invalid compatible playback model")
            info = payload.get("video_info")
            if not isinstance(info, dict) or info.get("code") != 0 or not isinstance(info.get("data"), dict):
                raise ValueError("Invalid compatible playback model")
            model = info["data"]
            rows = model.get("video_list")
            if isinstance(rows, dict):
                rows = list(rows.values())
            if not isinstance(rows, list) or len(rows) > 32:
                raise ValueError("Invalid compatible playback tracks")
            normalized = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                meta = row.get("video_meta")
                encryption = row.get("encrypt_info")
                if meta is not None and not isinstance(meta, dict) or encryption is not None and not isinstance(encryption, dict):
                    continue
                track = {**row, "video_meta": {**{key: row[key] for key in ("definition", "codec_type", "size") if key in row}, **(meta or {})},
                         "encrypt_info": {**{key: row[key] for key in ("encrypt", "spade_a") if key in row}, **(encryption or {})}}
                for field in ("main_url", "backup_url_1", "backup_url", "backup_url_2", "backup_url_3"):
                    value = row.get(field)
                    try:
                        track[field] = self._media_url(value)
                        if not track[field] and model.get("key_seed") and value:
                            track[field] = self._media_url(decode_playback_url(value, model["key_seed"]))
                    except ValueError:
                        track[field] = None
                if any(track[field] for field in ("main_url", "backup_url_1", "backup_url", "backup_url_2", "backup_url_3")):
                    normalized.append(track)
            supported = compatible(normalized)
            if not supported:
                raise ProviderError("MEDIA_CODEC_UNSUPPORTED", "上游暂时没有兼容的播放画质，请稍后重试")
            return supported

        return self.cache.get(("compatible-tracks", vid), 600, lambda: self._read("取得兼容播放地址", read))

    def _web_playback_tracks(self, vid, series_id, episode, quality, cancelled):
        reader = getattr(self.web_search, "playback_tracks", None)
        if not callable(reader):
            raise ProviderError("MEDIA_WEB_UNAVAILABLE", "官网播放线路暂时不可用，请重试当前集")
        load = getattr(self.account, "load_session", None)
        identity = getattr(self.account, "_session_identity", None)
        credentials = dict(load() or {}) if callable(load) else {}
        def fingerprint(session):
            if callable(identity):
                return identity(session)
            return hashlib.sha256(json.dumps([session.get(key, "") for key in ("uid", "cookie", "token")]).encode()).digest()
        original = fingerprint(credentials)
        website_credentials = SessionVault(self.data_dir / 'web-session.dpapi').load()
        if website_credentials.get('ownerIdentity') == original:
            credentials.update({key:website_credentials[key] for key in ('cookie','token') if website_credentials.get(key)})
        website_credentials.clear()
        checked_at = [0.0]
        def check(force=False):
            self._cancel(cancelled)
            now = time.monotonic()
            if not force and now - checked_at[0] < .25:
                return
            checked_at[0] = now
            if original != fingerprint(dict(load() or {}) if callable(load) else {}):
                raise ProviderError("ACCOUNT_CHANGED", "账号已切换，请重新播放当前集", 409)
        check(True)
        try:
            tracks = reader(vid, series_id, int(episode), quality, cancelled, session=credentials)
        except Exception as error:
            check(True)
            code = getattr(error, "code", "")
            if code == "MEDIA_CANCELLED":
                raise ProviderError("MEDIA_CANCELLED", "播放准备已取消", 409) from None
            raise ProviderError("MEDIA_WEB_UNAVAILABLE", "官网播放线路暂时不可用，请重试当前集") from None
        finally:
            credentials.clear()
        check(True)
        if not isinstance(tracks, list) or not tracks:
            raise ProviderError("MEDIA_WEB_UNAVAILABLE", "官网播放线路暂时不可用，请重试当前集")
        return tracks, check

    def source(self, series_id, episode, quality="auto", cancelled=None) -> Path:
        sid = identifier(series_id)
        if quality not in QUALITIES:
            raise ProviderError("INPUT_INVALID", "清晰度不正确", 400)
        detail = self.detail_core(sid)
        target = next((row for row in detail["episodes"] if row["index"] == int(episode)), None)
        if not target:
            raise ProviderError("EPISODE_NOT_FOUND", "这集不存在", 404)
        playback_content_type = detail["series"].get("contentType")
        key = f"{target['vid']}_{quality}"
        out = self.source_dir / f"{key}.mp4"
        with self._source_guard:
            while key in self._sources_running:
                self._cancel(cancelled)
                self._source_guard.wait(timeout=.2)
            self._cancel(cancelled)
            if out.is_file() and out.stat().st_size:
                out.touch()
                self._leases[str(out)] = self._leases.get(str(out), 0) + 1
                return out
            self._sources_running.add(key)
        encrypted, raw, partial = (self.source_dir / f"{key}.{suffix}" for suffix in ("encrypted.partial", "raw.partial", "ready.partial"))
        try:
            from vendor.safeguards import AuthExpiredError, RiskControlError

            def resolution(track):
                return number(re.sub(r"\D", "", str((track.get("video_meta") or {}).get("definition") or "")))

            host_snapshot_reader=getattr(self.sdk,'playback_host_snapshot',None)
            host_snapshot=None
            host_snapshot_ready=False
            def mobile_tracks(force):
                nonlocal host_snapshot,host_snapshot_ready
                # Preserve authentication and safety failures before _read maps
                # generic SDK errors to a temporary upstream outage.
                try:
                    if callable(host_snapshot_reader) and not host_snapshot_ready:
                        value=host_snapshot_reader()
                        if not isinstance(value,(tuple,list)) or not value or any(not isinstance(host,str) or not host for host in value):
                            raise ValueError('Invalid playback host snapshot')
                        host_snapshot=tuple(value);host_snapshot_ready=True
                    options={"force":True} if force else {}
                    if host_snapshot_ready:options['host_snapshot']=host_snapshot
                    if playback_content_type not in (None, "", 0, "0", False):
                        options["content_type"] = playback_content_type
                    self._cancel(cancelled)
                    models = self.sdk.get_video_tracks([target["vid"]], **options)
                except AuthExpiredError:
                    raise ProviderError("AUTH_EXPIRED", "手机登录态已失效，请重新登录后播放", 401) from None
                except RiskControlError:
                    raise ProviderError("UPSTREAM_RISK_CONTROL", "手机播放线路触发安全验证，请稍后重试", 429) from None
                tracks = models.get(target["vid"]) if isinstance(models, dict) else None
                if not isinstance(tracks, list) or not tracks:
                    raise ProviderError("MEDIA_SOURCE_EMPTY", "手机暂未返回这集的播放地址，请重试当前集")
                return tracks

            desired = number(re.sub(r"\D", "", quality), 1080)
            downloaded, track, attempts = False, None, 0
            attempted_urls = set()
            website = callable(getattr(self.web_search, "playback_tracks", None))
            mobile_unavailable, last_error = False, None
            retryable_models = {"UPSTREAM_TIMEOUT", "UPSTREAM_UNAVAILABLE", "MEDIA_SOURCE_EMPTY"}
            website_fallback = retryable_models | {"MEDIA_CODEC_UNSUPPORTED"}
            source_check = lambda force=False: self._cancel(cancelled)
            channels = ("mobile", "mobile-refresh", "website") if website else ("mobile", "mobile-refresh")
            prefer_website = website and (time.monotonic() < self._mobile_empty_until
                                          or time.time() < self._prefer_website_until)
            if prefer_website:
                channels = ("website", "mobile", "mobile-refresh")
            downloaded_channel = ""
            skip_mobile_refresh = False
            for channel in channels:
                source_check()
                if channel == "mobile-refresh" and skip_mobile_refresh:
                    continue
                if channel == "website":
                    try:
                        tracks, source_check = self._web_playback_tracks(target["vid"], sid, episode, quality, cancelled)
                    except ProviderError as error:
                        self._cancel(cancelled)
                        if prefer_website and error.code == "MEDIA_WEB_UNAVAILABLE":
                            self._mobile_empty_until = 0.0
                            last_error = error
                            continue
                        # A secondary web-session/route denial cannot explain
                        # why the authenticated mobile model or CDN failed.
                        # Keep the primary safe cause, but never mask account
                        # changes or cancellation with an earlier failure.
                        if error.code == "MEDIA_WEB_UNAVAILABLE" and last_error is not None:
                            raise last_error from None
                        raise
                    budget = 6
                else:
                    if mobile_unavailable:
                        continue
                    model_loaded = False
                    try:
                        if channel == "mobile-refresh":
                            # A signed model can outlive its CDN URLs. Re-read the
                            # model instead of retrying the same cached addresses.
                            self.cache.invalidate(("compatible-tracks", target["vid"]))
                            tracks = self._read("更新播放地址", lambda: mobile_tracks(True))
                        else:
                            tracks = self._read("取得播放地址", lambda: mobile_tracks(False))
                        model_loaded = True
                        tracks = self._compatible_tracks(target["vid"], tracks, cancelled)
                        if not tracks:
                            raise ProviderError("MEDIA_CODEC_UNSUPPORTED", "上游暂时没有兼容的播放画质，请稍后重试")
                    except ProviderError as error:
                        source_check()
                        if error.code not in website_fallback:
                            raise
                        last_error = error
                        if website and getattr(error, "empty_model", False):
                            skip_mobile_refresh = True
                            mobile_unavailable = True
                        if not model_loaded and error.code in retryable_models:
                            # Empty, timed-out and temporarily unavailable models
                            # get one fresh mobile read before website fallback.
                            continue
                        if not website:
                            raise
                        mobile_unavailable = True
                        continue
                    # Leave room for refreshed mobile backups even when there is
                    # no website channel; the total is always at most six tries.
                    budget = min(6, attempts + 2) if website else (3 if channel == "mobile" else 6)
                # Prefer the requested rendition, then lower compatible renditions
                # of this same episode. Every track keeps its own decryption data.
                ordered = sorted(tracks, key=lambda row: (0 if resolution(row) == desired else 1 if resolution(row) <= desired else 2, -resolution(row)))
                for candidate in ordered:
                    urls = [self._media_url(candidate.get(field)) for field in
                            ("main_url", "backup_url_1", "backup_url", "backup_url_2", "backup_url_3")]
                    for url in dict.fromkeys(url for url in urls if url):
                        source_check()
                        if url in attempted_urls or attempts >= budget:
                            continue
                        attempted_urls.add(url); attempts += 1
                        try:
                            encrypted.unlink(missing_ok=True)
                            self.source_downloader.download(url, encrypted, source_check)
                            downloaded, track, downloaded_channel = True, candidate, channel
                            break
                        except ProviderError:
                            raise
                        except Exception:
                            source_check()
                            last_error = ProviderError("MEDIA_DOWNLOAD_FAILED", "播放源连接失败，请重试当前集")
                            encrypted.unlink(missing_ok=True)
                    if downloaded:
                        break
                if downloaded or attempts >= 6:
                    break
            if not downloaded:
                raise last_error or ProviderError("MEDIA_DOWNLOAD_FAILED", "播放源连接失败，请重试当前集")
            if downloaded_channel == "website" and (skip_mobile_refresh or prefer_website):
                now = time.time()
                with self._playback_pref_lock:
                    if self._prefer_website_until <= now:
                        self._mobile_empty_until = time.monotonic() + 180.0
                        self._prefer_website_until = now + 6 * 3600
                        self._playback_preferences["preferWebsiteUntil"] = self._prefer_website_until
                        self._save_playback_preferences()
            elif downloaded_channel in {"mobile", "mobile-refresh"}:
                self._mobile_empty_until = 0.0
                with self._playback_pref_lock:
                    if self._prefer_website_until or "preferWebsiteUntil" in self._playback_preferences:
                        self._prefer_website_until = 0.0
                        self._playback_preferences.pop("preferWebsiteUntil", None)
                        self._save_playback_preferences()
            source_check(True)
            encryption = track.get("encrypt_info") or {}
            if encryption.get("encrypt"):
                from vendor import unwrap_spade, mp4_samples, decrypt
                spade = encryption.get("spade_a")
                keys = [unwrap_spade.spade_to_key(spade, flag) for flag in (0, 1)]
                keys = [key for key in keys if isinstance(key, str) and re.fullmatch(r"[0-9a-f]{32}", key)]
                key_hex, _ = mp4_samples.verify_key_iv(str(encrypted), keys, decrypt.senc_iv8(str(encrypted)))
                if not key_hex:
                    raise ProviderError("MEDIA_DECRYPT_FAILED", "这集播放源暂时无法解码，请更换清晰度后重试")
                stats = decrypt.decrypt_av(str(encrypted), key_hex, str(raw))
                if "vide" not in stats or stats["vide"][0] != stats["vide"][1]:
                    raise ProviderError("MEDIA_DECRYPT_FAILED", "播放源校验失败，请重试当前集")
                self._remux(raw, partial, lambda: (source_check(), False)[1])
            else:
                os.replace(encrypted, partial)
            source_check(True)
            os.replace(partial, out)
            with self._source_guard:
                self._leases[str(out)] = self._leases.get(str(out), 0) + 1
            self._prune_sources()
            return out
        finally:
            try:
                for path in (encrypted, raw, partial):
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        # A temporary file may still be held open by a scanner.
                        # Release the download slot even when cleanup must wait.
                        pass
            finally:
                with self._source_guard:
                    self._sources_running.discard(key)
                    self._source_guard.notify_all()

    def _remux(self, raw, output, cancelled):
        import av
        with av.open(str(raw)) as input_file, av.open(str(output), "w", format="mp4", options={"movflags": "+faststart"}) as output_file:
            streams = {}
            for stream in input_file.streams:
                if stream.type in {"video", "audio"}:
                    target = output_file.add_stream_from_template(stream)
                    if stream.codec_context.name == "hevc":
                        target.codec_context.codec_tag = "hvc1"
                    streams[stream.index] = target
            if not streams:
                raise ProviderError("MEDIA_DECRYPT_FAILED", "这集没有有效的音视频轨道")
            for packet in input_file.demux():
                self._cancel(cancelled)
                if packet.dts is not None and packet.stream.index in streams:
                    packet.stream = streams[packet.stream.index]
                    output_file.mux(packet)

    def release_source(self, path):
        with self._source_guard:
            text = str(path)
            left = self._leases.get(text, 0) - 1
            if left > 0:
                self._leases[text] = left
            else:
                self._leases.pop(text, None)
        self._prune_sources()

    def _prune_sources(self):
        with self._source_guard:
            files = sorted(self.source_dir.glob("*.mp4"), key=lambda path: path.stat().st_mtime)
            total = sum(path.stat().st_size for path in files)
            count = len(files)
            for path in files:
                if total <= 512 * 1024 * 1024 and count <= 8:
                    break
                if str(path) in self._leases:
                    continue
                size = path.stat().st_size
                path.unlink(missing_ok=True)
                total, count = total - size, count - 1

    def close(self):
        self._closed.set()
        identity_worker = getattr(self, 'device_identity_worker', None)
        if identity_worker is not None:
            identity_worker.close()
        self.qr_login.close()
        self.seasons.clear()
        self._mobile_empty_until = 0.0
        self._prefer_website_until = 0.0
        self.catalog_cache.close()
        self.catalog_responses.close()
        self.detail_responses.close()
        self.catalog_state.close()
        with self._source_guard:
            self._source_guard.notify_all()
