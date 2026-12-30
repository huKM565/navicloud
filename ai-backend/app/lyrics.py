import os
import re

from app.clients import LlmClient, MUSIC_DIR, WhisperClient, fetch_lrclib, fetch_lyrics_web
from app.tags import list_audio_files, read_existing_lyrics, read_track_info, write_track_lyrics

LRC_LINE_RE = re.compile(r"^\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]")


def format_lrc_time(seconds: float) -> str:
    sec = max(0.0, float(seconds))
    m = int(sec // 60)
    s = sec - m * 60
    return f"[{m:02d}:{s:05.2f}]"


def segments_to_lrc(segments: list[dict]) -> str:
    lines = []
    for seg in segments:
        text = str(seg.get("text") or "").strip()
        if not text:
            continue
        ts = format_lrc_time(seg.get("start") or 0.0)
        lines.append(f"{ts} {text}")
    return "\n".join(lines)


def clean_whisper_lrc_with_llm(lrc_text: str, artist: str, title: str, llm: LlmClient) -> str:
    if not lrc_text.strip():
        return ""
    system = (
        "Ты редактор текстов песен в формате LRC. Тебе дана расшифровка песни от Whisper с таймкодами [mm:ss.xx]. "
        "Исправь очевидные опечатки распознавания речи, пунктуацию и разбиение слов, сохраняя КАЖДЫЙ таймкод [mm:ss.xx] на своей строке без изменений. "
        "Убери явный мусор вроде 'Субтитры сделал...' или 'Продолжение следует'. "
        "Не придумывай куплеты, которых нет в расшифровке. Верни ТОЛЬКО готовый LRC-текст без комментариев."
    )
    user = f"Трек: {artist} - {title}\n\n{lrc_text[:12000]}"
    try:
        cleaned = llm.chat(system, user, temperature=0.15, max_tokens=4000)
        valid_lines = [ln.strip() for ln in cleaned.splitlines() if LRC_LINE_RE.match(ln.strip())]
        if len(valid_lines) >= max(3, len(lrc_text.splitlines()) // 3):
            return "\n".join(valid_lines)
    except Exception:
        pass
    return lrc_text


def clean_plain_lyrics_with_llm(raw_text: str, artist: str, title: str, llm: LlmClient) -> str:
    system = (
        "Извлеки и аккуратно отформатируй только текст песни из переданного фрагмента. "
        "Если в тексте нет реальных слов этой песни, верни пустую строку. "
        "Верни ТОЛЬКО текст песни без заголовков, ссылок и пояснений."
    )
    try:
        out = llm.chat(system, f"Трек: {artist} - {title}\n\n{raw_text[:8000]}", temperature=0.1, max_tokens=2000)
        return out.strip() if len(out.strip()) > 40 else ""
    except Exception:
        return ""


def find_file_by_meta(artist: str, title: str, music_dir: str = MUSIC_DIR) -> str | None:
    low_t = (title or "").lower().strip()
    low_a = (artist or "").lower().strip()
    if not low_t:
        return None
    best_path = None
    best_score = 0
    for path in list_audio_files(music_dir):
        info = read_track_info(path, music_dir)
        fname = info["filename"].lower()
        it = info["title"].lower()
        ia = info["artist"].lower()
        score = 0
        if low_t == it:
            score += 6
        elif low_t in it or low_t in fname:
            score += 3
        if low_a and (low_a == ia or low_a in ia or low_a in fname):
            score += 4
        if score > best_score:
            best_score = score
            best_path = path
    return best_path if best_score >= 5 else None


def resolve_single_lyrics(
    artist: str,
    title: str,
    llm: LlmClient,
    whisper: WhisperClient,
    file_path: str | None = None,
    album: str | None = None,
    duration: int | None = None,
    use_whisper: bool = False,
    save_to_disk: bool = False,
) -> dict:
    if not file_path:
        file_path = find_file_by_meta(artist, title)

    if file_path and not save_to_disk:
        existing, synced = read_existing_lyrics(file_path)
        if existing:
            return {"lyrics": existing, "synced": synced, "source": "local"}

    found = fetch_lrclib(artist, title, album, duration)
    if found and found.get("lyrics"):
        if save_to_disk and file_path:
            write_track_lyrics(file_path, found["lyrics"], found["synced"])
        return found

    web = fetch_lyrics_web(artist, title)
    if web and web.get("lyrics"):
        lyrics = web["lyrics"]
        if web["source"] == "searxng_snippet":
            lyrics = clean_plain_lyrics_with_llm(lyrics, artist, title, llm)
        if lyrics:
            res = {"lyrics": lyrics, "synced": False, "source": web["source"]}
            if save_to_disk and file_path:
                write_track_lyrics(file_path, lyrics, False)
            return res

    if use_whisper and file_path and os.path.isfile(file_path):
        segments, _ = whisper.transcribe_segments(file_path)
        raw_lrc = segments_to_lrc(segments)
        if raw_lrc:
            cleaned_lrc = clean_whisper_lrc_with_llm(raw_lrc, artist, title, llm)
            res = {"lyrics": cleaned_lrc, "synced": True, "source": "whisper+llm"}
            if save_to_disk:
                write_track_lyrics(file_path, cleaned_lrc, True)
            return res

    return {"lyrics": "", "synced": False, "source": "none"}


def batch_generate_lyrics(
    llm: LlmClient,
    whisper: WhisperClient,
    only_missing: bool = True,
    use_whisper: bool = True,
    limit: int = 30,
    progress_cb=None,
) -> dict:
    files = list_audio_files(MUSIC_DIR)
    tracks = [read_track_info(p, MUSIC_DIR) for p in files]
    targets = [t for t in tracks if (not only_missing or not t["has_lyrics"])]
    if limit and limit > 0:
        targets = targets[:limit]

    total = len(targets)
    written = []
    failed = []
    for idx, t in enumerate(targets):
        artist = t["artist"]
        title = t["title"]
        if not title:
            base = os.path.splitext(t["filename"])[0]
            if " - " in base:
                parts = base.split(" - ", 1)
                artist = artist or parts[0].strip()
                title = parts[1].strip()
            else:
                title = base
        if progress_cb:
            progress_cb(idx, total, f"ищу/генерирую текст: {artist} — {title}"[:80])
        try:
            res = resolve_single_lyrics(
                artist=artist,
                title=title,
                llm=llm,
                whisper=whisper,
                file_path=t["path"],
                album=t["album"] or None,
                duration=t["duration"] or None,
                use_whisper=use_whisper,
                save_to_disk=True,
            )
            if res.get("lyrics"):
                written.append({
                    "rel_path": t["rel_path"],
                    "artist": artist,
                    "title": title,
                    "source": res["source"],
                    "synced": res["synced"],
                })
            else:
                failed.append(t["rel_path"])
        except Exception as exc:
            failed.append(f"{t['rel_path']}: {str(exc)[:80]}")
        if progress_cb:
            progress_cb(idx + 1, total, f"обработано {idx + 1} / {total}")

    return {"total": total, "written": len(written), "failed": len(failed), "items": written}
