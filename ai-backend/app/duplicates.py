import hashlib
import json
import os
import re
import shutil
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from app.clients import MUSIC_DIR, MUSIC_TRASH_DIR
from app.tags import list_audio_files

VERSION_TOKEN_RE = re.compile(
    r"(?<![A-Za-zА-Яа-яЁё])"
    r"(live|лайв|концерт|concert|remix|ремикс|remaster|ремастер|"
    r"version|версия|acoustic|акустик|instrumental|инструментал|"
    r"edit|cover|кавер|demo|mix|микс|original|оригинал)"
    r"(?![A-Za-zА-Яа-яЁё])",
    re.IGNORECASE,
)


def _probe_quality(path: str) -> dict:
    try:
        res = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "a:0",
                "-show_entries", "format=bit_rate,size,duration:format_tags=title,artist,album",
                "-of", "json",
                path,
            ],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if res.returncode != 0:
            return {}
        data = json.loads(res.stdout)
        fmt = data.get("format") or {}
        tags = fmt.get("tags") or {}
        return {
            "bitrate": int(fmt.get("bit_rate") or 0),
            "size": int(fmt.get("size") or os.path.getsize(path)),
            "duration": float(fmt.get("duration") or 0.0),
            "title": str(tags.get("title") or tags.get("TITLE") or "").strip(),
            "artist": str(tags.get("artist") or tags.get("ARTIST") or "").strip(),
        }
    except Exception:
        return {"bitrate": 0, "size": os.path.getsize(path) if os.path.exists(path) else 0, "duration": 0.0, "title": "", "artist": ""}


def _fingerprint(path: str) -> str | None:
    try:
        res = subprocess.run(
            ["fpcalc", "-raw", "-json", path],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout)
        fp = data.get("fingerprint")
        if not fp:
            return None
        raw = ",".join(str(x) for x in fp) if isinstance(fp, list) else str(fp)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
    except Exception:
        return None


def _version_bucket(path: str, title: str) -> str:
    text = f"{os.path.basename(path)} {title}"
    tokens = sorted({m.group(1).lower() for m in VERSION_TOKEN_RE.finditer(text)})
    return ",".join(tokens)


def scan_duplicates(music_dir: str = MUSIC_DIR, progress_cb=None) -> dict:
    files = list_audio_files(music_dir)
    total = len(files)
    if total == 0:
        return {"total_files": 0, "groups": []}

    done = 0

    def analyze(path: str):
        fp = _fingerprint(path)
        if not fp:
            return None
        q = _probe_quality(path)
        return {
            "path": path,
            "rel_path": os.path.relpath(path, music_dir),
            "fp": fp,
            "bucket": _version_bucket(path, q.get("title", "")),
            "bitrate": q.get("bitrate", 0),
            "size": q.get("size", 0),
            "duration": round(q.get("duration", 0.0), 1),
            "title": q.get("title", "") or os.path.basename(path),
            "artist": q.get("artist", ""),
        }

    buckets = defaultdict(list)
    workers = max(1, min(4, os.cpu_count() or 2))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for item in pool.map(analyze, files):
            done += 1
            if progress_cb and (done % 5 == 0 or done == total):
                progress_cb(done, total, f"сканирую отпечатки ({done}/{total})")
            if item:
                buckets[(item["fp"], item["bucket"])].append(item)

    groups = []
    for (_, _), items in buckets.items():
        if len(items) < 2:
            continue
        items.sort(key=lambda x: (x["bitrate"], x["size"], x["duration"]), reverse=True)
        groups.append({
            "keep": items[0],
            "remove": items[1:],
        })

    return {"total_files": total, "groups": groups}


def move_to_trash(rel_paths: list[str], music_dir: str = MUSIC_DIR, trash_dir: str = MUSIC_TRASH_DIR) -> list[str]:
    os.makedirs(trash_dir, exist_ok=True)
    moved = []
    music_real = os.path.realpath(music_dir)
    for rel in rel_paths:
        src = os.path.realpath(os.path.join(music_dir, rel))
        if not src.startswith(music_real + os.sep) or not os.path.isfile(src):
            continue
        dst = os.path.join(trash_dir, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst):
            base, ext = os.path.splitext(dst)
            idx = 1
            while os.path.exists(f"{base}.dup{idx}{ext}"):
                idx += 1
            dst = f"{base}.dup{idx}{ext}"
        shutil.move(src, dst)
        lrc_src = os.path.splitext(src)[0] + ".lrc"
        if os.path.isfile(lrc_src):
            shutil.move(lrc_src, os.path.splitext(dst)[0] + ".lrc")
        moved.append(rel)
    return moved
