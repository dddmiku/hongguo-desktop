"""Bounded persistent caches for public catalog responses and pagination cursors.

Public catalog responses use one hash-named JSON file per key with atomic
replace, LRU eviction and stale-while-revalidate metadata. Cursor state is
stored separately with a hard TTL so persisted first pages can resume paging
after a service restart without persisting any account or credential data.
"""
from __future__ import annotations

from collections import OrderedDict
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import secrets
import threading
import time


_RESPONSE_KEY = re.compile(r"(?:rank|browse|filters|detail):[0-9a-f]{64}")
_FILE = re.compile(r"[0-9a-f]{64}\.json")
_PART = re.compile(r"\.[0-9a-f]{64}\.[0-9a-f]{16}\.part")


def _digest(serialized: str) -> str:
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def response_key(kind: str, *parts) -> str:
    if kind not in ("rank", "browse", "filters", "detail"):
        raise ValueError("Invalid catalog cache family")
    serialized = json.dumps(parts, ensure_ascii=False, separators=(",", ":"), default=str)
    return kind + ":" + _digest(serialized)


def state_key(*parts) -> str:
    serialized = json.dumps(parts, ensure_ascii=False, separators=(",", ":"), default=str)
    return "state:" + _digest(serialized)


def _valid_value(key: str, value) -> bool:
    if not isinstance(value, dict):
        return False
    kind = key.split(":", 1)[0]
    if kind in ("rank", "browse"):
        return isinstance(value.get("items"), list)
    if kind == "filters":
        return isinstance(value.get("rows"), list)
    if kind == "detail":
        return ((value.get("series") is None or isinstance(value.get("series"), dict))
                and isinstance(value.get("episodes"), list))
    return False


class CatalogResponseCache:
    """Disk-backed stale-while-revalidate cache for public catalog payloads."""

    def __init__(self, root, *, capacity=128, max_bytes=32 * 1024 * 1024,
                 max_age=14 * 86400, fresh_age=300, max_entry_bytes=8 * 1024 * 1024,
                 clock=time.time):
        requested = Path(root)
        requested.mkdir(parents=True, exist_ok=True)
        self.root = requested.resolve()
        self.capacity = max(1, int(capacity))
        self.max_bytes = max(1024, int(max_bytes))
        self.max_age = max(1.0, float(max_age))
        self.fresh_age = max(1.0, float(fresh_age))
        self.max_entry_bytes = max(1024, int(max_entry_bytes))
        self.clock = clock
        self._condition = threading.Condition(threading.RLock())
        self._entries = OrderedDict()
        self._bytes = 0
        self._running = set()
        self._errors = {}
        self._retry_at = {}
        self._closed = False
        self._load()

    def _file(self, key: str) -> Path:
        return self.root / (_digest(key) + ".json")

    def _discard_locked(self, key: str):
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._bytes = max(0, self._bytes - entry["size"])
        path = self._file(key)
        try:
            if not path.is_symlink() and path.is_file():
                path.unlink()
        except OSError:
            pass

    def _prune_locked(self):
        while self._entries and (len(self._entries) > self.capacity
                                 or self._bytes > self.max_bytes):
            key, entry = self._entries.popitem(last=False)
            self._bytes = max(0, self._bytes - entry["size"])
            try:
                path = self._file(key)
                if not path.is_symlink() and path.is_file():
                    path.unlink()
            except OSError:
                pass

    def _load(self):
        try:
            candidates = list(self.root.iterdir())
        except OSError:
            return
        found = []
        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            if _PART.fullmatch(path.name):
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            if not _FILE.fullmatch(path.name):
                continue
            try:
                size = path.stat().st_size
                if size <= 0 or size > self.max_entry_bytes:
                    path.unlink()
                    continue
                payload = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict) or payload.get("schema") != 1:
                    raise ValueError()
                key = payload.get("key")
                at = payload.get("at")
                value = payload.get("value")
                if (not isinstance(key, str) or not _RESPONSE_KEY.fullmatch(key)
                        or not _valid_value(key, value) or isinstance(at, bool)
                        or not isinstance(at, (int, float)) or not math.isfinite(float(at))):
                    raise ValueError()
                now = self.clock()
                age = now - float(at)
                if age > self.max_age or age < -300:
                    raise ValueError()
                if self._file(key) != path:
                    raise ValueError()
                found.append((float(at), key, {"at": float(at), "size": size}))
            except (OSError, ValueError, TypeError, AttributeError):
                try:
                    path.unlink()
                except OSError:
                    pass
        with self._condition:
            self._entries.clear()
            self._bytes = 0
            for _, key, entry in sorted(found):
                if key in self._entries:
                    continue
                self._entries[key] = entry
                self._bytes += entry["size"]
            self._prune_locked()

    def _read_locked(self, key: str):
        entry = self._entries.get(key)
        if entry is None:
            return None
        try:
            payload = json.loads(self._file(key).read_text(encoding="utf-8"))
            if (not isinstance(payload, dict) or payload.get("schema") != 1
                    or payload.get("key") != key or not _valid_value(key, payload.get("value"))):
                raise ValueError()
            return payload["value"]
        except (OSError, ValueError, TypeError):
            self._discard_locked(key)
            return None

    def _write_locked(self, key: str, value: dict, at: float) -> bool:
        payload = {"schema": 1, "key": key, "at": at, "value": value}
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if len(raw) > self.max_entry_bytes or len(raw) > self.max_bytes:
            return False
        target = self._file(key)
        part = self.root / ("." + _digest(key) + "." + secrets.token_hex(8) + ".part")
        try:
            with part.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(part, target)
        except OSError:
            try:
                if part.exists() and not part.is_symlink():
                    part.unlink()
            except OSError:
                pass
            return False
        previous = self._entries.pop(key, None)
        if previous is not None:
            self._bytes = max(0, self._bytes - previous["size"])
        self._entries[key] = {"at": at, "size": len(raw)}
        self._bytes += len(raw)
        self._prune_locked()
        return True

    def _view(self, key: str, entry: dict, *, cached: bool, fresh_age: float,
              value: dict | None = None, updating: bool | None = None) -> dict | None:
        if value is None:
            value = self._read_locked(key)
            if value is None:
                return None
        out = copy.deepcopy(value)
        age = max(0.0, self.clock() - entry["at"])
        out["cached"] = bool(cached)
        out["stale"] = bool(cached and age >= fresh_age)
        out["updating"] = (key in self._running) if updating is None else bool(updating)
        out["updatedAt"] = entry["at"]
        warning = self._errors.get(key)
        if warning:
            out["warning"] = warning
        return out

    def _refresh(self, key: str, loader, fresh_age: float, cacheable=None):
        try:
            value = loader()
            if not _valid_value(key, value):
                raise ValueError("empty catalog response")
            if cacheable is not None and not cacheable(value):
                return
            now = self.clock()
            with self._condition:
                if self._closed:
                    return
                if self._write_locked(key, value, now):
                    self._errors.pop(key, None)
                    self._retry_at.pop(key, None)
        except Exception:
            with self._condition:
                self._errors[key] = "片单更新暂时失败，已保留上次内容"
                self._retry_at[key] = time.monotonic() + 10
        finally:
            with self._condition:
                self._running.discard(key)
                self._condition.notify_all()

    def get(self, key: str, loader, *, refresh=False, fresh_age: float | None = None,
            cacheable=None) -> dict:
        if not isinstance(key, str) or not _RESPONSE_KEY.fullmatch(key):
            raise ValueError("Invalid catalog cache key")
        fresh = self.fresh_age if fresh_age is None else max(0.0, float(fresh_age))
        background = False
        with self._condition:
            if self._closed:
                raise RuntimeError("catalog cache closed")
            entry = self._entries.get(key)
            if entry is not None and self.clock() - entry["at"] > self.max_age:
                self._discard_locked(key)
                entry = None
            if entry is not None and not refresh:
                age = max(0.0, self.clock() - entry["at"])
                if age < fresh or key in self._running:
                    view = self._view(key, entry, cached=True, fresh_age=fresh)
                    if view is not None:
                        self._entries.move_to_end(key)
                        return view
                    entry = None
                else:
                    if time.monotonic() >= self._retry_at.get(key, 0):
                        self._running.add(key)
                        background = True
                    view = self._view(key, entry, cached=True, fresh_age=fresh,
                                      updating=background or key in self._running)
                    if view is not None:
                        if background:
                            threading.Thread(target=self._refresh, args=(key, loader, fresh, cacheable),
                                             name="catalog-response-refresh", daemon=True).start()
                        return view
                    entry = None
            if entry is None and background:
                background = False
                self._running.discard(key)
            if key in self._running:
                while key in self._running and not self._closed:
                    self._condition.wait(1)
                if self._closed:
                    raise RuntimeError("catalog cache closed")
                entry = self._entries.get(key)
                if entry is not None:
                    view = self._view(key, entry, cached=True, fresh_age=fresh)
                    if view is not None:
                        return view
                raise RuntimeError("catalog refresh failed")
            self._running.add(key)
        try:
            value = loader()
            if not _valid_value(key, value):
                raise ValueError("empty catalog response")
            if cacheable is not None and not cacheable(value):
                out = copy.deepcopy(value)
                out.update({"cached": False, "stale": False, "updating": False,
                            "updatedAt": self.clock()})
                return out
            now = self.clock()
            with self._condition:
                stored = self._write_locked(key, value, now)
                self._errors.pop(key, None)
                self._retry_at.pop(key, None)
                entry = self._entries.get(key)
            if stored and entry is not None:
                view = self._view(key, entry, cached=False, fresh_age=fresh,
                                  value=value, updating=False)
                if view is not None:
                    return view
            out = copy.deepcopy(value)
            out.update({"cached": False, "stale": False, "updating": False, "updatedAt": now})
            return out
        except Exception:
            with self._condition:
                self._errors[key] = "片单更新暂时失败，已保留上次内容"
                self._retry_at[key] = time.monotonic() + 10
                entry = self._entries.get(key)
                if entry is not None:
                    view = self._view(key, entry, cached=True, fresh_age=fresh, updating=False)
                    if view is not None:
                        return view
            raise
        finally:
            with self._condition:
                self._running.discard(key)
                self._condition.notify_all()

    def invalidate(self, key: str):
        if not isinstance(key, str) or not _RESPONSE_KEY.fullmatch(key):
            return
        with self._condition:
            self._discard_locked(key)

    def close(self):
        with self._condition:
            self._closed = True
            self._condition.notify_all()


class CatalogStateStore:
    """TTL-bound cursor state store persisted across service restarts."""

    def __init__(self, root, *, capacity=512, clock=time.time):
        requested = Path(root)
        requested.mkdir(parents=True, exist_ok=True)
        self.root = requested.resolve()
        self.capacity = max(1, int(capacity))
        self.clock = clock
        self._guard = threading.RLock()
        self._values = {}
        self._load()

    def _path(self, serialized: str) -> Path:
        return self.root / (_digest(serialized) + ".json")

    def _load(self):
        try:
            candidates = list(self.root.iterdir())
        except OSError:
            return
        now = self.clock()
        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            if _PART.fullmatch(path.name):
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            if not _FILE.fullmatch(path.name):
                continue
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(payload, dict) or payload.get("schema") != 1:
                    raise ValueError()
                serialized = payload.get("key")
                expires = payload.get("expires")
                if (not isinstance(serialized, str) or not isinstance(expires, (int, float))
                        or isinstance(expires, bool) or not math.isfinite(float(expires))):
                    raise ValueError()
                if self._path(serialized) != path:
                    raise ValueError()
                if float(expires) <= now:
                    path.unlink()
                    continue
                self._values[serialized] = (float(expires), payload.get("value"))
            except (OSError, ValueError, TypeError, AttributeError):
                try:
                    path.unlink()
                except OSError:
                    pass
        with self._guard:
            if len(self._values) > self.capacity:
                ordered = sorted(self._values.items(), key=lambda item: item[1][0])
                for serialized, _ in ordered[:len(self._values) - self.capacity]:
                    self._values.pop(serialized, None)
                    try:
                        self._path(serialized).unlink()
                    except OSError:
                        pass

    @staticmethod
    def _serialized(key) -> str:
        return json.dumps(key, ensure_ascii=False, separators=(",", ":"), default=str)

    def get(self, key):
        serialized = self._serialized(key)
        with self._guard:
            item = self._values.get(serialized)
            if item is None:
                return None
            expires, value = item
            if expires <= self.clock():
                self._values.pop(serialized, None)
                try:
                    self._path(serialized).unlink()
                except OSError:
                    pass
                return None
            return copy.deepcopy(value)

    def exists(self, key) -> bool:
        return self.get(key) is not None

    def set(self, key, value, ttl):
        ttl = float(ttl)
        if not math.isfinite(ttl) or ttl <= 0:
            return False
        serialized = self._serialized(key)
        expires = self.clock() + ttl
        payload = {"schema": 1, "key": serialized, "expires": expires, "value": value}
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        target = self._path(serialized)
        part = self.root / ("." + _digest(serialized) + "." + secrets.token_hex(8) + ".part")
        try:
            with part.open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(part, target)
        except OSError:
            try:
                if part.exists() and not part.is_symlink():
                    part.unlink()
            except OSError:
                pass
            return False
        with self._guard:
            self._values[serialized] = (expires, copy.deepcopy(value))
            if len(self._values) > self.capacity:
                ordered = sorted(self._values.items(), key=lambda item: item[1][0])
                for old, _ in ordered[:len(self._values) - self.capacity]:
                    self._values.pop(old, None)
                    try:
                        self._path(old).unlink()
                    except OSError:
                        pass
        return True

    def close(self):
        with self._guard:
            self._values.clear()
