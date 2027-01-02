import os
import re
import shutil
import tempfile
import time
from urllib.parse import parse_qs, urlparse
from uuid import uuid4

from yt_dlp import YoutubeDL

from app.clients import LlmClient, MUSIC_DIR, NavidromeClient, PROXY_URL
from app.lyrics import resolve_single_lyrics
from app.profiles import index_single_file
from app.tags import propose_tags_for_tracks, read_track_info, write_track_tags
from app.watcher import mark_file_seen

YOUTUBE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,32}$")
SAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _base_ydl_opts() -> dict:
    opts = {
        "format": "bestaudio/best",
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": 15,
        "retries": 2,
        "extractor_retries": 1,
        "fragment_retries": 2,
        "noplaylist": True,
    }
    if PROXY_URL:
        opts["proxy"] = PROXY_URL
    return opts


def clean_youtube_url(url: str) -> str:
    parsed = urlparse(url.strip())
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/")
    video_id = None
    if host in {"youtube.com", "m.youtube.com", "music.youtube.com", "youtube-nocookie.com"}:
        if path == "/watch":
            values = parse_qs(parsed.query).get("v")
            video_id = values[0] if values else None
        elif path.startswith(("/shorts/", "/live/", "/embed/", "/v/")):
            parts = path.split("/")
            video_id = parts[2] if len(parts) > 2 else None
    elif host == "youtu.be":
        parts = parsed.path.lstrip("/").split("/")
        video_id = parts[0] if parts else None
    if video_id and YOUTUBE_ID_RE.fullmatch(video_id):
        return f"https://www.youtube.com/watch?v={video_id}"
    return url.strip()


def search_youtube(query: str, limit: int = 5) -> list[dict]:
    opts = _base_ydl_opts()
    opts.update({"extract_flat": True, "skip_download": True})
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit}:{query.strip()}", download=False)
    results = []
    for entry in (info or {}).get("entries") or []:
        vid = entry.get("id")
        if not vid:
            continue
        results.append({
            "id": str(vid),
            "title": str(entry.get("title") or vid),
            "channel": str(entry.get("channel") or entry.get("uploader") or ""),
            "duration": int(entry.get("duration") or 0),
            "url": str(entry.get("url") or f"https://www.youtube.com/watch?v={vid}"),
        })
    return results[:limit]


def _sanitize_name(raw: str) -> str:
    cleaned = SAFE_FILENAME_RE.sub("", raw).strip(" .")
    return cleaned[:160] or f"track_{uuid4().hex[:8]}"


def download_and_tag(url: str, llm: LlmClient, nd: NavidromeClient, progress_cb=None) -> dict:
    clean_url = clean_youtube_url(url)
    tmpdir = tempfile.mkdtemp(prefix="navicloud_dl_")
    try:
        if progress_cb:
            progress_cb(10, 0, 100, "скачиваю аудио с YouTube")

        def hook(data):
            if not progress_cb:
                return
            if data.get("status") == "downloading":
                total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
                got = data.get("downloaded_bytes") or 0
                if total > 0:
                    pct = min(65, 10 + int(got * 55 / total))
                    progress_cb(pct, got, total, "скачиваю аудио")
            elif data.get("status") == "finished":
                progress_cb(68, 100, 100, "конвертирую в MP3 320 kbps")

        audio_file = None
        info = None
        last_exc = None
        for attempt in range(3):
            try:
                opts = _base_ydl_opts()
                opts.update({
                    "outtmpl": os.path.join(tmpdir, "%(title)s.%(ext)s"),
                    "postprocessors": [{
                        "key": "FFmpegExtractAudio",
                        "preferredcodec": "mp3",
                        "preferredquality": "320",
                    }],
                    "progress_hooks": [hook],
                })
                with YoutubeDL(opts) as ydl:
                    info = ydl.extract_info(clean_url, download=True)
                    requested = (info or {}).get("requested_downloads") or []
                    audio_file = requested[0].get("filepath") if requested else None
                    if not audio_file or not os.path.exists(audio_file):
                        for name in os.listdir(tmpdir):
                            if name.endswith(".mp3"):
                                audio_file = os.path.join(tmpdir, name)
                                break
                if audio_file and os.path.exists(audio_file):
                    break
            except Exception as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(1.5)
        if not audio_file or not os.path.exists(audio_file):
            raise last_exc if last_exc else RuntimeError("Не удалось скачать аудио")

        if progress_cb:
            progress_cb(75, 0, 0, "нейронка чистит теги и ищет обложку")

        track_info = read_track_info(audio_file, tmpdir)
        if not track_info["title"] and info:
            track_info["title"] = str(info.get("title") or "")
        if not track_info["artist"] and info:
            track_info["artist"] = str(info.get("artist") or info.get("channel") or "")

        proposals = propose_tags_for_tracks([track_info], llm, only_needed=False)
        final_artist = track_info["artist"]
        final_title = track_info["title"]
        final_album = ""
        if proposals:
            p = proposals[0]
            write_track_tags(p)
            final_artist = p["new_artist"]
            final_title = p["new_title"]
            final_album = p["new_album"]

        base_name = _sanitize_name(f"{final_artist} - {final_title}" if final_artist and final_title else os.path.splitext(os.path.basename(audio_file))[0])
        dest_name = f"{base_name}.mp3"
        dest_path = os.path.join(MUSIC_DIR, dest_name)
        if os.path.exists(dest_path):
            dest_name = f"{base_name} ({uuid4().hex[:4]}).mp3"
            dest_path = os.path.join(MUSIC_DIR, dest_name)

        part_path = os.path.join(MUSIC_DIR, f".{uuid4().hex}.part")
        shutil.copy2(audio_file, part_path)
        os.replace(part_path, dest_path)
        mark_file_seen(dest_path)

        if final_artist and final_title:
            if progress_cb:
                progress_cb(88, 0, 0, "ищу текст песни")
            try:
                resolve_single_lyrics(
                    artist=final_artist,
                    title=final_title,
                    llm=llm,
                    whisper=None,
                    file_path=dest_path,
                    album=final_album or None,
                    duration=track_info.get("duration") or None,
                    use_whisper=False,
                    save_to_disk=True,
                )
            except Exception:
                pass
        mark_file_seen(dest_path)

        try:
            index_single_file(dest_path, llm)
        except Exception:
            pass

        if progress_cb:
            progress_cb(95, 0, 0, "запускаю скан Navidrome")
        nd.start_scan(full=False)

        return {
            "filename": dest_name,
            "artist": final_artist,
            "title": final_title,
            "album": final_album,
        }
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
