"""Bounded cover conversion and disk cache for the desktop renderer.

Only signed public cover URLs from the upstream image CDN are accepted. The
remote response is decoded, bounded, re-encoded as JPEG and stored under a
hash-only local cache. Cache keys use host and path only, so rotating CDN
signature parameters still hit the cached cover. URLs themselves are never
used as filenames, returned in errors or written to logs.
"""
from __future__ import annotations

from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import io
import os
from pathlib import Path
import re
import secrets
import threading
import time
from urllib.parse import urljoin, urlsplit, urlunsplit
import warnings

import requests

import network


MAX_URL_LENGTH = 4096
MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_IMAGE_PIXELS = 16_000_000
MAX_SOURCE_EDGE = 8192
MAX_OUTPUT_EDGE = 800
MAX_REDIRECTS = 2
CACHE_BYTES = 128 * 1024 * 1024
CACHE_ENTRIES = 2048
CACHE_AGE_SECONDS = 30 * 24 * 60 * 60

_ALLOWED_HOST_SUFFIXES = (".fqnovelpic.com", ".byteimg.com")
_REDIRECTS = {301, 302, 303, 307, 308}
_COVER_EXTENSIONS = (".image", ".heic", ".heif", ".jpg", ".jpeg", ".png", ".webp")
_IMAGE_TYPES = {"image/heic", "image/heif", "image/jpeg", "image/jpg",
                "image/png", "image/webp", "image/avif"}
_REQUEST_HEADERS = {
    "Accept": "image/jpeg,image/webp,image/png,image/heic,image/heif,image/*;q=0.5",
    "User-Agent": "hongguo-desktop-cover/1.0",
}
_CACHE_FILE = re.compile(r"[0-9a-f]{64}\.jpg")
_PART_FILE = re.compile(r"\.[0-9a-f]{64}\.[0-9a-f]{16}\.part")
_ASSET_PATH = re.compile(r"^/novel-pic/([0-9a-f]{16,64})(?:~|$)")


class CoverError(Exception):
    def __init__(self, code: str, message: str, status: int = 502):
        self.code = code
        self.message = message
        self.status = int(status)
        super().__init__(message)


def _invalid_url() -> CoverError:
    return CoverError("COVER_URL_INVALID", "封面地址不正确", 400)


def validate_cover_url(value: str) -> str:
    """Validate one initial cover URL or redirect target without resolving DNS."""
    if not isinstance(value, str) or not value or value != value.strip():
        raise _invalid_url()
    if len(value) > MAX_URL_LENGTH:
        raise _invalid_url()
    if any(ord(char) < 0x20 or ord(char) == 0x7F or char.isspace() for char in value):
        raise _invalid_url()
    if "\\" in value:
        raise _invalid_url()
    try:
        parsed = urlsplit(value)
        port = parsed.port
        host = (parsed.hostname or "").lower()
    except ValueError:
        raise _invalid_url() from None
    if (parsed.scheme.lower() != "https" or not host or parsed.username is not None
            or parsed.password is not None or port not in (None, 443)
            or parsed.fragment or not host.isascii() or host.endswith(".")):
        raise _invalid_url()
    matched = next((suffix for suffix in _ALLOWED_HOST_SUFFIXES
                    if host.endswith(suffix) and len(host) > len(suffix)), None)
    if matched is None:
        raise _invalid_url()
    if not parsed.path.lower().endswith(_COVER_EXTENSIONS):
        raise _invalid_url()
    authority = host
    return urlunsplit(("https", authority, parsed.path, parsed.query, ""))


def cover_cache_key(value: str) -> str:
    """Stable identity across signature rotation, CDN hosts and cover formats.

    The same artwork is offered as `.image` on rankings and `.heic`/`.image` on
    browse/discovery, often from different CDN hosts. Asset paths under
    /novel-pic/<id> identify that artwork, so one converted JPEG serves all
    variants. Other allowed paths fall back to host + path.
    """
    normalized = validate_cover_url(value)
    parsed = urlsplit(normalized)
    asset = _ASSET_PATH.match(parsed.path)
    identity = ("asset\n" + asset.group(1)) if asset else ((parsed.hostname or "") + "\n" + parsed.path)
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _header(headers, name: str):
    wanted = name.lower()
    try:
        for key, value in headers.items():
            if str(key).lower() == wanted:
                return value
    except (AttributeError, TypeError):
        return None
    return None


def convert_cover_jpeg(
    data: bytes,
    *,
    max_bytes: int = MAX_RESPONSE_BYTES,
    max_pixels: int = MAX_IMAGE_PIXELS,
    max_source_edge: int = MAX_SOURCE_EDGE,
    max_output_edge: int = MAX_OUTPUT_EDGE,
) -> bytes:
    """Decode with the bundled Pillow/pillow_heif runtime and emit bounded RGB JPEG."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise CoverError("COVER_INVALID_IMAGE", "封面图片无法识别", 502)
    data = bytes(data)
    if not data:
        raise CoverError("COVER_INVALID_IMAGE", "封面图片无法识别", 502)
    if len(data) > max_bytes:
        raise CoverError("COVER_TOO_LARGE", "封面图片过大", 413)
    try:
        from PIL import Image, ImageOps
        import pillow_heif
        pillow_heif.register_heif_opener()
    except Exception:
        raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载", 503) from None
    try:
        output = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                width, height = int(image.width), int(image.height)
                if width <= 0 or height <= 0 or width > max_source_edge or height > max_source_edge:
                    raise CoverError("COVER_INVALID_IMAGE", "封面图片无法识别", 502)
                if width * height > max_pixels:
                    raise CoverError("COVER_INVALID_IMAGE", "封面图片无法识别", 502)
                oriented = ImageOps.exif_transpose(image)
                try:
                    oriented.thumbnail((max_output_edge, max_output_edge), Image.Resampling.LANCZOS)
                    rgb = oriented.convert("RGB")
                    try:
                        rgb.save(output, "JPEG", quality=88, optimize=True)
                    finally:
                        if rgb is not oriented:
                            rgb.close()
                finally:
                    if oriented is not image:
                        oriented.close()
        result = output.getvalue()
        if not result.startswith(b"\xff\xd8") or len(result) > max_bytes:
            raise CoverError("COVER_INVALID_IMAGE", "封面图片无法识别", 502)
        return result
    except CoverError:
        raise
    except Exception:
        # Pillow and its HEIF plugin raise several format-specific exception
        # types, including OSError, ValueError and SyntaxError. Never echo them.
        raise CoverError("COVER_INVALID_IMAGE", "封面图片无法识别", 502) from None


@dataclass
class _Flight:
    event: threading.Event = None  # type: ignore[assignment]
    data: bytes | None = None
    error: CoverError | None = None

    def __post_init__(self):
        self.event = threading.Event()


@dataclass(frozen=True)
class _Entry:
    size: int
    at: float


class CoverManager:
    """Single-flight fetch, JPEG conversion and disk-backed LRU cover cache."""

    def __init__(
        self,
        cache_dir,
        *,
        session_factory=None,
        max_workers: int = 12,
        cache_bytes: int = CACHE_BYTES,
        max_entries: int = CACHE_ENTRIES,
        max_age: float = CACHE_AGE_SECONDS,
        connect_timeout: float = 4.0,
        read_timeout: float = 8.0,
        total_timeout: float = 18.0,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        max_pixels: int = MAX_IMAGE_PIXELS,
        max_source_edge: int = MAX_SOURCE_EDGE,
        max_output_edge: int = MAX_OUTPUT_EDGE,
        max_redirects: int = MAX_REDIRECTS,
        clock=time.time,
    ):
        requested = Path(cache_dir)
        if requested.is_symlink():
            raise ValueError("封面缓存目录不正确")
        self.root = requested.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("封面缓存目录不正确")
        self.session_factory = session_factory
        self.cache_bytes = max(1, int(cache_bytes))
        self.max_entries = max(1, int(max_entries))
        self.max_age = max(0.001, float(max_age))
        self.connect_timeout = max(0.01, float(connect_timeout))
        self.read_timeout = max(0.01, float(read_timeout))
        self.total_timeout = max(0.05, float(total_timeout))
        self.max_response_bytes = max(1, int(max_response_bytes))
        self.max_pixels = max(1, int(max_pixels))
        self.max_source_edge = max(1, int(max_source_edge))
        self.max_output_edge = max(1, int(max_output_edge))
        self.max_redirects = max(0, int(max_redirects))
        self.clock = clock
        self._guard = threading.RLock()
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._bytes = 0
        self._inflight: dict[str, _Flight] = {}
        self._closed = False
        self.max_workers = max(1, min(16, int(max_workers)))
        self.pool = ThreadPoolExecutor(max_workers=self.max_workers,
                                       thread_name_prefix="hongguo-cover")
        self._load_cache()

    def _file(self, key: str) -> Path:
        return self.root / (key + ".jpg")

    def _discard(self, key: str):
        entry = self._entries.pop(key, None)
        if entry is not None:
            self._bytes = max(0, self._bytes - entry.size)
        path = self._file(key)
        try:
            if not path.is_symlink() and path.is_file():
                path.unlink()
        except OSError:
            pass

    def _load_cache(self):
        try:
            candidates = list(self.root.iterdir())
        except OSError:
            return
        found = []
        for path in candidates:
            if path.is_symlink() or not path.is_file():
                continue
            if _PART_FILE.fullmatch(path.name):
                try:
                    path.unlink()
                except OSError:
                    pass
                continue
            if not _CACHE_FILE.fullmatch(path.name):
                continue
            key = path.name[:-4]
            try:
                info = path.stat()
                with path.open("rb") as stream:
                    magic = stream.read(2)
                if (info.st_size <= 0 or info.st_size > self.cache_bytes
                        or magic != b"\xff\xd8" or self.clock() - info.st_mtime > self.max_age):
                    path.unlink()
                    continue
                found.append((info.st_mtime, key, _Entry(info.st_size, info.st_mtime)))
            except OSError:
                continue
        with self._guard:
            for _, key, entry in sorted(found):
                self._entries[key] = entry
                self._bytes += entry.size
            self._prune_locked()

    def _prune_locked(self):
        while self._entries and (len(self._entries) > self.max_entries
                                 or self._bytes > self.cache_bytes):
            key, entry = self._entries.popitem(last=False)
            self._bytes = max(0, self._bytes - entry.size)
            path = self._file(key)
            try:
                if not path.is_symlink() and path.is_file():
                    path.unlink()
            except OSError:
                pass

    def _read_locked(self, key: str) -> bytes | None:
        entry = self._entries.get(key)
        if entry is None:
            return None
        path = self._file(key)
        try:
            if (path.is_symlink() or not path.is_file()
                    or self.clock() - entry.at > self.max_age):
                self._discard(key)
                return None
            data = path.read_bytes()
            if len(data) != entry.size or not data.startswith(b"\xff\xd8"):
                self._discard(key)
                return None
            self._entries.move_to_end(key)
            return data
        except OSError:
            self._discard(key)
            return None

    def _write_cache(self, key: str, data: bytes):
        if len(data) > self.cache_bytes:
            return
        part = self.root / ("." + key + "." + secrets.token_hex(8) + ".part")
        target = self._file(key)
        try:
            with part.open("xb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(part, target)
            now = self.clock()
            try:
                os.utime(target, (now, now))
            except OSError:
                pass
        except OSError:
            try:
                if part.exists() and not part.is_symlink():
                    part.unlink()
            except OSError:
                pass
            return
        with self._guard:
            previous = self._entries.pop(key, None)
            if previous is not None:
                self._bytes = max(0, self._bytes - previous.size)
            self._entries[key] = _Entry(len(data), now)
            self._bytes += len(data)
            self._prune_locked()

    @staticmethod
    def _clean_headers(value) -> str | None:
        if not isinstance(value, str):
            return None
        return value.split(";", 1)[0].strip().lower()

    def _deadline_timeout(self, deadline: float):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise CoverError("COVER_TIMEOUT", "封面加载超时", 504)
        connect = min(self.connect_timeout, remaining)
        read = min(self.read_timeout, remaining)
        return (connect, read)

    def _download(self, initial_url: str) -> bytes:
        deadline = time.monotonic() + self.total_timeout
        current = initial_url
        for followed in range(self.max_redirects + 1):
            timeout = self._deadline_timeout(deadline)
            session = None
            response = None
            try:
                session = (self.session_factory or network.create_session)()
                proxies = {}
                if getattr(session, "trust_env", False):
                    settings = session.merge_environment_settings(current, {}, True, True, None)
                    proxies = settings.get("proxies") or {}
                # Preserve the resolved Windows/environment proxy, but prevent
                # Requests from reading ~/.netrc or adding endpoint cookies.
                session.trust_env = False
                session.auth = None
                session.cookies.clear()
                for name in list(session.headers.keys()):
                    session.headers.pop(name, None)
                response = session.get(
                    current,
                    headers=dict(_REQUEST_HEADERS),
                    proxies=proxies,
                    verify=True,
                    stream=True,
                    allow_redirects=False,
                    timeout=timeout,
                )
                status = int(getattr(response, "status_code", 0))
                headers = getattr(response, "headers", {}) or {}
                if status in _REDIRECTS:
                    if followed >= self.max_redirects:
                        raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载")
                    location = _header(headers, "location")
                    if not isinstance(location, str) or not location:
                        raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载")
                    try:
                        current = validate_cover_url(urljoin(current, location))
                    except CoverError:
                        raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载") from None
                    continue
                if status != 200:
                    raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载")
                content_type = self._clean_headers(_header(headers, "content-type"))
                if content_type not in _IMAGE_TYPES:
                    raise CoverError("COVER_INVALID_IMAGE", "封面图片无法识别")
                declared = _header(headers, "content-length")
                if declared is not None:
                    try:
                        length = int(str(declared).strip())
                    except ValueError:
                        raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载") from None
                    if length < 0:
                        raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载")
                    if length > self.max_response_bytes:
                        raise CoverError("COVER_TOO_LARGE", "封面图片过大", 413)
                chunks, total = [], 0
                for chunk in response.iter_content(chunk_size=65536):
                    if not chunk:
                        continue
                    if not isinstance(chunk, (bytes, bytearray, memoryview)):
                        raise CoverError("COVER_INVALID_IMAGE", "封面图片无法识别")
                    total += len(chunk)
                    if total > self.max_response_bytes:
                        raise CoverError("COVER_TOO_LARGE", "封面图片过大", 413)
                    if time.monotonic() > deadline:
                        raise CoverError("COVER_TIMEOUT", "封面加载超时", 504)
                    chunks.append(bytes(chunk))
                if total == 0:
                    raise CoverError("COVER_INVALID_IMAGE", "封面图片无法识别")
                return b"".join(chunks)
            except CoverError:
                raise
            except requests.Timeout:
                raise CoverError("COVER_TIMEOUT", "封面加载超时", 504) from None
            except (requests.RequestException, OSError):
                raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载") from None
            except Exception:
                raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载") from None
            finally:
                if response is not None:
                    try:
                        response.close()
                    except Exception:
                        pass
                if session is not None:
                    try:
                        session.close()
                    except Exception:
                        pass
        raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载")

    def _run(self, key: str, url: str, flight: _Flight):
        try:
            raw = self._download(url)
            jpeg = convert_cover_jpeg(
                raw,
                max_bytes=self.max_response_bytes,
                max_pixels=self.max_pixels,
                max_source_edge=self.max_source_edge,
                max_output_edge=self.max_output_edge,
            )
            self._write_cache(key, jpeg)
            flight.data = jpeg
        except CoverError as error:
            flight.error = error
        except Exception:
            flight.error = CoverError("COVER_UNAVAILABLE", "封面暂时无法加载")
        finally:
            with self._guard:
                if self._inflight.get(key) is flight:
                    self._inflight.pop(key, None)
            flight.event.set()

    def get(self, url: str) -> bytes:
        """Return bounded JPEG bytes for one validated HEIC/HEIF cover URL."""
        normalized = validate_cover_url(url)
        key = cover_cache_key(normalized)
        with self._guard:
            if self._closed:
                raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载", 503)
            cached = self._read_locked(key)
            if cached is not None:
                return cached
            flight = self._inflight.get(key)
            if flight is None:
                flight = _Flight()
                self._inflight[key] = flight
                try:
                    self.pool.submit(self._run, key, normalized, flight)
                except RuntimeError:
                    self._inflight.pop(key, None)
                    flight.event.set()
                    raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载", 503) from None
        if not flight.event.wait(self.total_timeout + 12.0):
            raise CoverError("COVER_TIMEOUT", "封面加载超时", 504)
        if flight.error is not None:
            raise flight.error
        if flight.data is None:
            raise CoverError("COVER_UNAVAILABLE", "封面暂时无法加载")
        return flight.data

    def close(self):
        with self._guard:
            if self._closed:
                return
            self._closed = True
            closable = [flight for flight in self._inflight.values()
                        if flight.error is None and flight.data is None]
            for flight in closable:
                flight.error = CoverError("COVER_UNAVAILABLE", "封面暂时无法加载", 503)
                flight.event.set()
        self.pool.shutdown(wait=True, cancel_futures=True)
