"""Y Downloader backend — FastAPI + yt-dlp.

Endpoints:
  GET /                              health check
  GET /api/info?url=<video url>      title / thumbnail / duration / available heights
  GET /api/download?url=&quality=    streams the file back as an attachment
      quality: best | 1080 | 720 | 480 | mp3

Only download your own videos or videos you have permission to download.
"""
import base64
import binascii
import contextlib
import os
import re
import shutil
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask
import yt_dlp

app = FastAPI(title="Y Downloader Backend", version="1.0.0")

# The Netlify frontend is on a different origin, so CORS must be open.
# Set CORS_ORIGINS=https://your-site.netlify.app to lock it down.
_origins = os.environ.get("CORS_ORIGINS", "*").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in _origins if o.strip()],
    allow_methods=["GET"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "Content-Length"],
)

MAX_FILE_MB = int(os.environ.get("MAX_FILE_MB", "500"))

# Hosts yt-dlp is allowed to fetch from (SSRF guard). Override with
# ALLOWED_HOSTS=example.com,other.com  (use "*" to allow everything).
_DEFAULT_HOSTS = (
    "youtube.com,youtu.be,youtube-nocookie.com,music.youtube.com,"
    "facebook.com,fb.watch,instagram.com,tiktok.com,x.com,twitter.com,"
    "vimeo.com,dailymotion.com"
)
ALLOWED_HOSTS = [h.strip().lower() for h in
                 os.environ.get("ALLOWED_HOSTS", _DEFAULT_HOSTS).split(",") if h.strip()]


def check_url(url: str) -> str:
    url = (url or "").strip()
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise HTTPException(400, "সঠিক http/https লিংক দিন / Invalid URL")
    host = p.hostname.lower()
    if "*" not in ALLOWED_HOSTS and not any(
            host == h or host.endswith("." + h) for h in ALLOWED_HOSTS):
        raise HTTPException(400, f"এই সাইট সাপোর্ট করে না: {host} / Unsupported host: {host}")
    return url


# YouTube cookies (optional): datacenter IPs (Render) often hit YouTube's
# "Sign in to confirm you're not a bot" check. Supplying a cookies.txt from
# a spare logged-in account usually fixes it. Two ways, checked in order:
#   YT_COOKIES_B64   base64 of the whole cookies.txt (Render env var)
#   YT_COOKIES_FILE  path to a cookies.txt (e.g. a Render Secret File)
# Never commit cookies to git — they are a login session.
#
# Cookie rotation: YouTube rotates session cookies and yt-dlp rewrites the
# cookiefile it is given. Sharing one file across concurrent requests (or
# reusing a copy yt-dlp already rotated) can leave it half-written/stale,
# which surfaces as "The page needs to be reloaded". So keep only the
# original bytes in memory and hand every attempt its own fresh private
# copy, deleted afterwards.
_COOKIE_DATA: bytes | None = None
_COOKIE_DATA_RESOLVED = False


def cookie_data() -> bytes | None:
    global _COOKIE_DATA, _COOKIE_DATA_RESOLVED
    if _COOKIE_DATA_RESOLVED:
        return _COOKIE_DATA
    _COOKIE_DATA_RESOLVED = True
    data: bytes | None = None
    b64 = os.environ.get("YT_COOKIES_B64", "").strip()
    if b64:
        try:
            data = base64.b64decode("".join(b64.split()), validate=True)
        except (binascii.Error, ValueError):
            data = None  # bad value: run without cookies, health shows it
    if data is None:
        src = os.environ.get("YT_COOKIES_FILE", "").strip()
        if src and Path(src).is_file():
            data = Path(src).read_bytes()
    _COOKIE_DATA = data or None
    return _COOKIE_DATA


@contextlib.contextmanager
def fresh_cookiefile():
    """Yield a fresh private cookiefile copy for one yt-dlp attempt."""
    data = cookie_data()
    if not data:
        yield None
        return
    fd, path = tempfile.mkstemp(prefix="yt-cookies-", suffix=".txt")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except Exception:
        Path(path).unlink(missing_ok=True)
        yield None
        return
    try:
        yield path
    finally:
        Path(path).unlink(missing_ok=True)


# YouTube sometimes answers one player client with "The page needs to be
# reloaded" / a bot check while another client works. Retry YouTube URLs
# through alternate player clients, each with a fresh cookie copy.
# None = yt-dlp defaults (tried first, unchanged behaviour).
_YT_CLIENT_ATTEMPTS: list[list[str] | None] = [
    None,
    ["android", "ios", "web"],
    ["ios", "mweb", "web"],
    ["tv", "web_safari", "android_vr"],
    ["web"],
]

_RETRYABLE_HINTS = (
    "page needs to be reloaded",
    "sign in to confirm",
    "not a bot",
    "requested format is not available",
    "unable to extract",
    "failed to extract",
    "http error 403",
    "http error 429",
    "player response",
    "this video is unavailable",
)


def is_youtube(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "youtu.be" or host.endswith(
        ("youtube.com", "youtube-nocookie.com"))


def client_attempts(url: str) -> list[list[str] | None]:
    return _YT_CLIENT_ATTEMPTS if is_youtube(url) else [None]


# PO Token provider (bgutil): a localhost sidecar in the same container
# (see Dockerfile/start.sh) that generates proof-of-origin tokens so
# yt-dlp traffic looks more legitimate. It does NOT guarantee bypassing
# IP-based bot checks — cookies may still be needed on datacenter IPs.
# POT_PROVIDER_URL="" disables it; default matches start.sh.
POT_PROVIDER_URL = os.environ.get(
    "POT_PROVIDER_URL", "http://127.0.0.1:4416").strip().rstrip("/")


def pot_provider_up() -> bool:
    if not POT_PROVIDER_URL:
        return False
    try:
        with urllib.request.urlopen(
                f"{POT_PROVIDER_URL}/ping", timeout=1) as resp:
            return resp.status == 200
    except Exception:
        return False


def is_retryable(exc: Exception) -> bool:
    msg = str(exc).lower()
    return any(hint in msg for hint in _RETRYABLE_HINTS)


@contextlib.contextmanager
def attempt_opts(player_clients: list[str] | None, extra: dict | None = None,
                 youtube: bool = False):
    """yt-dlp opts for one attempt: fresh cookies + optional player clients."""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
        "extractor_retries": 3,
        "fragment_retries": 3,
        "max_filesize": MAX_FILE_MB * 1024 * 1024,
    }
    extractor_args: dict = {}
    if player_clients:
        extractor_args["youtube"] = {"player_client": player_clients}
    if youtube and POT_PROVIDER_URL:
        # bgutil plugin reads the provider URL from this extractor arg.
        extractor_args["youtubepot-bgutilhttp"] = {
            "base_url": [POT_PROVIDER_URL]}
    if extractor_args:
        opts["extractor_args"] = extractor_args
    if extra:
        opts.update(extra)
    with fresh_cookiefile() as cf:
        if cf:
            opts["cookiefile"] = cf
        yield opts


def format_selector(quality: str) -> str:
    if quality == "mp3":
        return "bestaudio/best"
    if quality in ("1080", "720", "480"):
        h = quality
        # Prefer H.264 (avc1) video + m4a audio so the merged MP4 plays
        # everywhere and is editing-friendly; fall back gracefully.
        return (
            f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/"
            f"bv*[height<={h}]+ba/"
            f"b[height<={h}]/bv*+ba/b"
        )
    return "bv*[vcodec^=avc1]+ba[ext=m4a]/bv*+ba/b"


@app.get("/")
def health():
    return {"ok": True, "service": "y-downloader-backend",
            "yt_dlp": yt_dlp.version.__version__,
            "cookies": cookie_data() is not None,
            "pot_provider": pot_provider_up()}


def error_hint(msg: str) -> str:
    low = msg.lower()
    if "page needs to be reloaded" in low:
        return (" YouTube কুকি/সেশন ঘুরিয়ে দিয়েছে (cookie rotation) — "
                "সব player client দিয়ে চেষ্টা করা হয়েছে; তবু হলে নতুন করে "
                "cookies.txt export করে YT_COOKIES_B64 আপডেট করুন।")
    if "sign in to confirm" in low or "bot" in low:
        return (" YouTube সার্ভারের IP ব্লক করেছে (bot check) — "
                "কুকি বসানো না থাকলে YT_COOKIES_B64 বসান, "
                "বসানো থাকলে কুকির মেয়াদ শেষ হতে পারে, নতুন কুকি দিন।")
    return ""


@app.get("/api/info")
def info(url: str = Query(...)):
    url = check_url(url)
    attempts = client_attempts(url)
    data = None
    last_exc: Exception | None = None
    for i, clients in enumerate(attempts):
        try:
            with attempt_opts(clients, {"skip_download": True},
                              youtube=is_youtube(url)) as opts:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    data = ydl.extract_info(url, download=False)
            break
        except yt_dlp.utils.DownloadError as e:
            last_exc = e
            if i == len(attempts) - 1 or not is_retryable(e):
                break
    if data is None:
        msg = str(last_exc) if last_exc else "unknown error"
        raise HTTPException(
            502, f"তথ্য পাওয়া যায়নি / Could not fetch info: {msg[:300]}"
                 f"{error_hint(msg)}")
    if data.get("_type") == "playlist" and data.get("entries"):
        data = data["entries"][0]
    heights = sorted({f["height"] for f in data.get("formats", [])
                      if f.get("height") and f.get("vcodec") not in (None, "none")},
                     reverse=True)
    return JSONResponse({
        "title": data.get("title"),
        "uploader": data.get("uploader") or data.get("channel"),
        "duration": data.get("duration"),
        "thumbnail": data.get("thumbnail"),
        "heights": heights,
        "extractor": data.get("extractor_key"),
    })


@app.get("/api/download")
def download(url: str = Query(...), quality: str = Query("best")):
    url = check_url(url)
    quality = quality.lower().strip()
    if quality not in ("best", "1080", "720", "480", "mp3"):
        raise HTTPException(400, "quality হতে হবে best/1080/720/480/mp3")

    attempts = client_attempts(url)
    tmpdir: str | None = None
    filepath: Path | None = None
    last_exc: Exception | None = None
    for i, clients in enumerate(attempts):
        # Fresh tmpdir + fresh cookie copy per attempt: a failed attempt's
        # partial files / rotated cookies must not poison the next client.
        tmpdir = tempfile.mkdtemp(prefix="ydl-")
        extra = {
            "format": format_selector(quality),
            "outtmpl": str(Path(tmpdir) / "%(title).80s.%(ext)s"),
            "merge_output_format": "mp4",
            "windowsfilenames": True,
        }
        if quality == "mp3":
            extra["postprocessors"] = [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }]
        try:
            with attempt_opts(clients, extra,
                              youtube=is_youtube(url)) as opts:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    data = ydl.extract_info(url, download=True)
                    if data.get("_type") == "playlist" and data.get("entries"):
                        data = data["entries"][0]
                    filepath = Path(ydl.prepare_filename(data))
                    if quality == "mp3":
                        filepath = filepath.with_suffix(".mp3")
                    elif not filepath.exists():
                        # Merged output may have a different extension.
                        files = [p for p in Path(tmpdir).iterdir() if p.is_file()]
                        if not files:
                            raise HTTPException(
                                502, "ফাইল তৈরি হয়নি / No file produced")
                        filepath = max(files, key=lambda p: p.stat().st_size)
            break
        except HTTPException:
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise
        except yt_dlp.utils.DownloadError as e:
            shutil.rmtree(tmpdir, ignore_errors=True)
            tmpdir, filepath, last_exc = None, None, e
            if i == len(attempts) - 1 or not is_retryable(e):
                msg = str(e)
                raise HTTPException(
                    502, f"ডাউনলোড হয়নি / Download failed: {msg[:300]}"
                         f"{error_hint(msg)}")
        except Exception as e:  # noqa: BLE001
            shutil.rmtree(tmpdir, ignore_errors=True)
            raise HTTPException(
                500, f"সার্ভার সমস্যা / Server error: {str(e)[:300]}")

    if (tmpdir is None or filepath is None or not filepath.exists()
            or filepath.stat().st_size == 0):
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)
        msg = str(last_exc) if last_exc else "ফাইল পাওয়া যায়নি / File not found"
        raise HTTPException(502, f"ডাউনলোড হয়নি / Download failed: {msg[:300]}"
                                 f"{error_hint(msg)}")

    safe_name = re.sub(r'[\\/:*?"<>|]+', " ", filepath.name).strip() or "y-downloader.mp4"
    media = "audio/mpeg" if quality == "mp3" else "video/mp4"
    # FileResponse streams the file in chunks; temp dir is removed afterwards.
    return FileResponse(
        filepath, media_type=media, filename=safe_name,
        background=BackgroundTask(shutil.rmtree, tmpdir, ignore_errors=True),
    )
