import io
import os
import re
from concurrent.futures import ThreadPoolExecutor

from mutagen import File as MutagenFile
from mutagen.flac import FLAC, Picture
from mutagen.id3 import APIC, ID3, ID3NoHeaderError, TALB, TCON, TDRC, TIT2, TPE1, TPE2, USLT
from mutagen.mp4 import MP4, MP4Cover
from PIL import Image

from app.clients import LlmClient, MUSIC_DIR, PROXY_URL, lookup_track_metadata, make_http_client

AUDIO_EXTENSIONS = {
    ".mp3", ".flac", ".m4a", ".m4b", ".ogg", ".oga", ".opus", ".wav", ".aac",
}

JUNK_HINT_RE = re.compile(
    r"\[[^\]]*(?:net|ru|com|org|mp3|muzfunk|zaycev|hitmo|kissvk)[^\]]*\]"
    r"|\((?:премьера|клип|официальн|хитяра|альбом|official|video|audio|lyric|hd|hq|mv)[^)]*\)"
    r"|#\w+|\s[–—]\s|^\s*[a-z0-9]+-[a-z0-9-]+\s*$",
    re.IGNORECASE,
)


def list_audio_files(music_dir: str = MUSIC_DIR) -> list[str]:
    result = []
    for root, _, names in os.walk(music_dir):
        for name in sorted(names):
            if name.startswith("."):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext in AUDIO_EXTENSIONS:
                result.append(os.path.join(root, name))
    result.sort()
    return result


def read_track_info(file_path: str, music_dir: str = MUSIC_DIR) -> dict:
    rel = os.path.relpath(file_path, music_dir)
    ext = os.path.splitext(file_path)[1].lower()
    info = {
        "path": file_path,
        "rel_path": rel,
        "filename": os.path.basename(file_path),
        "title": "",
        "artist": "",
        "album": "",
        "year": "",
        "genre": "",
        "has_cover": False,
        "has_lyrics": False,
        "duration": 0,
    }
    lrc_path = os.path.splitext(file_path)[0] + ".lrc"
    if os.path.isfile(lrc_path) and os.path.getsize(lrc_path) > 20:
        info["has_lyrics"] = True

    try:
        audio = MutagenFile(file_path)
    except Exception:
        return info
    if audio is None:
        return info

    if getattr(audio, "info", None) and getattr(audio.info, "length", None):
        info["duration"] = int(round(audio.info.length))

    tags = audio.tags
    if not tags:
        return info

    if ext == ".mp3" or isinstance(tags, ID3):
        info["title"] = str(tags.get("TIT2", "")).strip()
        info["artist"] = str(tags.get("TPE1", "")).strip()
        info["album"] = str(tags.get("TALB", "")).strip()
        year_raw = str(tags.get("TDRC", "") or tags.get("TYER", "")).strip()
        info["year"] = year_raw[:4] if len(year_raw) >= 4 and year_raw[:4].isdigit() else ""
        info["genre"] = str(tags.get("TCON", "")).strip()
        info["has_cover"] = any(k.startswith("APIC") for k in tags.keys())
        if any(k.startswith("USLT") and str(tags[k]).strip() for k in tags.keys()):
            info["has_lyrics"] = True
    elif ext in {".m4a", ".m4b"} or isinstance(audio, MP4):
        def first(key):
            v = tags.get(key)
            return str(v[0]).strip() if v else ""
        info["title"] = first("\xa9nam")
        info["artist"] = first("\xa9ART")
        info["album"] = first("\xa9alb")
        y = first("\xa9day")
        info["year"] = y[:4] if len(y) >= 4 and y[:4].isdigit() else ""
        info["genre"] = first("\xa9gen")
        info["has_cover"] = bool(tags.get("covr"))
        if first("\xa9lyr"):
            info["has_lyrics"] = True
    else:
        def vfirst(key):
            v = tags.get(key)
            if isinstance(v, list) and v:
                return str(v[0]).strip()
            return str(v).strip() if v else ""
        info["title"] = vfirst("title")
        info["artist"] = vfirst("artist")
        info["album"] = vfirst("album")
        y = vfirst("date") or vfirst("year")
        info["year"] = y[:4] if len(y) >= 4 and y[:4].isdigit() else ""
        info["genre"] = vfirst("genre")
        if isinstance(audio, FLAC) and audio.pictures:
            info["has_cover"] = True
        elif tags.get("metadata_block_picture"):
            info["has_cover"] = True
        if vfirst("lyrics") or vfirst("unsyncedlyrics"):
            info["has_lyrics"] = True

    return info


def read_existing_lyrics(file_path: str) -> tuple[str, bool]:
    lrc_path = os.path.splitext(file_path)[0] + ".lrc"
    if os.path.isfile(lrc_path):
        try:
            text = open(lrc_path, encoding="utf-8", errors="ignore").read().strip()
            if text:
                synced = bool(re.search(r"\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]", text))
                return text, synced
        except OSError:
            pass
    try:
        audio = MutagenFile(file_path)
        tags = audio.tags if audio else None
        if not tags:
            return "", False
        ext = os.path.splitext(file_path)[1].lower()
        if ext == ".mp3" or isinstance(tags, ID3):
            for k in tags.keys():
                if k.startswith("USLT"):
                    val = str(getattr(tags[k], "text", "") or "").strip()
                    if val:
                        return val, bool(re.search(r"\[\d{1,2}:\d{2}", val))
        elif ext in {".m4a", ".m4b"} or isinstance(audio, MP4):
            v = tags.get("\xa9lyr")
            if v and str(v[0]).strip():
                val = str(v[0]).strip()
                return val, bool(re.search(r"\[\d{1,2}:\d{2}", val))
        else:
            for key in ("lyrics", "unsyncedlyrics"):
                v = tags.get(key)
                if v:
                    val = str(v[0] if isinstance(v, list) else v).strip()
                    if val:
                        return val, bool(re.search(r"\[\d{1,2}:\d{2}", val))
    except Exception:
        pass
    return "", False


def needs_cleanup(info: dict) -> bool:
    if not info["title"] or not info["artist"]:
        return True
    if not info["album"] or not info["year"] or not info["genre"] or not info["has_cover"]:
        return True
    for field in (info["title"], info["artist"], info["album"]):
        if JUNK_HINT_RE.search(field):
            return True
    if " - " in info["title"] and (not info["artist"] or info["artist"].lower() in info["title"].lower()):
        return True
    return False


TAG_SYSTEM_PROMPT = (
    "Ты эксперт по музыкальным метаданным (русский и зарубежный рэп, рок, поп, электроника). "
    "Тебе дают список аудиофайлов с именем файла и текущими тегами. "
    "Для КАЖДОГО трека верни чистые правильные метаданные:\n"
    "- artist: нормальные имена артистов через ', ' (без мусора, без скобок, правильный регистр, напр. '5opka, MellSher', 'Ария', 'BOOKER, ЮГ 404')\n"
    "- title: чистое название трека БЕЗ артиста, БЕЗ '[muzfunk.net]', '(Премьера клипа)', '(Официальное видео)', '(КЛИП)', '(альбом ...)', '(2025)', '#remix'. "
    "Оставь в названии только реальную версию если это ремикс/акустика/лайв, напр. 'Вместе Мы (budAGE Remix)' или 'Осколок льда'.\n"
    "- album: реальное название альбома или сингла, если уверен (иначе пустая строка '')\n"
    "- year: 4-значный год выхода (напр. '2025'), если известен из текста или уверен (иначе '')\n"
    "- genre: один основной жанр на русском или английском (напр. 'Хип-хоп', 'Рок', 'Поп', 'Метал', 'Электроника', 'Альтернатива', 'Инди')\n"
    "Не выдумывай несуществующие альбомы или годы. Рассуждай минимально кратко и сразу отвечай ТОЛЬКО валидным JSON массивом объектов с ключами: "
    "idx, artist, title, album, year, genre."
)


def _fallback_parse_filename(track: dict) -> tuple[str, str]:
    base = os.path.splitext(track["filename"])[0]
    parts = re.split(r"\s+[-–—]\s+", base, maxsplit=1)
    if len(parts) == 2:
        raw_a, raw_t = parts[0].strip(), parts[1].strip()
    else:
        raw_a, raw_t = track["artist"], track["title"] or base
    raw_t = JUNK_HINT_RE.sub("", raw_t)
    raw_t = re.sub(r"[\(\[]\s*[\)\]]", "", raw_t)
    raw_t = re.sub(r"\s+", " ", raw_t).strip(" -–—|_")
    raw_a = re.sub(r"\s+", " ", raw_a).strip(" -–—|_")
    return raw_a, raw_t


def _ask_llm_tag_batch(batch: list[dict], llm: LlmClient) -> dict[int, dict]:
    payload = [
        {
            "idx": idx,
            "filename": t["filename"],
            "title": t["title"],
            "artist": t["artist"],
            "album": t["album"],
            "year": t["year"],
            "genre": t["genre"],
        }
        for idx, t in enumerate(batch)
    ]
    try:
        parsed = llm.chat_json(
            TAG_SYSTEM_PROMPT,
            json_dumps(payload),
            temperature=0.15,
        )
        by_idx = {}
        if isinstance(parsed, list):
            for item in parsed:
                if isinstance(item, dict) and "idx" in item:
                    by_idx[int(item["idx"])] = item
        if len(by_idx) >= max(1, (len(batch) + 1) // 2):
            return by_idx
    except Exception as exc:
        print(f"[tags] batch size={len(batch)} failed: {exc}", flush=True)

    if len(batch) > 1:
        mid = len(batch) // 2
        left = _ask_llm_tag_batch(batch[:mid], llm)
        right = _ask_llm_tag_batch(batch[mid:], llm)
        merged = dict(left)
        for k, v in right.items():
            merged[k + mid] = v
        return merged
    return {}


def propose_tags_for_tracks(
    tracks: list[dict],
    llm: LlmClient,
    progress_cb=None,
    only_needed: bool = True,
) -> list[dict]:
    targets = [t for t in tracks if (not only_needed or needs_cleanup(t))]
    total = len(targets)
    if total == 0:
        return []

    proposals = []
    batch_size = 6
    done = 0

    for i in range(0, total, batch_size):
        batch = targets[i:i + batch_size]
        if progress_cb:
            progress_cb(done, total, f"нейронка разбирает теги ({done}/{total})")
        by_idx = _ask_llm_tag_batch(batch, llm)

        def enrich(pair):
            idx, track = pair
            ai_row = by_idx.get(idx) or {}
            fb_artist, fb_title = _fallback_parse_filename(track) if not ai_row else ("", "")
            new_artist = str(ai_row.get("artist") or track["artist"] or fb_artist or "").strip()
            new_title = str(ai_row.get("title") or track["title"] or fb_title or "").strip()
            clean_old_album = "" if JUNK_HINT_RE.search(track["album"] or "") else track["album"]
            new_album = str(ai_row.get("album") or clean_old_album or "").strip()
            new_year = str(ai_row.get("year") or track["year"] or "").strip()[:4]
            if not new_year.isdigit():
                new_year = track["year"]
            new_genre = str(ai_row.get("genre") or track["genre"] or "").strip()

            ext_meta = lookup_track_metadata(new_artist, new_title) if (new_artist and new_title) else {}
            cover_url = ext_meta.get("cover_url") or ""
            if not new_album and ext_meta.get("album"):
                new_album = ext_meta["album"]
            if not new_year and ext_meta.get("year"):
                new_year = ext_meta["year"]
            if not new_genre and ext_meta.get("genre"):
                new_genre = ext_meta["genre"]

            changed = []
            if new_title and new_title != track["title"]:
                changed.append("title")
            if new_artist and new_artist != track["artist"]:
                changed.append("artist")
            if new_album and new_album != track["album"]:
                changed.append("album")
            if new_year and new_year != track["year"]:
                changed.append("year")
            if new_genre and new_genre != track["genre"]:
                changed.append("genre")
            if cover_url and not track["has_cover"]:
                changed.append("cover")

            return {
                "rel_path": track["rel_path"],
                "path": track["path"],
                "filename": track["filename"],
                "old_title": track["title"],
                "old_artist": track["artist"],
                "old_album": track["album"],
                "old_year": track["year"],
                "old_genre": track["genre"],
                "has_cover": track["has_cover"],
                "new_title": new_title or track["title"],
                "new_artist": new_artist or track["artist"],
                "new_album": new_album,
                "new_year": new_year,
                "new_genre": new_genre,
                "cover_url": cover_url,
                "changed_fields": changed,
            }

        with ThreadPoolExecutor(max_workers=4) as pool:
            enriched = list(pool.map(enrich, list(enumerate(batch))))

        for item in enriched:
            if item["changed_fields"]:
                proposals.append(item)
        done += len(batch)
        if progress_cb:
            progress_cb(done, total, f"подобраны теги и обложки ({done}/{total})")

    return proposals


def json_dumps(obj) -> str:
    import json
    return json.dumps(obj, ensure_ascii=False)


def download_cover_jpeg(url: str) -> bytes | None:
    if not url:
        return None
    for use_proxy in (False, True) if PROXY_URL else (False,):
        try:
            with make_http_client(timeout=15.0, use_proxy=use_proxy) as client:
                r = client.get(url)
                if r.status_code != 200 or len(r.content) < 1000:
                    continue
                img = Image.open(io.BytesIO(r.content)).convert("RGB")
                img.thumbnail((1000, 1000))
                out = io.BytesIO()
                img.save(out, format="JPEG", quality=90)
                return out.getvalue()
        except Exception:
            continue
    return None


def write_track_tags(item: dict) -> bool:
    file_path = item["path"]
    if not os.path.isfile(file_path):
        return False
    ext = os.path.splitext(file_path)[1].lower()
    cover_bytes = None
    if item.get("cover_url") and ("cover" in (item.get("changed_fields") or []) or not item.get("has_cover")):
        cover_bytes = download_cover_jpeg(item["cover_url"])

    title = (item.get("new_title") or "").strip()
    artist = (item.get("new_artist") or "").strip()
    album = (item.get("new_album") or "").strip()
    year = (item.get("new_year") or "").strip()[:4]
    genre = (item.get("new_genre") or "").strip()
    primary_artist = artist.split(",")[0].strip() if artist else ""

    if ext == ".mp3":
        try:
            tags = ID3(file_path)
        except ID3NoHeaderError:
            tags = ID3()
        if title:
            tags.delall("TIT2")
            tags.add(TIT2(encoding=3, text=title))
        if artist:
            tags.delall("TPE1")
            tags.add(TPE1(encoding=3, text=artist))
        if primary_artist:
            tags.delall("TPE2")
            tags.add(TPE2(encoding=3, text=primary_artist))
        if album:
            tags.delall("TALB")
            tags.add(TALB(encoding=3, text=album))
        if year and year.isdigit():
            tags.delall("TDRC")
            tags.delall("TYER")
            tags.add(TDRC(encoding=3, text=year))
        if genre:
            tags.delall("TCON")
            tags.add(TCON(encoding=3, text=genre))
        if cover_bytes:
            tags.delall("APIC")
            tags.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover_bytes))
        tags.save(file_path, v2_version=3)
        return True

    audio = MutagenFile(file_path)
    if audio is None:
        return False

    if ext in {".m4a", ".m4b"} or isinstance(audio, MP4):
        if audio.tags is None:
            audio.add_tags()
        if title:
            audio.tags["\xa9nam"] = [title]
        if artist:
            audio.tags["\xa9ART"] = [artist]
        if primary_artist:
            audio.tags["aART"] = [primary_artist]
        if album:
            audio.tags["\xa9alb"] = [album]
        if year and year.isdigit():
            audio.tags["\xa9day"] = [year]
        if genre:
            audio.tags["\xa9gen"] = [genre]
        if cover_bytes:
            audio.tags["covr"] = [MP4Cover(cover_bytes, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()
        return True

    if audio.tags is None:
        audio.add_tags()
    if title:
        audio.tags["title"] = [title]
    if artist:
        audio.tags["artist"] = [artist]
    if primary_artist:
        audio.tags["albumartist"] = [primary_artist]
    if album:
        audio.tags["album"] = [album]
    if year and year.isdigit():
        audio.tags["date"] = [year]
    if genre:
        audio.tags["genre"] = [genre]
    if cover_bytes and isinstance(audio, FLAC):
        pic = Picture()
        pic.type = 3
        pic.mime = "image/jpeg"
        pic.desc = "Cover"
        pic.data = cover_bytes
        audio.clear_pictures()
        audio.add_picture(pic)
    audio.save()
    return True


def write_track_lyrics(file_path: str, lyrics_text: str, synced: bool) -> bool:
    if not os.path.isfile(file_path) or not lyrics_text.strip():
        return False
    cleaned = lyrics_text.strip()
    lrc_path = os.path.splitext(file_path)[0] + ".lrc"
    if synced:
        tmp = lrc_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(cleaned + "\n")
        os.replace(tmp, lrc_path)

    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == ".mp3":
            try:
                tags = ID3(file_path)
            except ID3NoHeaderError:
                tags = ID3()
            tags.delall("USLT")
            tags.add(USLT(encoding=3, lang="und", desc="", text=cleaned))
            tags.save(file_path, v2_version=3)
        else:
            audio = MutagenFile(file_path)
            if audio is not None:
                if audio.tags is None:
                    audio.add_tags()
                if ext in {".m4a", ".m4b"} or isinstance(audio, MP4):
                    audio.tags["\xa9lyr"] = [cleaned]
                else:
                    audio.tags["lyrics"] = [cleaned]
                audio.save()
    except Exception:
        if not synced:
            return False
    return True
