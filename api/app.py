"""DARKI Grab API — private media info and download service powered by yt-dlp."""

from __future__ import annotations

import hmac
import ipaddress
import logging
import os
import queue
import re
import secrets
import shutil
import threading
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import yt_dlp
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Logging & startup configuration
# ---------------------------------------------------------------------------

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("darki_grab")

APP_KEY = os.getenv("APP_KEY", "").strip()
if not APP_KEY:
    raise RuntimeError(
        "APP_KEY environment variable is required. Refusing to start without APP_KEY."
    )

_raw_origins = os.getenv("ALLOWED_ORIGIN", "").strip()
ALLOWED_ORIGINS: list[str] = [
    origin.strip().rstrip("/")
    for origin in _raw_origins.split(",")
    if origin.strip() and origin.strip() != "*"
]
if _raw_origins == "*":
    logger.warning(
        "ALLOWED_ORIGIN='*' is disallowed by policy. No CORS origins will be allowed until an explicit origin is set."
    )

MAX_FILE_SIZE_MB = int(os.getenv("MAX_FILE_SIZE_MB", "500"))
MAX_FILE_SIZE_BYTES = max(1, MAX_FILE_SIZE_MB) * 1024 * 1024
FILE_TTL_SECONDS = int(os.getenv("FILE_TTL_SECONDS", str(15 * 60)))
MAX_QUEUED_JOBS = int(os.getenv("MAX_QUEUED_JOBS", "10"))
CONCURRENT_FRAGMENTS = 8
DOWNLOAD_ROOT = Path(os.getenv("DOWNLOAD_DIR", "/tmp/darki_grab_jobs"))
DOWNLOAD_ROOT.mkdir(parents=True, exist_ok=True)

RATE_LIMIT_WINDOW_SECONDS = 60
INFO_RATE_LIMIT = int(os.getenv("INFO_RATE_LIMIT", "20"))
JOB_RATE_LIMIT = int(os.getenv("JOB_RATE_LIMIT", "10"))
GLOBAL_RATE_LIMIT = int(os.getenv("GLOBAL_RATE_LIMIT", "120"))

STARTED_AT = time.time()

# ---------------------------------------------------------------------------
# Security helpers: URL validation, bot-check detection, rate limiting, auth
# ---------------------------------------------------------------------------

BOT_CHECK_PATTERNS = (
    "sign in to confirm you're not a bot",
    "sign in to confirm you are not a bot",
    "confirm you're not a bot",
    "confirm you are not a bot",
    "bot check",
    "not a bot",
    "http error 429",
    "too many requests",
    "captcha",
)

LIVE_ERROR_PATTERNS = (
    "live stream",
    "is live",
    "this live event",
    "premieres in",
    "is upcoming",
)

UNSUPPORTED_URL_PATTERNS = (
    "unsupported url",
    "extractor is not allowed",
    "not allowed by allowed_extractors",
    "no suitable extractor",
)


def is_bot_check_error(message: str) -> bool:
    lower = message.lower()
    return any(pattern in lower for pattern in BOT_CHECK_PATTERNS)


def classify_ytdlp_error(message: str) -> tuple[str, str]:
    lower = message.lower()
    if "youtube_rate_limited" in lower:
        return ("YOUTUBE_RATE_LIMITED", "YouTube rate-limited this server (HTTP 429). Please wait before trying again.")
    if "youtube_forbidden" in lower:
        return ("YOUTUBE_FORBIDDEN", "YouTube refused this server's request (HTTP 403).")
    if is_bot_check_error(message):
        return (
            "BOT_CHECK",
            "YouTube is showing a bot check for this server's IP address. "
            "Try again later, try a different video, or use a server with a different IP.",
        )
    if "failed to extract any player response" in lower:
        return ("PLAYER_RESPONSE", "The server could not read YouTube's player response. Try again later.")
    if any(p in lower for p in LIVE_ERROR_PATTERNS):
        return ("LIVE_NOT_ALLOWED", "Live streams and upcoming premieres are not supported.")
    if "playlist" in lower:
        return ("PLAYLIST_NOT_ALLOWED", "Playlists are not supported. Paste a single video link.")
    if "private video" in lower or "video unavailable" in lower:
        return ("UNAVAILABLE", "This video is private, removed, or unavailable from this server.")
    if any(p in lower for p in UNSUPPORTED_URL_PATTERNS):
        return (
            "UNSUPPORTED_URL",
            "This site or URL is not supported (generic extractor is disabled).",
        )
    if "file is larger than max-filesize" in lower or "max_filesize" in lower:
        return (
            "FILE_TOO_LARGE",
            f"The file exceeds the server limit of {MAX_FILE_SIZE_MB} MB.",
        )
    return ("DOWNLOAD_ERROR", message.strip() or "Could not process this link.")


def validate_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail={"error_code": "INVALID_URL", "message": "Please provide a URL."})
    if len(url) > 2048:
        raise HTTPException(status_code=400, detail={"error_code": "INVALID_URL", "message": "URL is too long."})
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "INVALID_URL", "message": "Only valid http:// or https:// links are allowed."},
        )
    hostname = (parsed.hostname or "").lower()
    if hostname in ("localhost", "localhost.localdomain"):
        raise HTTPException(status_code=400, detail={"error_code": "INVALID_URL", "message": "Local URLs are not allowed."})
    try:
        ip = ipaddress.ip_address(hostname)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
            raise HTTPException(
                status_code=400,
                detail={"error_code": "INVALID_URL", "message": "Private or internal IP addresses are not allowed."},
            )
    except ValueError:
        pass
    return url


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


class SlidingWindowRateLimiter:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check(self, key: str, limit: int, window_seconds: int = RATE_LIMIT_WINDOW_SECONDS) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            dq = self._buckets[key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail={
                        "error_code": "RATE_LIMITED",
                        "message": "Too many requests. Please wait a moment and try again.",
                    },
                )
            dq.append(now)

    def prune(self) -> None:
        now = time.monotonic()
        cutoff = now - RATE_LIMIT_WINDOW_SECONDS
        with self._lock:
            empty_keys = [k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff]
            for k in empty_keys:
                del self._buckets[k]


rate_limiter = SlidingWindowRateLimiter()


def require_app_key(
    x_app_key: str | None = Header(default=None, alias="X-App-Key"),
    authorization: str | None = Header(default=None, alias="Authorization"),
) -> None:
    provided = ""
    if x_app_key:
        provided = x_app_key.strip()
    elif authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()

    if not provided or not hmac.compare_digest(provided, APP_KEY):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "error_code": "UNAUTHORIZED",
                "message": "Invalid or missing app key.",
            },
        )


def safe_filename(name: str, fallback: str = "darki_grab_media") -> str:
    cleaned = re.sub(r'[\\/*?:"<>|\r\n\t]+', "_", name).strip(" .")
    if not cleaned:
        cleaned = fallback
    if len(cleaned) > 140:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and len(ext) <= 8:
            cleaned = f"{stem[:130].rstrip(' .')}.{ext}"
        else:
            cleaned = cleaned[:140]
    return cleaned


def estimate_format_size(fmt: dict[str, Any], duration: float | int | None) -> int | None:
    size = fmt.get("filesize") or fmt.get("filesize_approx")
    if isinstance(size, (int, float)) and size > 0:
        return int(size)
    tbr = fmt.get("tbr") or fmt.get("abr") or fmt.get("vbr")
    if isinstance(tbr, (int, float)) and tbr > 0 and isinstance(duration, (int, float)) and duration > 0:
        # tbr is in kbps
        return int((tbr * 1000 / 8) * duration)
    return None


class ExtractorLogger:
    forbidden = False

    def debug(self, message: str) -> None:
        pass

    def warning(self, message: str) -> None:
        # Only log known categories, never the full URL, tokens or headers.
        if "[youtube" not in message.lower():
            return
        tags = re.findall(
            r"HTTP Error \d{3}|Errno -?\d+|timed out|reset by peer|refused|"
            r"certificate verify failed|name resolution|network is unreachable|"
            r"unable to download webpage|player API JSON|failed to parse JSON|"
            r"sign in|bot check|PO Token|challenge solving|JavaScript runtime|"
            r"connection aborted|remote end closed|SSL error|transport error|"
            r"unable to connect|incomplete read|retrying|blocked|redirect loop",
            message, re.IGNORECASE,
        )
        logger.warning("YouTube extractor: %s", ", ".join(tags) or "other warning")

        if "http error 429" in message.lower():
            raise RuntimeError("YOUTUBE_RATE_LIMITED")
        if "http error 403" in message.lower():
            self.forbidden = True

    def error(self, message: str) -> None:
        self.warning(message)


def extract_media(ydl: yt_dlp.YoutubeDL, url: str, *, download: bool):
    try:
        return ydl.extract_info(url, download=download)
    except Exception as exc:
        if "failed to extract any player response" in str(exc).lower() and ydl.params["logger"].forbidden:
            raise RuntimeError("YOUTUBE_FORBIDDEN") from exc
        raise


def base_ydl_opts() -> dict[str, Any]:
    opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": False,
        "logger": ExtractorLogger(),
        "noprogress": True,
        "noplaylist": True,
        "allowed_extractors": ["default", "-generic"],
        "socket_timeout": 20,
        "retries": 3,
        "fragment_retries": 3,
        "concurrent_fragment_downloads": CONCURRENT_FRAGMENTS,
        "cachedir": False,
        "color": "never",
    }
    # Support optional JS runtime detection (Deno is installed in Docker image)
    deno_path = shutil.which("deno")
    if deno_path:
        opts["js_runtimes"] = {"deno": {"path": deno_path}}
    return opts


def reject_live_filter(info_dict: dict[str, Any], *, incomplete: bool = False) -> str | None:
    if info_dict.get("is_live"):
        return "Live streams are not supported."
    if info_dict.get("live_status") in ("is_live", "is_upcoming"):
        return "Live streams and upcoming premieres are not supported."
    return None


# ---------------------------------------------------------------------------
# Quality extraction
# ---------------------------------------------------------------------------


def build_quality_list(info: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    formats = info.get("formats") or []
    duration = info.get("duration")

    audio_only = [
        f
        for f in formats
        if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")
    ]
    best_audio = max(
        audio_only,
        key=lambda f: (f.get("abr") or 0, f.get("tbr") or 0, f.get("filesize") or 0),
        default=None,
    )
    best_audio_size = estimate_format_size(best_audio, duration) if best_audio else None
    best_audio_ext = (best_audio.get("ext") if best_audio else None) or "m4a"
    best_audio_codec = (best_audio.get("acodec") if best_audio else None) or "original"

    # Group video formats by height, picking best candidate per resolution
    video_by_height: dict[int, dict[str, Any]] = {}
    for f in formats:
        vcodec = f.get("vcodec")
        height = f.get("height")
        if vcodec in (None, "none") or not isinstance(height, int) or height < 144:
            continue
        existing = video_by_height.get(height)
        has_audio = f.get("acodec") not in (None, "none")
        score = (
            1 if (f.get("ext") == "mp4") else 0,
            f.get("fps") or 0,
            f.get("tbr") or f.get("vbr") or 0,
            1 if not has_audio else 0,
        )
        if existing is None or score > existing["_score"]:
            video_by_height[height] = {"fmt": f, "_score": score, "has_audio": has_audio}

    qualities: list[dict[str, Any]] = []
    # Always put "Best available" first
    top_entry = max(video_by_height.items(), key=lambda kv: kv[0], default=None)
    if top_entry:
        top_height, top_data = top_entry
        top_fmt = top_data["fmt"]
        top_v_size = estimate_format_size(top_fmt, duration)
        if top_v_size is not None and not top_data["has_audio"] and best_audio_size is not None:
            top_total = top_v_size + best_audio_size
        else:
            top_total = top_v_size
        qualities.append(
            {
                "id": "video:best",
                "mode": "video",
                "label": f"Best available ({top_height}p)",
                "resolution": f"{top_height}p",
                "height": top_height,
                "fps": round(top_fmt["fps"]) if isinstance(top_fmt.get("fps"), (int, float)) else None,
                "container": "MP4 (MKV if needed)",
                "vcodec": top_fmt.get("vcodec"),
                "acodec": best_audio_codec if not top_data["has_audio"] else top_fmt.get("acodec"),
                "estimated_size_bytes": top_total,
                "exceeds_limit": bool(top_total and top_total > MAX_FILE_SIZE_BYTES),
            }
        )
    else:
        # Some extractors (e.g. ArchiveOrg) omit height/vcodec on format entries.
        non_audio_only = [f for f in formats if f.get("vcodec") != "none"]
        fallback_fmt = max(
            non_audio_only,
            key=lambda f: (f.get("filesize") or f.get("filesize_approx") or 0, f.get("tbr") or 0),
            default=None,
        )
        if fallback_fmt or (formats and not audio_only):
            fb = fallback_fmt or formats[0]
            fb_size = estimate_format_size(fb, duration)
            qualities.append(
                {
                    "id": "video:best",
                    "mode": "video",
                    "label": "Best available video",
                    "resolution": None,
                    "height": None,
                    "fps": None,
                    "container": (fb.get("ext") or "MP4").upper(),
                    "vcodec": fb.get("vcodec"),
                    "acodec": fb.get("acodec"),
                    "estimated_size_bytes": fb_size,
                    "exceeds_limit": bool(fb_size and fb_size > MAX_FILE_SIZE_BYTES),
                }
            )

    for height in sorted(video_by_height.keys(), reverse=True):
        data = video_by_height[height]
        fmt = data["fmt"]
        v_size = estimate_format_size(fmt, duration)
        if v_size is not None and not data["has_audio"] and best_audio_size is not None:
            total = v_size + best_audio_size
        else:
            total = v_size
        fps = round(fmt["fps"]) if isinstance(fmt.get("fps"), (int, float)) else None
        fps_label = f" {fps}fps" if fps and fps >= 48 else ""
        qualities.append(
            {
                "id": f"video:{height}",
                "mode": "video",
                "label": f"{height}p{fps_label}",
                "resolution": f"{height}p",
                "height": height,
                "fps": fps,
                "container": "MP4 (MKV if needed)",
                "vcodec": fmt.get("vcodec"),
                "acodec": best_audio_codec if not data["has_audio"] else fmt.get("acodec"),
                "estimated_size_bytes": total,
                "exceeds_limit": bool(total and total > MAX_FILE_SIZE_BYTES),
            }
        )

    # Audio options: original codec (no re-encode) and MP3 (320 kbps)
    mp3_size = int((320 * 1000 / 8) * duration) if isinstance(duration, (int, float)) and duration > 0 else None
    audio_options: list[dict[str, Any]] = [
        {
            "id": "audio:original",
            "mode": "audio",
            "label": f"Original Audio ({best_audio_ext.upper()})",
            "resolution": None,
            "height": None,
            "fps": None,
            "container": best_audio_ext.upper(),
            "vcodec": None,
            "acodec": best_audio_codec,
            "estimated_size_bytes": best_audio_size,
            "exceeds_limit": bool(best_audio_size and best_audio_size > MAX_FILE_SIZE_BYTES),
        },
        {
            "id": "mp3:320",
            "mode": "mp3",
            "label": "MP3 (320 kbps)",
            "resolution": None,
            "height": None,
            "fps": None,
            "container": "MP3",
            "vcodec": None,
            "acodec": "mp3",
            "estimated_size_bytes": mp3_size,
            "exceeds_limit": bool(mp3_size and mp3_size > MAX_FILE_SIZE_BYTES),
        },
    ]

    return qualities, audio_options


# ---------------------------------------------------------------------------
# Job manager (single worker for Render free tier: 512 MB RAM, 0.1 CPU)
# ---------------------------------------------------------------------------

JobState = Literal[
    "queued",
    "fetching",
    "downloading",
    "joining",
    "converting",
    "done",
    "failed",
    "expired",
]


@dataclass
class Job:
    id: str
    url: str
    mode: Literal["video", "audio", "mp3"]
    height: int | None
    state: JobState = "queued"
    progress: float = 0.0
    downloaded_bytes: int = 0
    total_bytes: int | None = None
    speed_bps: float | None = None
    eta_seconds: int | None = None
    title: str | None = None
    filename: str | None = None
    file_path: Path | None = None
    size_bytes: int | None = None
    container: str | None = None
    error: str | None = None
    error_code: str | None = None
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None
    expires_at: float | None = None
    work_dir: Path = field(default_factory=lambda: DOWNLOAD_ROOT)

    def to_public(self, queue_position: int | None = None) -> dict[str, Any]:
        return {
            "id": self.id,
            "state": self.state,
            "progress": round(self.progress, 1),
            "downloaded_bytes": self.downloaded_bytes,
            "total_bytes": self.total_bytes,
            "speed_bps": round(self.speed_bps) if self.speed_bps else None,
            "eta_seconds": self.eta_seconds,
            "mode": self.mode,
            "height": self.height,
            "title": self.title,
            "filename": self.filename,
            "size_bytes": self.size_bytes,
            "container": self.container,
            "queue_position": queue_position,
            "error": self.error,
            "error_code": self.error_code,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "expires_at": self.expires_at,
        }


class JobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._pending_order: deque[str] = deque()
        self._queue: queue.Queue[str | None] = queue.Queue()
        self._worker_thread: threading.Thread | None = None
        self._cleanup_thread: threading.Thread | None = None
        self._stop_event = threading.Event()

    def start(self) -> None:
        self._stop_event.clear()
        self._worker_thread = threading.Thread(target=self._worker_loop, name="darki-worker", daemon=True)
        self._cleanup_thread = threading.Thread(target=self._cleanup_loop, name="darki-cleanup", daemon=True)
        self._worker_thread.start()
        self._cleanup_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        self._queue.put(None)

    def stats(self) -> dict[str, int]:
        with self._lock:
            active = sum(
                1 for j in self._jobs.values() if j.state in ("fetching", "downloading", "joining", "converting")
            )
            queued = len(self._pending_order)
            stored = sum(1 for j in self._jobs.values() if j.state == "done")
            return {"active_jobs": active, "queued_jobs": queued, "stored_files": stored}

    def enqueue(self, url: str, mode: Literal["video", "audio", "mp3"], height: int | None) -> tuple[Job, int]:
        with self._lock:
            if len(self._pending_order) >= MAX_QUEUED_JOBS:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail={
                        "error_code": "QUEUE_FULL",
                        "message": f"Queue is full ({MAX_QUEUED_JOBS} waiting). Please try again shortly.",
                    },
                )
            job_id = secrets.token_urlsafe(18)
            work_dir = DOWNLOAD_ROOT / job_id
            job = Job(id=job_id, url=url, mode=mode, height=height, work_dir=work_dir)
            self._jobs[job_id] = job
            self._pending_order.append(job_id)
            position = len(self._pending_order)
        self._queue.put(job_id)
        return job, position

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            pos = None
            if job.state == "queued" and job_id in self._pending_order:
                pos = list(self._pending_order).index(job_id) + 1
            return job.to_public(queue_position=pos)

    def get_file(self, job_id: str) -> tuple[Path, str] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return None
            if job.state == "expired":
                raise HTTPException(
                    status_code=410,
                    detail={"error_code": "EXPIRED", "message": "This file expired and was deleted after 15 minutes."},
                )
            if job.state != "done" or not job.file_path or not job.file_path.exists():
                raise HTTPException(
                    status_code=404,
                    detail={"error_code": "FILE_NOT_READY", "message": "File is not ready yet or no longer exists."},
                )
            if job.expires_at and time.time() >= job.expires_at:
                self._delete_job_files(job)
                job.state = "expired"
                raise HTTPException(
                    status_code=410,
                    detail={"error_code": "EXPIRED", "message": "This file expired and was deleted after 15 minutes."},
                )
            return job.file_path, job.filename or job.file_path.name

    def _delete_job_files(self, job: Job) -> None:
        if job.work_dir and job.work_dir.exists() and job.work_dir != DOWNLOAD_ROOT:
            shutil.rmtree(job.work_dir, ignore_errors=True)
        job.file_path = None

    def _cleanup_loop(self) -> None:
        while not self._stop_event.wait(30):
            now = time.time()
            with self._lock:
                to_remove: list[str] = []
                for jid, job in self._jobs.items():
                    if job.state == "done" and job.expires_at and now >= job.expires_at:
                        self._delete_job_files(job)
                        job.state = "expired"
                    if job.state in ("expired", "failed") and job.finished_at and (now - job.finished_at) > max(FILE_TTL_SECONDS, 900) + 600:
                        self._delete_job_files(job)
                        to_remove.append(jid)
                for jid in to_remove:
                    del self._jobs[jid]
            rate_limiter.prune()

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            job_id = self._queue.get()
            if job_id is None:
                break
            with self._lock:
                if job_id in self._pending_order:
                    self._pending_order.remove(job_id)
                job = self._jobs.get(job_id)
                if job is None:
                    continue
                job.state = "fetching"
                job.started_at = time.time()
            try:
                self._run_job(job)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Job %s failed", job.id)
                code, friendly = classify_ytdlp_error(str(exc))
                with self._lock:
                    self._delete_job_files(job)
                    job.state = "failed"
                    job.error_code = code
                    job.error = friendly
                    job.finished_at = time.time()

    def _build_format_selector(self, job: Job) -> str:
        if job.mode in ("audio", "mp3"):
            return "bestaudio/best"
        if job.height:
            h = job.height
            return (
                f"bestvideo[height<={h}]+bestaudio/"
                f"best[height<={h}]/best"
            )
        return "bestvideo+bestaudio/best"

    def _run_job(self, job: Job) -> None:
        job.work_dir.mkdir(parents=True, exist_ok=True)
        outtmpl = str(job.work_dir / "%(title).110B.%(ext)s")

        def progress_hook(d: dict[str, Any]) -> None:
            status_str = d.get("status")
            if status_str == "downloading":
                downloaded = int(d.get("downloaded_bytes") or 0)
                total = d.get("total_bytes") or d.get("total_bytes_estimate")
                total_int = int(total) if total else None
                if downloaded > MAX_FILE_SIZE_BYTES or (total_int and total_int > MAX_FILE_SIZE_BYTES * 1.05):
                    raise yt_dlp.utils.DownloadError(
                        f"File is larger than max-filesize ({MAX_FILE_SIZE_MB} MB)."
                    )
                with self._lock:
                    job.state = "downloading"
                    job.downloaded_bytes = downloaded
                    job.total_bytes = total_int
                    job.speed_bps = d.get("speed")
                    eta = d.get("eta")
                    job.eta_seconds = int(eta) if isinstance(eta, (int, float)) else None
                    if total_int and total_int > 0:
                        job.progress = min(98.0, (downloaded / total_int) * 98.0)
            elif status_str == "finished":
                with self._lock:
                    job.state = "converting" if job.mode == "mp3" else "joining"
                    job.progress = max(job.progress, 98.0)
                    job.eta_seconds = None
                    job.speed_bps = None

        def postprocessor_hook(d: dict[str, Any]) -> None:
            if d.get("status") == "started":
                with self._lock:
                    job.state = "converting" if job.mode == "mp3" else "joining"
                    job.progress = max(job.progress, 98.5)

        def make_opts(merge_format: str | None) -> dict[str, Any]:
            opts = base_ydl_opts()
            opts.update(
                {
                    "format": self._build_format_selector(job),
                    "outtmpl": outtmpl,
                    "max_filesize": MAX_FILE_SIZE_BYTES,
                    "match_filter": reject_live_filter,
                    "progress_hooks": [progress_hook],
                    "postprocessor_hooks": [postprocessor_hook],
                    "restrictfilenames": False,
                }
            )
            if job.mode == "video" and merge_format:
                # Never re-encode video: only remux streams into MP4 (or MKV fallback).
                opts["merge_output_format"] = merge_format
            elif job.mode == "mp3":
                opts["postprocessors"] = [
                    {
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "320",
                    }
                ]
            # For mode == "audio", keep the original codec with zero conversion!
            return opts

        merge_attempt = "mp4" if job.mode == "video" else None
        try:
            info = self._download_with_opts(job, make_opts(merge_attempt))
        except Exception as exc:
            err_text = str(exc).lower()
            # If remuxing to MP4 failed due to codec/container incompatibility, retry with MKV (still no video re-encode).
            if job.mode == "video" and merge_attempt == "mp4" and (
                "could not write header" in err_text
                or "muxer" in err_text
                or "postprocessing" in err_text
                or "not supported in mp4" in err_text
                or "ffmpeg" in err_text
                or "mkv" in err_text
            ):
                logger.info("Job %s MP4 remux failed, retrying with MKV container", job.id)
                shutil.rmtree(job.work_dir, ignore_errors=True)
                job.work_dir.mkdir(parents=True, exist_ok=True)
                info = self._download_with_opts(job, make_opts("mkv"))
            else:
                raise

        final_file = self._locate_output_file(job.work_dir)
        if not final_file:
            raise RuntimeError("Download finished, but no output file was produced.")
        size_bytes = final_file.stat().st_size
        if size_bytes > MAX_FILE_SIZE_BYTES:
            self._delete_job_files(job)
            raise RuntimeError(f"File is larger than max-filesize ({MAX_FILE_SIZE_MB} MB).")

        clean_name = safe_filename(final_file.name)
        now = time.time()
        with self._lock:
            job.title = (info or {}).get("title") or final_file.stem
            job.file_path = final_file
            job.filename = clean_name
            job.size_bytes = size_bytes
            job.container = final_file.suffix.lstrip(".").upper() or "FILE"
            job.progress = 100.0
            job.downloaded_bytes = size_bytes
            job.total_bytes = size_bytes
            job.speed_bps = None
            job.eta_seconds = 0
            job.state = "done"
            job.finished_at = now
            job.expires_at = now + FILE_TTL_SECONDS

    def _download_with_opts(self, job: Job, opts: dict[str, Any]) -> dict[str, Any]:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = extract_media(ydl, job.url, download=False)
            if not info:
                raise RuntimeError("Could not read metadata for this link.")
            if info.get("_type") == "playlist" or info.get("entries") is not None:
                raise RuntimeError("Playlists are not supported. Paste a single video link.")
            live_err = reject_live_filter(info)
            if live_err:
                raise RuntimeError(live_err)
            with self._lock:
                job.title = info.get("title")
                job.state = "downloading"
            return extract_media(ydl, job.url, download=True) or info

    @staticmethod
    def _locate_output_file(work_dir: Path) -> Path | None:
        candidates = [
            p for p in work_dir.iterdir()
            if p.is_file() and not p.name.endswith((".part", ".ytdl", ".temp"))
        ]
        if not candidates:
            return None
        return max(candidates, key=lambda p: p.stat().st_size)


job_manager = JobManager()


# ---------------------------------------------------------------------------
# FastAPI app & routes
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(_app: FastAPI):
    DOWNLOAD_ROOT.mkdir(parents=True, exist_ok=True)
    job_manager.start()
    logger.info(
        "DARKI Grab API started | yt-dlp=%s | max_size=%dMB | ttl=%ds | allowed_origins=%s",
        yt_dlp.version.__version__,
        MAX_FILE_SIZE_MB,
        FILE_TTL_SECONDS,
        ALLOWED_ORIGINS,
    )
    yield
    job_manager.stop()


app = FastAPI(title="DARKI Grab API", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type", "X-App-Key", "Authorization"],
    expose_headers=["Content-Disposition"],
)


@app.middleware("http")
async def global_rate_limit_middleware(request: Request, call_next):
    if request.method != "OPTIONS" and request.url.path != "/api/health":
        try:
            rate_limiter.check(f"global:{client_ip(request)}", GLOBAL_RATE_LIMIT)
        except HTTPException as exc:
            return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


class InfoRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)


class CreateJobRequest(BaseModel):
    url: str = Field(..., min_length=4, max_length=2048)
    quality_id: str | None = Field(default=None, max_length=64)
    mode: Literal["video", "audio", "mp3"] | None = None
    height: int | None = Field(default=None, ge=144, le=4320)


@app.get("/api/health")
def health() -> dict[str, Any]:
    stats = job_manager.stats()
    return {
        "status": "ok",
        "yt_dlp_version": yt_dlp.version.__version__,
        "uptime_seconds": int(time.time() - STARTED_AT),
        "max_file_size_mb": MAX_FILE_SIZE_MB,
        "file_ttl_minutes": round(FILE_TTL_SECONDS / 60),
        "deno_available": bool(shutil.which("deno")),
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
        **stats,
    }


@app.post("/api/info", dependencies=[Depends(require_app_key)])
def get_info(payload: InfoRequest, request: Request) -> dict[str, Any]:
    rate_limiter.check(f"info:{client_ip(request)}", INFO_RATE_LIMIT)
    url = validate_url(payload.url)

    opts = base_ydl_opts()
    opts["skip_download"] = True

    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = extract_media(ydl, url, download=False)
    except Exception as exc:  # noqa: BLE001
        code, friendly = classify_ytdlp_error(str(exc))
        http_status = 429 if code in ("BOT_CHECK", "YOUTUBE_RATE_LIMITED") else 400
        raise HTTPException(
            status_code=http_status,
            detail={"error_code": code, "message": friendly},
        ) from exc

    if not info:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "NOT_FOUND", "message": "Could not fetch video information for this link."},
        )
    if info.get("_type") == "playlist" or info.get("entries") is not None:
        raise HTTPException(
            status_code=400,
            detail={"error_code": "PLAYLIST_NOT_ALLOWED", "message": "Playlists are not supported. Paste a single video link."},
        )
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise HTTPException(
            status_code=400,
            detail={"error_code": "LIVE_NOT_ALLOWED", "message": "Live streams and upcoming premieres are not supported."},
        )

    qualities, audio_options = build_quality_list(info)
    return {
        "url": url,
        "title": info.get("title") or "Untitled",
        "thumbnail": info.get("thumbnail"),
        "duration": info.get("duration"),
        "uploader": info.get("uploader") or info.get("channel"),
        "extractor": info.get("extractor_key") or info.get("extractor"),
        "max_file_size_bytes": MAX_FILE_SIZE_BYTES,
        "max_file_size_mb": MAX_FILE_SIZE_MB,
        "qualities": qualities,
        "audio_options": audio_options,
    }


def parse_job_selection(payload: CreateJobRequest) -> tuple[Literal["video", "audio", "mp3"], int | None]:
    if payload.quality_id:
        qid = payload.quality_id.strip().lower()
        if qid == "audio:original":
            return "audio", None
        if qid.startswith("mp3"):
            return "mp3", None
        if qid == "video:best":
            return "video", None
        if qid.startswith("video:"):
            try:
                height = int(qid.split(":", 1)[1])
                if 144 <= height <= 4320:
                    return "video", height
            except ValueError:
                pass
        raise HTTPException(
            status_code=400,
            detail={"error_code": "INVALID_QUALITY", "message": "Selected quality option is invalid."},
        )
    if payload.mode:
        return payload.mode, (payload.height if payload.mode == "video" else None)
    return "video", None


@app.post("/api/jobs", dependencies=[Depends(require_app_key)])
def create_job(payload: CreateJobRequest, request: Request) -> dict[str, Any]:
    rate_limiter.check(f"job:{client_ip(request)}", JOB_RATE_LIMIT)
    url = validate_url(payload.url)
    mode, height = parse_job_selection(payload)

    job, position = job_manager.enqueue(url=url, mode=mode, height=height)
    return {
        "job_id": job.id,
        "state": job.state,
        "queue_position": position,
        "mode": job.mode,
        "height": job.height,
        "max_file_size_mb": MAX_FILE_SIZE_MB,
        "file_ttl_minutes": round(FILE_TTL_SECONDS / 60),
    }


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    data = job_manager.get(job_id)
    if data is None:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "JOB_NOT_FOUND", "message": "Job not found or already cleaned up."},
        )
    return data


@app.get("/api/jobs/{job_id}/file")
def download_job_file(job_id: str) -> FileResponse:
    result = job_manager.get_file(job_id)
    if result is None:
        raise HTTPException(
            status_code=404,
            detail={"error_code": "JOB_NOT_FOUND", "message": "Job not found or already cleaned up."},
        )
    file_path, filename = result
    return FileResponse(
        path=str(file_path),
        filename=filename,
        media_type="application/octet-stream",
    )


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8000"))
    uvicorn.run("app:app", host="0.0.0.0", port=port, workers=1)
