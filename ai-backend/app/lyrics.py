import os
import re
import threading

from app.clients import (
    LlmClient,
    MUSIC_DIR,
    WhisperClient,
    clean_track_query,
    extract_json,
    fetch_lrclib,
    fetch_page_text,
    searxng_search,
)
from app.tags import list_audio_files, read_existing_lyrics, read_track_info, write_track_lyrics

LRC_LINE_RE = re.compile(r"^\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]")
CYRILLIC_RE = re.compile(r"[а-яё]", re.IGNORECASE)
TITLE_SPLIT_RE = re.compile(r"\s+[-–—]\s+")
LYRICS_WORD_RE = re.compile(r"[a-zа-яё0-9]{2,}", re.IGNORECASE)
CODE_FENCE_STRIP_RE = re.compile(r"^```[a-z]*\s*|\s*```$", re.IGNORECASE)

_LYRICS_CACHE_LOCK = threading.Lock()
_LYRICS_CACHE: dict[tuple[str, str], dict] = {}
_LYRICS_CACHE_MAX = 256

LYRICS_AGENT_SYSTEM = (
    "Ты агент поиска текстов песен в интернете через SearXNG.\n"
    "Твоя задача: найти и извлечь полный оригинальный текст заданной песни.\n"
    "Жёсткие правила:\n"
    "1. НИКОГДА не пиши текст песни по памяти, не додумывай и не переводи. "
    "Извлекай слова ТОЛЬКО со страницы, которую реально загрузил действием fetch.\n"
    "2. Из результатов поиска выбирай текстовые сайты с текстами песен "
    "(genius.com, azlyrics.com, txtsong.ru, text-lyrics.ru, rusradio.ru, hitfm.ru, "
    "amalgama-lab.com, native-english.ru, lyrics.com, lyrics.ws, gl5.ru, pesni.guru, akkords.pro и похожие). "
    "Не открывай YouTube, TikTok, Spotify, Apple Music, Яндекс Музыку, SoundCloud, сайты скачивания mp3 и страницы альбомов/сэмплов.\n"
    "3. Если в результатах нет нужной песни, в названии трека мусор (например [muzfunk.net], (премьера клипа), год, альбом, ремикс), "
    "нужна транслитерация или сайт заблокирован — делай новый search с улучшенным запросом (чистое имя+название, site:genius.com и т.д.) "
    "или пробуй другой URL.\n"
    "4. Если на загруженной странице есть полный текст ИМЕННО этой песни, ответь строго в формате:\n"
    "LYRICS_FOUND\n"
    "<чистый текст песни построчно на языке оригинала>\n"
    "Убери заголовки сайта, меню, комментарии, переводы, рекламу и гитарные аккорды (Am, Dm, G и т.п.). "
    "Сохрани оригинальные строки, куплеты и разбиение на строфы.\n"
    "5. Если текст ещё не загружен или не найден, отвечай ТОЛЬКО одним JSON-объектом без пояснений:\n"
    '{"action": "fetch", "url": "https://..."}\n'
    '{"action": "search", "query": "новый поисковый запрос"}\n'
    '{"action": "not_found"}'
)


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


def _format_searxng_results(query: str, results: list[dict]) -> str:
    if not results:
        return f'Поиск SearXNG по запросу "{query}" ничего не нашёл.'
    lines = [f'Результаты SearXNG по запросу "{query}":']
    for idx, item in enumerate(results, 1):
        snippet = item.get("content") or ""
        if len(snippet) > 180:
            snippet = snippet[:180] + "..."
        lines.append(f"{idx}. {item['title']}\n   URL: {item['url']}")
        if snippet:
            lines.append(f"   Сниппет: {snippet}")
    return "\n".join(lines)


def _extract_lyrics_block(raw: str) -> str | None:
    text = CODE_FENCE_STRIP_RE.sub("", (raw or "").strip()).strip()
    if text.startswith("LYRICS_FOUND"):
        body = text[len("LYRICS_FOUND"):].lstrip(": \r\n").strip()
        return CODE_FENCE_STRIP_RE.sub("", body).strip()
    idx = text.find("\nLYRICS_FOUND\n")
    if idx != -1:
        body = text[idx + len("\nLYRICS_FOUND\n"):].strip()
        return CODE_FENCE_STRIP_RE.sub("", body).strip()
    return None


def _lyrics_matches_fetched(lyrics: str, fetched_texts: list[str]) -> bool:
    cleaned = (lyrics or "").strip()
    if len(cleaned) < 40 or not fetched_texts:
        return False
    lyric_words = [w.lower().replace("ё", "е") for w in LYRICS_WORD_RE.findall(cleaned)]
    if len(lyric_words) < 6:
        return False
    page_words = set()
    for page in fetched_texts:
        page_words.update(w.lower().replace("ё", "е") for w in LYRICS_WORD_RE.findall(page))
    if not page_words:
        return False
    matched = sum(1 for w in lyric_words if w in page_words)
    return (matched / len(lyric_words)) >= 0.55


def _compact_old_page_messages(messages: list[dict]):
    for msg in messages[2:]:
        if msg.get("role") == "user" and isinstance(msg.get("content"), str) and msg["content"].startswith("Страница "):
            first_line = msg["content"].splitlines()[0]
            msg["content"] = f"{first_line}\n<текст предыдущей страницы скрыт для экономии контекста>"


def search_lyrics_with_llm_searxng(
    artist: str,
    title: str,
    llm: LlmClient,
    album: str | None = None,
    max_steps: int = 6,
) -> dict | None:
    raw_artist = (artist or "").strip()
    raw_title = (title or "").strip()
    if not raw_title and not raw_artist:
        return None

    clean_artist, clean_title = clean_track_query(raw_artist, raw_title)
    base_query = f"{clean_artist} {clean_title}".strip() or f"{raw_artist} {raw_title}".strip()
    suffix = "текст песни" if CYRILLIC_RE.search(base_query) else "lyrics"
    initial_query = f"{base_query} {suffix}"

    initial_results = searxng_search(initial_query, limit=8)
    searched_queries = {initial_query.lower()}
    fetched_urls: set[str] = set()
    fetched_texts: list[str] = []
    last_domain = ""

    hint_terms = [t for t in [clean_title, clean_artist, raw_title, raw_artist] if t]

    track_lines = []
    if raw_artist:
        track_lines.append(f"Исполнитель: {raw_artist}")
    if raw_title:
        track_lines.append(f"Название: {raw_title}")
    if album:
        track_lines.append(f"Альбом: {album}")
    track_desc = "\n".join(track_lines)

    messages: list[dict] = [
        {"role": "system", "content": LYRICS_AGENT_SYSTEM},
        {
            "role": "user",
            "content": (
                f"Найди текст песни:\n{track_desc}\n\n"
                f"{_format_searxng_results(initial_query, initial_results)}\n\n"
                "Выбери лучший URL для fetch, либо сделай другой search, либо not_found."
            ),
        },
    ]

    for _ in range(max_steps):
        try:
            reply = llm.chat_messages(messages, temperature=0.1, max_tokens=3000, timeout=120.0, retries=2)
        except Exception:
            break
        if not reply:
            break
        messages.append({"role": "assistant", "content": reply})

        lyrics_block = _extract_lyrics_block(reply)
        if lyrics_block is not None:
            if not fetched_texts:
                messages.append({
                    "role": "user",
                    "content": "Нельзя возвращать текст по памяти без загрузки страницы. Сначала выполни fetch или search.",
                })
                continue
            if _lyrics_matches_fetched(lyrics_block, fetched_texts):
                src = f"searxng+llm ({last_domain})" if last_domain else "searxng+llm"
                return {"lyrics": lyrics_block, "synced": False, "source": src}
            messages.append({
                "role": "user",
                "content": (
                    "Извлечённый текст слишком короткий или не совпадает со скачанной страницей. "
                    "Не выдумывай и не переводи: возьми слова дословно со страницы, открой другой URL, сделай другой search или верни {\"action\": \"not_found\"}."
                ),
            })
            continue

        try:
            action_obj = extract_json(reply)
        except ValueError:
            if fetched_texts and "{" not in reply and len(reply.splitlines()) >= 4 and _lyrics_matches_fetched(reply, fetched_texts):
                src = f"searxng+llm ({last_domain})" if last_domain else "searxng+llm"
                return {"lyrics": reply.strip(), "synced": False, "source": src}
            messages.append({
                "role": "user",
                "content": 'Ответь либо одним JSON-объектом (search / fetch / not_found), либо блоком LYRICS_FOUND с текстом песни.',
            })
            continue

        if not isinstance(action_obj, dict):
            messages.append({
                "role": "user",
                "content": 'Нужен JSON-объект {"action": "fetch"|"search"|"not_found", ...} или блок LYRICS_FOUND.',
            })
            continue

        action = str(action_obj.get("action") or "").strip().lower()

        if action == "not_found":
            return None

        if action == "done":
            candidate = str(action_obj.get("lyrics") or "").strip()
            if fetched_texts and _lyrics_matches_fetched(candidate, fetched_texts):
                src = f"searxng+llm ({last_domain})" if last_domain else "searxng+llm"
                return {"lyrics": candidate, "synced": False, "source": src}
            messages.append({
                "role": "user",
                "content": "Нельзя возвращать текст без совпадения со скачанной страницей. Выполни fetch другого URL, новый search или not_found.",
            })
            continue

        if action == "search":
            query = str(action_obj.get("query") or "").strip()
            if not query:
                messages.append({"role": "user", "content": "Пустой query. Укажи поисковый запрос или верни not_found."})
                continue
            if query.lower() in searched_queries:
                messages.append({
                    "role": "user",
                    "content": f'Запрос "{query}" уже выполнялся. Придумай другой запрос, открой URL через fetch или верни not_found.',
                })
                continue
            searched_queries.add(query.lower())
            results = searxng_search(query, limit=8)
            messages.append({
                "role": "user",
                "content": f"{_format_searxng_results(query, results)}\n\nВыбери URL для fetch, другой search или not_found.",
            })
            continue

        if action == "fetch":
            url = str(action_obj.get("url") or "").strip()
            if not url:
                messages.append({"role": "user", "content": "Пустой url. Укажи URL из результатов поиска или верни not_found."})
                continue
            if url in fetched_urls:
                messages.append({
                    "role": "user",
                    "content": f"URL {url} уже загружался. Выбери другой URL, сделай новый search или верни not_found.",
                })
                continue
            fetched_urls.add(url)
            page = fetch_page_text(url, max_chars=16000, hint_terms=hint_terms)
            if page.get("ok"):
                _compact_old_page_messages(messages)
                fetched_texts.append(page["text"])
                last_domain = page.get("domain") or ""
                messages.append({
                    "role": "user",
                    "content": (
                        f"Страница {page['url']} ({len(page['text'])} симв.):\n\n"
                        f"{page['text']}\n\n"
                        f"Если здесь есть полный текст именно песни «{base_query}», верни LYRICS_FOUND и чистый текст. "
                        "Иначе выбери другой URL, сделай другой search или верни {\"action\": \"not_found\"}."
                    ),
                })
            else:
                messages.append({
                    "role": "user",
                    "content": (
                        f"Не удалось получить страницу {url}: {page.get('error', 'ошибка')}. "
                        "Выбери другой URL из результатов, сделай новый search или верни {\"action\": \"not_found\"}."
                    ),
                })
            continue

        messages.append({
            "role": "user",
            "content": 'Неизвестное действие. Используй fetch, search, not_found или LYRICS_FOUND.',
        })

    return None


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


def _split_artist_title(artist: str, title: str) -> tuple[str, str]:
    a = (artist or "").strip()
    t = (title or "").strip()
    if not a and t:
        parts = TITLE_SPLIT_RE.split(t, maxsplit=1)
        if len(parts) == 2 and parts[0].strip() and parts[1].strip():
            return parts[0].strip(), parts[1].strip()
    return a, t


def _cache_get(artist: str, title: str) -> dict | None:
    key = (artist.lower().strip(), title.lower().strip())
    with _LYRICS_CACHE_LOCK:
        val = _LYRICS_CACHE.get(key)
        return dict(val) if val else None


def _cache_put(artist: str, title: str, res: dict):
    if not res.get("lyrics"):
        return
    key = (artist.lower().strip(), title.lower().strip())
    with _LYRICS_CACHE_LOCK:
        if len(_LYRICS_CACHE) >= _LYRICS_CACHE_MAX and key not in _LYRICS_CACHE:
            _LYRICS_CACHE.pop(next(iter(_LYRICS_CACHE)))
        _LYRICS_CACHE[key] = dict(res)


def resolve_single_lyrics(
    artist: str,
    title: str,
    llm: LlmClient,
    whisper: WhisperClient | None = None,
    file_path: str | None = None,
    album: str | None = None,
    duration: int | None = None,
    use_whisper: bool = False,
    save_to_disk: bool = False,
    overwrite: bool = False,
) -> dict:
    artist, title = _split_artist_title(artist, title)

    if not file_path:
        file_path = find_file_by_meta(artist, title)

    if file_path and not overwrite:
        existing, synced = read_existing_lyrics(file_path)
        if existing:
            return {"lyrics": existing, "synced": synced, "source": "local"}

    if not overwrite:
        cached = _cache_get(artist, title)
        if cached:
            if save_to_disk and file_path:
                write_track_lyrics(file_path, cached["lyrics"], bool(cached.get("synced")))
            return cached

    found = fetch_lrclib(artist, title, album, duration)
    if found and found.get("lyrics"):
        if save_to_disk and file_path:
            write_track_lyrics(file_path, found["lyrics"], found["synced"])
        _cache_put(artist, title, found)
        return found

    web = search_lyrics_with_llm_searxng(artist, title, llm, album=album)
    if web and web.get("lyrics"):
        if save_to_disk and file_path:
            write_track_lyrics(file_path, web["lyrics"], False)
        _cache_put(artist, title, web)
        return web

    if use_whisper and whisper and file_path and os.path.isfile(file_path):
        segments, _ = whisper.transcribe_segments(file_path)
        raw_lrc = segments_to_lrc(segments)
        if raw_lrc:
            cleaned_lrc = clean_whisper_lrc_with_llm(raw_lrc, artist, title, llm)
            res = {"lyrics": cleaned_lrc, "synced": True, "source": "whisper+llm"}
            if save_to_disk:
                write_track_lyrics(file_path, cleaned_lrc, True)
            _cache_put(artist, title, res)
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
            parts = TITLE_SPLIT_RE.split(base, maxsplit=1)
            if len(parts) == 2:
                artist = artist or parts[0].strip()
                title = parts[1].strip()
            else:
                title = base
        if progress_cb:
            progress_cb(idx, total, f"ищу текст: {artist} — {title}"[:80])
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
                overwrite=not only_missing,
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
