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
import os
import re
import shutil
import tempfile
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
_COOKIEFILE: str | None = None
_COOKIEFILE_RESOLVED = False


def cookiefile() -> str | None:
    """Materialise cookies into a private writable temp file (yt-dlp
    rewrites the cookiefile, so the source must not be used in place).
    Returns the path, or None when no cookies are configured."""
    global _COOKIEFILE, _COOKIEFILE_RESOLVED
    if _COOKIEFILE_RESOLVED:
        return _COOKIEFILE
    _COOKIEFILE_RESOLVED = True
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
    if not data:
        return None
    fd, path = tempfile.mkstemp(prefix="yt-cookies-", suffix=".txt")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
    except Exception:
        Path(path).unlink(missing_ok=True)
        return None
    _COOKIEFILE = path
    return path


def base_opts() -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
        "max_filesize": MAX_FILE_MB * 1024 * 1024,
    }
    cf = cookiefile()
    if cf:
        opts["cookiefile"] = cf
    return opts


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
            "cookies": cookiefile() is not None}


@app.get("/api/info")
def info(url: str = Query(...)):
    url = check_url(url)
    try:
        with yt_dlp.YoutubeDL({**base_opts(), "skip_download": True}) as ydl:
            data = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        raise HTTPException(502, f"তথ্য পাওয়া যায়নি / Could not fetch info: {str(e)[:300]}")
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

    tmpdir = tempfile.mkdtemp(prefix="ydl-")
    opts = {
        **base_opts(),
        "format": format_selector(quality),
        "outtmpl": str(Path(tmpdir) / "%(title).80s.%(ext)s"),
        "merge_output_format": "mp4",
        "windowsfilenames": True,
    }
    if quality == "mp3":
        opts["postprocessors"] = [{
            "key": "FFmpegExtractAudio",
            "preferredcodec": "mp3",
            "preferredquality": "192",
        }]
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            data = ydl.extract_info(url, download=True)
            if data.get("_type") == "playlist" and data.get("entries"):
                data = data["entries"][0]
            filepath = Path(ydl.prepare_filename(data))
            if quality == "mp3":
                filepath = filepath.with_suffix(".mp3")
            elif not filepath.exists():
                # Merged output may have a different extension than predicted.
                files = [p for p in Path(tmpdir).iterdir() if p.is_file()]
                if not files:
                    raise HTTPException(502, "ফাইল তৈরি হয়নি / No file produced")
                filepath = max(files, key=lambda p: p.stat().st_size)
    except HTTPException:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise
    except yt_dlp.utils.DownloadError as e:
        shutil.rmtree(tmpdir, ignore_errors=True)
        msg = str(e)
        hint = ""
        if "Sign in to confirm" in msg or "bot" in msg.lower():
            hint = (" YouTube সার্ভারের IP ব্লক করেছে (bot check) — "
                    "কুকি বসানো না থাকলে YT_COOKIES_B64 বসান, "
                    "বসানো থাকলে কুকির মেয়াদ শেষ হতে পারে, নতুন কুকি দিন।")
        raise HTTPException(502, f"ডাউনলোড হয়নি / Download failed: {msg[:300]}{hint}")
    except Exception as e:  # noqa: BLE001
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise HTTPException(500, f"সার্ভার সমস্যা / Server error: {str(e)[:300]}")

    if not filepath.exists() or filepath.stat().st_size == 0:
        shutil.rmtree(tmpdir, ignore_errors=True)
        raise HTTPException(502, "ফাইল পাওয়া যায়নি / File not found after download")

    safe_name = re.sub(r'[\\/:*?"<>|]+', " ", filepath.name).strip() or "y-downloader.mp4"
    media = "audio/mpeg" if quality == "mp3" else "video/mp4"
    # FileResponse streams the file in chunks; temp dir is removed afterwards.
    return FileResponse(
        filepath, media_type=media, filename=safe_name,
        background=BackgroundTask(shutil.rmtree, tmpdir, ignore_errors=True),
    )
