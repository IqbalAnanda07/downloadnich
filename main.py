import os
import re
import shutil
import tempfile
from urllib.parse import urlparse

import yt_dlp
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address
from starlette.background import BackgroundTask

limiter = Limiter(key_func=get_remote_address)
app = FastAPI(title="DownloadNich API")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Hanya izinkan domain sosial media resmi (keamanan anti-SSRF)
ALLOWED_BASE_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "tiktok.com",
    "tiktokv.com",
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "threads.net",
    "threads.com",
    "x.com",
    "twitter.com",
)


class DownloadRequest(BaseModel):
    url: str
    format: str = "mp4"


def is_valid_social_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            return False
        host = parsed.hostname.lower()
        return any(host == d or host.endswith("." + d) for d in ALLOWED_BASE_DOMAINS)
    except Exception:
        return False


@app.get("/")
def serve_home():
    return FileResponse("index.html")


@app.post("/api/download")
@limiter.limit("6/minute")
def download_video(request: Request, data: DownloadRequest):
    url = data.url.strip()
    fmt = data.format.lower()

    if fmt not in ("mp4", "mp3"):
        raise HTTPException(status_code=400, detail="Format hanya mendukung MP4 atau MP3.")

    if not is_valid_social_url(url):
        raise HTTPException(
            status_code=400,
            detail="URL tidak valid atau platform tidak didukung.",
        )

    temp_dir = tempfile.mkdtemp()
    max_size_bytes = 150 * 1024 * 1024  # Batas 150MB

    if fmt == "mp3":
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": os.path.join(temp_dir, "%(title).80s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "max_filesize": max_size_bytes,
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "mp3",
                    "preferredquality": "192",
                }
            ],
        }
    else:
        ydl_opts = {
            "format": "bestvideo[vcodec^=avc1][ext=mp4]+bestaudio[ext=m4a]/bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/bv*+ba/b",
            "format_sort": ["res:1080", "vcodec:h264", "acodec:aac"],
            "merge_output_format": "mp4",
            "outtmpl": os.path.join(temp_dir, "%(title).80s.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "max_filesize": max_size_bytes,
        }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])

        files = os.listdir(temp_dir)
        if not files:
            raise HTTPException(status_code=500, detail="Gagal memproses file media.")

        target_file = next((f for f in files if f.endswith(f".{fmt}")), files[0])
        file_path = os.path.join(temp_dir, target_file)
        safe_filename = re.sub(r"[^a-zA-Z0-9._ -]", "_", target_file)
        media_type = "audio/mpeg" if fmt == "mp3" else "video/mp4"

        return FileResponse(
            path=file_path,
            filename=safe_filename,
            media_type=media_type,
            background=BackgroundTask(shutil.rmtree, temp_dir, ignore_errors=True),
        )

    except yt_dlp.utils.DownloadError as e:
        shutil.rmtree(temp_dir, ignore_errors=True)
        err_msg = str(e).lower()
        if "larger than max-filesize" in err_msg:
            raise HTTPException(status_code=400, detail="Ukuran video melebihi batas 150MB.")
        if "login" in err_msg or "cookies" in err_msg or "sign in" in err_msg:
            raise HTTPException(
                status_code=400,
                detail="Platform meminta login/verifikasi dari IP server ini (tidak bisa diambil tanpa akun).",
            )
        raise HTTPException(
            status_code=400,
            detail="Video gagal diambil (mungkin private, dihapus, atau diblokir oleh platform).",
        )
    except HTTPException:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise
    except Exception:
        shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail="Terjadi kesalahan pada server.")
