"""Private loopback gateway, supervised by Electron's stdin pipe.

剧集季数查询：与已有片单路由共用本机访问校验，接收逗号分隔的 1 至 20 个作品 ID，
调用 Provider.season_summaries，只返回季数摘要；由 Electron 监督启动，依赖 FastAPI。

No original desktop server is imported. Each launch owns a random API port,
its signer process and the new media manager; all are closed on parent EOF.
"""
from __future__ import annotations

import ctypes
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import struct
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent))
from provider import ACCOUNT_UID_MAX_LENGTH, Provider, ProviderError
from qr_login import QrLoginError
from covers import CoverError, CoverManager


def product_version():
    version = os.environ.get("HG_APP_VERSION")
    if version:
        return version
    try:
        metadata = Path(__file__).resolve().parents[1] / "package.json"
        value = json.loads(metadata.read_text(encoding="utf-8")).get("version")
        if isinstance(value, str) and value:
            return value
    except (OSError, ValueError, AttributeError):
        pass
    return "1.0.0"


def create_app(provider, token, media_manager=None, signer_ok=lambda: True, cover_manager=None):
    app = FastAPI(title="红果桌面播放服务", docs_url=None, redoc_url=None, openapi_url=None)

    if cover_manager is None:
        data_dir = getattr(provider, "data_dir", None)
        if isinstance(data_dir, (str, os.PathLike)):
            cover_manager = CoverManager(Path(data_dir) / "cover-cache")
    app.state.cover_manager = cover_manager

    @app.middleware("http")
    async def authenticate(request: Request, call_next):
        supplied = request.headers.get("authorization", "")
        supplied = supplied[7:] if supplied.startswith("Bearer ") else ""
        api_authorized = bool(re.fullmatch(r"[a-f0-9]{64}", supplied)) and hmac.compare_digest(supplied, token)
        media_authorized = False
        # Renderer-visible URLs carry a separate capability for media files only.
        # That capability cannot access account APIs or create/change sessions.
        if (media_manager is not None and request.method == "GET" and
                re.fullmatch(r"/media/session/[A-Za-z0-9_-]+/(?:index\.m3u8|init\.mp4|seg[0-9]{6}\.m4s)", request.url.path)):
            media_supplied = request.query_params.get("token", "")
            media_authorized = (bool(re.fullmatch(r"[a-f0-9]{64}", media_supplied)) and
                                hmac.compare_digest(media_supplied, media_manager.token))
        if not api_authorized and not media_authorized:
            return JSONResponse({"error": {"code": "UNAUTHORIZED", "message": "播放服务连接凭据已失效，请重新打开客户端"}}, status_code=401)
        try:
            if int(request.headers.get("content-length", "0")) > 65536:
                return JSONResponse({"error": {"code": "INPUT_TOO_LARGE", "message": "请求内容过大"}}, status_code=413)
        except ValueError:
            return JSONResponse({"error": {"code": "INPUT_INVALID", "message": "请求格式不正确"}}, status_code=400)
        return await call_next(request)

    @app.exception_handler(ProviderError)
    async def provider_error(request, error):
        return JSONResponse({"error": {"code": error.code, "message": error.message}}, status_code=error.status)

    @app.exception_handler(QrLoginError)
    async def qr_error(request, error):
        return JSONResponse({"error": {"code": error.code, "message": error.message}}, status_code=error.status)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, error):
        return JSONResponse({"error": {"code": "INPUT_INVALID", "message": "请求参数格式不正确"}}, status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request, error):
        # Media errors are fixed messages under our control, never upstream bodies.
        detail = error.detail
        if isinstance(detail, dict) and isinstance(detail.get("error"), dict):
            payload = detail
        else:
            message = "播放资源暂时不可用" if error.status_code >= 500 else "请求的资源不存在或参数不正确"
            payload = {"error": {"code": "RESOURCE_UNAVAILABLE" if error.status_code >= 500 else "RESOURCE_NOT_FOUND", "message": message}}
        return JSONResponse(payload, status_code=error.status_code, headers=error.headers)

    @app.exception_handler(Exception)
    async def unknown_error(request, error):
        return JSONResponse({"error": {"code": "INTERNAL_ERROR", "message": "播放服务暂时无法处理请求，请重试"}}, status_code=500)

    @app.get("/health")
    def health():
        ok = bool(signer_ok())
        return {"ok": ok, "version": product_version(), "signer": ok,
                **({"error": "签名服务已停止，请重新打开客户端"} if not ok else {})}

    @app.get("/catalog/home")
    def home(genre: str = Query("short_play", max_length=32), cursor: str = Query("", max_length=1024),
             mode: str = Query("discover", max_length=32), refresh: bool = Query(False),
             gender: str = Query("", max_length=80)):
        options = {"gender": gender} if gender else {}
        return provider.home(genre, cursor, mode, refresh=refresh, **options)

    @app.get("/catalog/search")
    def search(q: str = Query(..., min_length=1, max_length=80),cursor: str=Query('',max_length=80),refresh:bool=Query(False)):
        return provider.search(q,cursor,refresh=refresh)

    @app.get('/catalog/search/suggestions')
    def search_suggestions(query: str = Query(..., min_length=1, max_length=80)):
        return provider.search_suggestions(query)

    @app.get("/catalog/rank")
    def rank(board: str = Query("hot", max_length=32), genre: str = Query("short_play", max_length=32),
             cursor: str = Query("", max_length=80), refresh: bool = Query(False),
             limit: int | None = Query(None, ge=1, le=99), gender: str = Query("", max_length=80),
             panel: str = Query("", max_length=512), background: str = Query("", max_length=512)):
        options = {"gender": gender} if gender else {}
        if panel:
            options["panel"] = panel
        if background:
            options["background"] = background
        return provider.rank(board, genre, cursor, refresh=refresh, limit=limit, **options)

    @app.get("/catalog/browse")
    def browse(genre: str = Query("short_play", max_length=32), sort: str = Query("hot_score", max_length=32),
               theme: str = Query("", max_length=80), setting: str = Query("", max_length=80),
               background: str = Query("", max_length=80), cursor: str = Query("", max_length=80),
               refresh: bool = Query(False), gender: str = Query("", max_length=80),
               days: str = Query("", max_length=80), status: str = Query("", max_length=80),
               style: str = Query("", max_length=80)):
        return provider.browse(genre, sort, theme, setting, background, cursor, refresh=refresh,
                               gender=gender, days=days, status=status, style=style)

    @app.get("/catalog/filters")
    def filters(genre: str = Query("short_play", max_length=32)):
        return provider.filters(genre)

    @app.get("/catalog/season-summaries")
    def season_summaries(ids: str = Query(..., min_length=8, max_length=499)):
        return provider.season_summaries(ids.split(","))

    @app.get("/catalog/series/{series_id}")
    def detail(series_id: str):
        return provider.detail_fast(series_id)

    @app.get("/catalog/series/{series_id}/enrichment")
    def detail_enrichment(series_id: str):
        return provider.detail_enrichment(series_id)

    @app.get("/catalog/series/{series_id}/next-season")
    def next_season(series_id: str, refresh: bool = Query(False)):
        return provider.next_season(series_id, refresh=refresh)

    @app.get("/catalog/series/{series_id}/seasons")
    def season_overview(series_id: str, refresh: bool = Query(False), summary: bool = Query(False)):
        if summary:
            return provider.season_overview(series_id, refresh=refresh, summary_only=True)
        return provider.season_overview(series_id, refresh=refresh)

    @app.get("/catalog/comments")
    def comments(seriesId: str = Query(..., min_length=8, max_length=24), episode: int = Query(..., ge=1, le=100000),
                 cursor: str = Query("0", min_length=1, max_length=4096)):
        return provider.comments(seriesId, episode, cursor)

    @app.get("/account/session")
    def session():
        return provider.session()

    @app.get("/catalog/danmaku")
    def danmaku(seriesId: str = Query(..., min_length=8, max_length=24), episode: int = Query(..., ge=1, le=100000),
                position: float = Query(0, ge=0, le=86400), duration: float = Query(0, ge=0, le=86400),
                refresh: bool = Query(False)):
        return provider.danmaku(seriesId, episode, position, duration, refresh)

    @app.post("/account/qr")
    def create_qr():
        return provider.qr_login.create()

    @app.get("/account/qr/{attempt_id}")
    def qr_status(attempt_id: str):
        return provider.qr_login.status(attempt_id)

    @app.delete("/account/qr/{attempt_id}")
    def cancel_qr(attempt_id: str):
        return provider.qr_login.cancel(attempt_id)

    @app.post("/account/send-code")
    def send_code(payload: dict = Body(...)):
        return provider.send_code(payload.get("mobile", ""))

    @app.post("/account/login")
    def login(payload: dict = Body(...)):
        return provider.login(payload.get("mobile", ""), payload.get("code", ""))

    @app.post("/account/logout")
    def logout():
        return provider.logout()

    @app.post("/account/mfa/send")
    def mfa_send(payload: dict = Body(...)):
        return provider.mfa_send(payload.get("mobile", ""), payload.get("code", ""), payload.get("challengeId", ""))

    @app.post("/account/mfa/verify")
    def mfa_verify(payload: dict = Body(...)):
        return provider.mfa_verify(payload.get("mobile", ""), payload.get("code", ""), payload.get("challengeId", ""))

    @app.post("/account/import")
    def import_session(payload: dict = Body(...)):
        return provider.import_session(payload.get("session"))

    @app.get("/account/history")
    def history(cursor: str = Query("", max_length=2048), limit: int = Query(100, ge=1, le=500),
                refresh: bool = Query(False), expectedUid: str | None = Query(None, min_length=1, max_length=ACCOUNT_UID_MAX_LENGTH)):
        return provider.history(cursor, limit, refresh, expectedUid)

    @app.get("/account/favorites")
    def favorites(expectedUid: str | None = Query(None, min_length=1, max_length=ACCOUNT_UID_MAX_LENGTH)):
        return provider.favorites(expectedUid)

    @app.post("/account/progress")
    def progress(payload: dict = Body(...)):
        return provider.progress(payload)

    @app.post("/account/favorite")
    def favorite(payload: dict = Body(...)):
        if not isinstance(payload.get("favorite"), bool):
            raise ProviderError("INPUT_INVALID", "收藏状态不正确", 400)
        return provider.favorite(payload.get("seriesId"), payload["favorite"], payload.get("expectedUid"))

    if cover_manager is not None:
        @app.get("/catalog/cover")
        def cover(url: str = Query(...)):
            try:
                image = cover_manager.get(url)
            except CoverError as error:
                return JSONResponse(
                    {"error": {"code": error.code, "message": error.message}},
                    status_code=error.status,
                    headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                )
            return Response(
                image,
                media_type="image/jpeg",
                headers={"Cache-Control": "private, max-age=86400",
                         "X-Content-Type-Options": "nosniff"},
            )

    if media_manager is not None:
        from media import mount_media
        mount_media(app, media_manager)
    return app


class TcpRow(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint32) for name in ("state", "address", "port", "remote_address", "remote_port", "pid")]


def owned_listener(pid):
    """Read Windows TCP owner table, so an unrelated fixed port is never reused.

    TCP_TABLE_OWNER_PID_LISTENER rows are listener sockets by definition, but
    Windows 11 26H2 (build 26300+) reports unreliable dwState values (0 or 1
    observed for live listeners; see GitHub issue #1). Matching relies on the
    PID and the loopback address only; a wrong port claim is still caught by
    the readiness probe below.
    """
    library = ctypes.WinDLL("iphlpapi.dll", winmode=0x00000800)
    query = library.GetExtendedTcpTable
    query.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32), ctypes.c_int,
                      ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    query.restype = ctypes.c_uint32
    size = ctypes.c_uint32()
    code = query(None, ctypes.byref(size), False, socket.AF_INET, 3, 0)
    if code not in (0, 122) or not 4 <= size.value <= 1024 * 1024:
        raise RuntimeError("Cannot inspect signer endpoint")
    for _ in range(4):
        buffer = ctypes.create_string_buffer(size.value)
        code = query(buffer, ctypes.byref(size), False, socket.AF_INET, 3, 0)
        if code == 122:
            continue
        if code != 0:
            raise RuntimeError("Cannot inspect signer endpoint")
        count = ctypes.c_uint32.from_buffer_copy(buffer).value
        stride = ctypes.sizeof(TcpRow)
        if 4 + count * stride > len(buffer):
            raise RuntimeError("Invalid signer endpoint table")
        ports = []
        for index in range(count):
            row = TcpRow.from_buffer_copy(buffer, 4 + index * stride)
            if row.pid == pid:
                address = socket.inet_ntoa(struct.pack("=I", row.address))
                if address != "127.0.0.1":
                    raise RuntimeError("Signer must bind loopback")
                ports.append(socket.ntohs(row.port & 65535))
        if len(ports) > 1:
            raise RuntimeError("Ambiguous signer endpoint")
        return ports[0] if ports else None
    raise RuntimeError("Signer endpoint table changed")


class OwnedSigner:
    def __init__(self, runtime_dir: Path):
        self.root = runtime_dir
        self.process = None
        self.stdout_port = None
        self.token = None

    @staticmethod
    def _terminate(process):
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                pass
        except OSError:
            pass

    def start(self, stop):
        java = self.root / "jre" / "bin" / ("java.exe" if os.name == "nt" else "java")
        jar = self.root / "sign" / "unidbg-sign.jar"
        domestic = self.root / "sign" / "domestic-sign.jar"
        assets = self.root / "capture" / "domestic"
        data = Path(os.environ.get("HG_DATA_DIR") or self.root.parent / "_work" / "sign-data")
        temporary = data / "signer-temp"
        temporary.mkdir(parents=True, exist_ok=True)
        previous = self.process
        self._terminate(previous)
        self.process = None
        self.stdout_port = None
        self.token = None
        if stop.is_set():
            raise SignerStartError("startup_interrupted")
        if not java.is_file() or not jar.is_file() or not domestic.is_file() or any(
                not (assets / name).is_file() for name in ("libmetasec_ml.so", "libc++_shared.so", "sdk-metadata.bin")):
            raise SignerStartError("runtime_missing")
        signer_token = secrets.token_hex(32)
        process = subprocess.Popen([str(java), "-Djava.net.preferIPv4Stack=true", "--add-opens",
            "java.base/java.lang=ALL-UNNAMED", "-Xmx512m", "-XX:+ExitOnOutOfMemoryError",
            "-Djava.io.tmpdir=" + str(temporary), "-Djna.tmpdir=" + str(temporary),
            "-Dhongguo.sign.data=" + str(data), "-cp", os.pathsep.join((str(domestic), str(jar))),
            "com.hongguo.sign.DomesticSigner", str(assets), str(data)], cwd=jar.parent, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.process = process
        try:
            if process.stdin is None:
                raise OSError("Signer stdin unavailable")
            process.stdin.write((signer_token + "\n").encode("ascii"))
            process.stdin.flush()
            process.stdin.close()
        except OSError:
            self._terminate(process)
            if self.process is process:
                self.process = None
            raise SignerStartError("startup_failed") from None
        self.token = signer_token
        if stop.is_set():
            self._terminate(process)
            self.process = None
            self.token = None
            raise SignerStartError("startup_interrupted")

        def drain():
            for line in iter(process.stdout.readline, b""):
                text = line.decode("utf-8", "replace")
                match = re.search(r"(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})", text)
                if match and self.process is process:
                    self.stdout_port = int(match.group(1))
        threading.Thread(target=drain, daemon=True, name="signer-output").start()
        deadline = time.monotonic() + 45
        try:
            while time.monotonic() < deadline and not stop.is_set():
                if process.poll() is not None:
                    raise SignerStartError("process_exited")
                # Windows 11 26H2 may report dwState 0/1 for live listeners; the
                # table stays authoritative for loopback validation when it works,
                # and the signer's own SIGNER_READY port is the fallback (issue #1).
                port = (owned_listener(self.process.pid) or self.stdout_port) if os.name == "nt" else self.stdout_port
                if port:
                    # The signer exposes /sign and /sign-v5 but no /health. Prove
                    # readiness with a TCP connect: any accepted loopback connection
                    # means the HTTP listener owned by this PID is up.
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=2):
                            if stop.is_set():
                                raise SignerStartError("startup_interrupted")
                            return f"http://127.0.0.1:{port}"
                    except OSError:
                        pass
                stop.wait(.05)
            raise SignerStartError("startup_interrupted" if stop.is_set() else "startup_timeout")
        except Exception as error:
            self._terminate(process)
            if self.process is process:
                self.process = None
            self.token = None
            if isinstance(error, SignerStartError):
                raise
            reason = "endpoint_invalid" if "endpoint" in str(error).lower() or "loopback" in str(error).lower() else "startup_failed"
            raise SignerStartError(reason) from None

    def alive(self):
        process = self.process
        return process is not None and process.poll() is None

    def exit_code(self):
        process = self.process
        return None if process is None else process.poll()

    def close(self):
        process = self.process
        self.token = None
        if process is None:
            return
        self._terminate(process)


class SignerStartError(RuntimeError):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def signer_exit_event(code):
    """Return a fixed, anonymous diagnostic event for a signer exit."""
    if isinstance(code, int):
        if -255 <= code < 0:
            return f"signer_exit_signal_{-code}"
        if code < 0:
            code &= 0xffffffff
        if 0 <= code <= 0xffffffff:
            return f"signer_exit_code_{code}"
    return "signer_exit_unknown"


def set_signer_url(provider, url, token=None):
    """Point the loaded SDK at the restarted signer, restricted to loopback HTTP."""
    parsed = urlsplit(str(url))
    try:
        port = parsed.port
    except ValueError:
        port = None
    if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or not port
            or parsed.username is not None or parsed.password is not None
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError("Signer endpoint must be loopback HTTP")
    normalized = f"http://127.0.0.1:{port}"
    if token is None:
        authorization = ""
    elif isinstance(token, str) and re.fullmatch(r"[0-9a-f]{64}", token):
        authorization = token
    else:
        raise ValueError("Invalid signer authorization")
    sdk = getattr(provider, "sdk", None)
    servers = getattr(sdk, "SIGN_SERVERS", None)
    if not isinstance(servers, list):
        raise ValueError("Signing client is not configured")
    lock = getattr(sdk, "_sign_rr_lock", None)
    if lock is not None:
        with lock:
            servers[:] = [normalized]
            sdk.SIGN_TOKEN = authorization
    else:
        servers[:] = [normalized]
        sdk.SIGN_TOKEN = authorization
    os.environ["SIGN_SERVER"] = normalized
    return normalized


class SignerWatchdog:
    """Restart a crashed signer a bounded number of times without killing playback."""

    def __init__(self, signer, update_url, report, *, delays=(0.25, 1.0, 3.0),
                 healthy_after=10.0, poll_interval=0.25, clock=time.monotonic):
        self.signer = signer
        self.update_url = update_url
        self.report = report
        self.delays = tuple(max(0.0, float(delay)) for delay in delays)
        self.healthy_after = max(0.0, float(healthy_after))
        self.poll_interval = max(0.001, float(poll_interval))
        self.clock = clock

    @staticmethod
    def _failure_reason(error):
        reason = error.reason if isinstance(error, SignerStartError) else "unknown"
        return reason if re.fullmatch(r"[a-z_]{1,32}", reason) else "unknown"

    def run(self, stop):
        failures = 0
        exit_reported = False
        started = self.clock()
        while not stop.wait(self.poll_interval):
            if self.signer.alive():
                if failures and self.clock() - started >= self.healthy_after:
                    failures = 0
                continue
            if not exit_reported:
                self.report(signer_exit_event(self.signer.exit_code()))
                exit_reported = True
            if failures >= len(self.delays):
                self.report("signer_unavailable")
                return False
            delay = self.delays[failures]
            failures += 1
            if stop.wait(delay):
                return True
            try:
                url = self.signer.start(stop)
                if stop.is_set():
                    self.signer.close()
                    return True
                try:
                    self.update_url(url)
                except Exception:
                    self.signer.close()
                    if stop.is_set():
                        return True
                    self.report("signer_restart_failed_endpoint_rejected")
                    continue
            except Exception as error:
                if stop.is_set():
                    return True
                self.report("signer_restart_failed_" + self._failure_reason(error))
                continue
            if stop.is_set():
                self.signer.close()
                return True
            exit_reported = False
            started = self.clock()
            self.report("signer_restarted")
        return True


def main():
    data = Path(os.environ["HG_DATA_DIR"])
    runtime = Path(os.environ["HG_RUNTIME_DIR"])
    token = os.environ.get("HG_API_TOKEN", "")
    if not data.is_absolute() or not runtime.is_absolute() or not re.fullmatch(r"[a-f0-9]{64}", token):
        raise RuntimeError("Managed desktop launch is required")
    stop, finished = threading.Event(), threading.Event()
    signer = OwnedSigner(runtime)
    state = {"server": None, "provider": None, "media": None, "covers": None}
    protocol_lock = threading.Lock()
    shutdown_reported = threading.Event()

    def emit(payload):
        line = json.dumps(payload, separators=(",", ":")) + "\n"
        with protocol_lock:
            try:
                sys.stdout.write(line)
                sys.stdout.flush()
            except (BrokenPipeError, OSError):
                pass

    def report(event):
        if re.fullmatch(r"[a-z0-9_]{1,64}", event):
            emit({"type": "diagnostic", "event": event})

    def report_shutdown():
        stop.set()
        if not shutdown_reported.is_set():
            shutdown_reported.set()
            report("service_shutting_down")

    def shutdown():
        report_shutdown()
        signer.close()
        if state["provider"]:
            state["provider"].close()
        if state["media"]:
            state["media"].close()
        if state["covers"]:
            state["covers"].close()
        if state["server"]:
            state["server"].should_exit = True

    def parent_watch():
        try:
            # Raw os.read keeps interpreter shutdown lock-free: a buffered
            # reader held by this daemon thread crashed finalization with
            # _enter_buffered_busy and surfaced as 0xC0000005 (issue #1/#3).
            while os.read(0, 1):
                pass
        finally:
            report_shutdown()
            # Terminate the signer before waiting for any slow download worker.
            signer.close()
            if state["provider"]:
                state["provider"].close()
            if state["server"]:
                state["server"].should_exit = True
            # A blocked upstream worker must not leave a process after its parent.
            finished.wait(4)
            os._exit(0)
    threading.Thread(target=parent_watch, daemon=True, name="electron-parent").start()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    listener.setblocking(False)
    port = listener.getsockname()[1]
    try:
        signer_url = signer.start(stop)
        if stop.is_set():
            return
        provider = Provider.from_runtime(data, runtime, signer_url, signer.token)
        set_signer_url(provider, signer_url, signer.token)
        state["provider"] = provider
        from media import MediaManager
        import uvicorn
        ffmpeg = runtime / "ffmpeg" / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        if not ffmpeg.is_file():
            ffmpeg = runtime / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
        manager = MediaManager(provider, data, ffmpeg, secrets.token_hex(32), max_workers=2)
        state["media"] = manager
        covers = CoverManager(data / "cover-cache")
        state["covers"] = covers
        server = uvicorn.Server(uvicorn.Config(create_app(provider, token, manager, signer.alive, cover_manager=covers),
            host="127.0.0.1", port=port, log_config=None, access_log=False, log_level="critical",
            timeout_graceful_shutdown=2))
        state["server"] = server

        def announce():
            while not stop.wait(.02):
                if server.started:
                    emit({"type": "ready", "port": port})
                    break
        threading.Thread(target=announce, daemon=True, name="gateway-ready").start()

        def signer_watch():
            SignerWatchdog(signer, lambda url: set_signer_url(provider, url, signer.token), report).run(stop)
        threading.Thread(target=signer_watch, daemon=True, name="signer-watch").start()
        server.run(sockets=[listener])
    finally:
        shutdown()
        listener.close()
        finished.set()


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        # Fixed exception type only: no URLs, account details, tokens or upstream bodies.
        sys.stderr.write("Gateway startup failed: " + type(error).__name__ + "\n")
        sys.exit(1)
