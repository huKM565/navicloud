import json

from app.clients import LlmClient, NavidromeClient, chat_json_with_searxng
from app.profiles import ensure_track_profiles


def _compact_catalog(songs: list[dict], profiles: dict[str, dict] | None = None) -> tuple[list[dict], dict[str, dict]]:
    by_id = {}
    rows = []
    profiles = profiles or {}
    for s in songs:
        sid = str(s.get("id") or "").strip()
        if not sid or sid in by_id:
            continue
        by_id[sid] = s
        row = {
            "id": sid,
            "a": str(s.get("artist") or "").strip(),
            "t": str(s.get("title") or "").strip(),
        }
        prof = profiles.get(sid) or {}
        passport = prof.get("passport") or {}
        dsp = prof.get("dsp") or {}
        g = str(passport.get("subgenre") or s.get("genre") or "").strip()
        y = s.get("year")
        if g:
            row["g"] = g
        if y:
            row["y"] = int(y)
        bpm = dsp.get("bpm") or s.get("bpm") or 0
        if bpm:
            row["bpm"] = int(bpm)
        if dsp.get("mode"):
            row["mode"] = "min" if dsp["mode"] == "minor" else "maj"
        energy = passport.get("energy") or dsp.get("dsp_energy")
        if energy:
            row["e"] = int(energy)
        mood = passport.get("mood")
        if mood:
            row["m"] = ", ".join(mood) if isinstance(mood, list) else str(mood)
        if passport.get("vibe"):
            row["v"] = str(passport["vibe"])
        elif prof.get("lyrics_excerpt"):
            row["ly"] = str(prof["lyrics_excerpt"])[:140]
        if passport.get("vocal"):
            row["voc"] = str(passport["vocal"])
        rows.append(row)
    return rows, by_id


def auto_build_playlists(nd: NavidromeClient, llm: LlmClient, max_playlists: int = 12, progress_cb=None) -> list[dict]:
    if progress_cb:
        progress_cb(3, 0, 0, "загружаю библиотеку из Navidrome")
    songs = nd.all_songs()
    if len(songs) < 4:
        raise RuntimeError(f"В библиотеке слишком мало треков ({len(songs)})")

    profiles = ensure_track_profiles(songs, llm, progress_cb=progress_cb, run_llm=True, pct_start=6, pct_end=55)
    rows, by_id = _compact_catalog(songs, profiles)
    if len(rows) < 4:
        raise RuntimeError(f"В библиотеке слишком мало треков ({len(rows)})")

    if progress_cb:
        progress_cb(60, 0, len(rows), f"нейронка собирает все плейлисты из {len(rows)} треков")

    system = (
        "Ты музыкальный куратор с отличным вкусом. Тебе дан полный каталог треков пользователя с паспортами звучания и настроения "
        "(id, a=артист, t=название, g=поджанр, y=год, bpm, mode=min/maj, e=энергия 1..10, m=настроение, v=вайб, voc=язык/инструментал). "
        f"Собери ВСЕ возможные осмысленные и цельные плейлисты, которые реально складываются из этой библиотеки (до {max_playlists} штук): "
        "по настроениям (меланхолия/грусть, ночной/атмосферный, жёсткий кач/агрессия, весёлое/мемное, ностальгия), по жанрам (русский рэп, рок/метал, шансон, поп, электроника/фонк). "
        "Один трек может входить в 1–2 подходящих плейлиста, если он реально туда ложится. "
        "КРИТИЧНО:\n"
        "- Строго опирайся на поля e (энергия), m (настроение), v (вайб), bpm и mode — НИКОГДА не мешай несовместимые настроения в один плейлист.\n"
        "- В жёсткий кач / агрессию бери ТОЛЬКО треки с реально агрессивным/драйвовым вайбом и высокой энергией (e >= 7). Грустные, меланхоличные, ночные/атмосферные треки (даже фонк) и мем-рэп туда НЕ включай.\n"
        "- Используй ТОЛЬКО реальные id из каталога, в каждом плейлисте минимум 4 трека, порядок треков выстрой плавно.\n"
        "- Названия плейлистов короткие и живые, на русском, без префикса 'AI'.\n"
        "Верни ТОЛЬКО JSON-объект вида: "
        '{"playlists": [{"name": "...", "description": "...", "song_ids": ["id1", "id2", ...]}]}'
    )
    data = chat_json_with_searxng(
        llm,
        system,
        json.dumps(rows, ensure_ascii=False),
        temperature=0.3,
        max_steps=6,
        progress_cb=progress_cb,
        progress_pct=70,
        progress_done=len(rows),
        progress_total=len(rows),
        reasoning="medium",
    )
    raw_lists = data.get("playlists") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    if not raw_lists:
        raise RuntimeError("Нейронка не смогла собрать ни одного плейлиста")

    if progress_cb:
        progress_cb(85, len(rows), len(rows), "обновляю плейлисты в Navidrome")

    existing = nd.playlists()
    for old in existing:
        if str(old.get("name") or "").startswith("AI · "):
            try:
                nd.delete_playlist(old["id"])
            except Exception:
                pass

    created = []
    for pl in raw_lists[:max_playlists]:
        name = str(pl.get("name") or "").strip()
        if not name:
            continue
        seen = set()
        valid_ids = []
        for sid in (pl.get("song_ids") or []):
            s = str(sid)
            if s in by_id and s not in seen:
                seen.add(s)
                valid_ids.append(s)
        if len(valid_ids) < 3:
            continue
        full_name = f"AI · {name}"
        res = nd.create_playlist(full_name, valid_ids)
        created.append({
            "id": str(res.get("id") or ""),
            "name": full_name,
            "songs": len(valid_ids),
            "description": str(pl.get("description") or "").strip(),
        })

    if not created:
        raise RuntimeError("Не получилось создать ни одного непустого плейлиста")
    return created


def prompt_build_playlist(
    nd: NavidromeClient,
    llm: LlmClient,
    prompt: str,
    custom_name: str = "",
    max_songs: int = 35,
    progress_cb=None,
) -> dict:
    if progress_cb:
        progress_cb(3, 0, 0, "загружаю треки из Navidrome")
    songs = nd.all_songs()
    if not songs:
        raise RuntimeError("Библиотека пуста")

    profiles = ensure_track_profiles(songs, llm, progress_cb=progress_cb, run_llm=True, pct_start=6, pct_end=55)
    rows, by_id = _compact_catalog(songs, profiles)
    if not rows:
        raise RuntimeError("Библиотека пуста")

    if progress_cb:
        progress_cb(60, 0, len(rows), "нейронка подбирает треки под запрос")

    system = (
        "Ты строгий музыкальный куратор. По запросу пользователя подбери из его каталога максимально подходящие треки "
        f"(до {max_songs} штук, в хорошем порядке воспроизведения) и придумай короткое красивое название плейлиста на русском.\n"
        "В каталоге для каждого трека даны: id, a=артист, t=название, g=поджанр, y=год, bpm, mode=min/maj, e=энергия 1..10, m=настроение, v=вайб.\n"
        "КРИТИЧНО:\n"
        "- Включай ТОЛЬКО треки, которые реально подходят под запрос по настроению, энергии и звучанию. Лучше вернуть 10–15 идеальных треков, чем добивать до лимита треками не в тему!\n"
        "- Если просят жёсткий кач / агрессию / тренировку — бери ТОЛЬКО треки с реальной агрессией/драйвом и высокой энергией (e >= 7). "
        "Грустные, меланхоличные, атмосферные/ночные и мемные треки (даже если это фонк или хип-хоп) строго ИСКЛЮЧАЙ.\n"
        "- Если в запросе есть незнакомая отсылка (фильм, игра, стиль, артист) или ты сомневаешься в каком-то треке — погугли через SearXNG (action: search).\n"
        "- Используй ТОЛЬКО id из каталога.\n"
        'Верни ТОЛЬКО JSON: {"name": "...", "description": "...", "song_ids": ["id1", "id2", ...]}'
    )
    user_msg = f"Запрос пользователя: {prompt.strip()}\n\nКаталог ({len(rows)} треков):\n{json.dumps(rows, ensure_ascii=False)}"
    data = chat_json_with_searxng(
        llm,
        system,
        user_msg,
        temperature=0.25,
        max_steps=6,
        progress_cb=progress_cb,
        progress_pct=72,
        progress_done=0,
        progress_total=len(rows),
        reasoning="medium",
    )

    seen = set()
    valid_ids = []
    for sid in (data.get("song_ids") or []):
        s = str(sid)
        if s in by_id and s not in seen:
            seen.add(s)
            valid_ids.append(s)
    if not valid_ids:
        raise RuntimeError("Под этот запрос в библиотеке не нашлось подходящих треков")

    name = custom_name.strip() or str(data.get("name") or prompt.strip()[:40]).strip()
    if progress_cb:
        progress_cb(88, len(valid_ids), len(valid_ids), f"создаю плейлист «{name}» в Navidrome")
    res = nd.create_playlist(name, valid_ids)
    return {
        "id": str(res.get("id") or ""),
        "name": name,
        "songs": len(valid_ids),
        "description": str(data.get("description") or "").strip(),
    }


def improve_playlist(
    nd: NavidromeClient,
    llm: LlmClient,
    playlist_id: str,
    instruction: str = "",
    progress_cb=None,
) -> dict:
    if progress_cb:
        progress_cb(3, 0, 0, "загружаю плейлист и библиотеку")
    detail = nd.playlist_detail(playlist_id)
    pl_name = str(detail.get("name") or "").strip()
    current_entries = detail.get("entry") or []
    current_ids = [str(e.get("id")) for e in current_entries if e.get("id")]
    current_set = set(current_ids)

    all_songs = nd.all_songs()
    profiles = ensure_track_profiles(all_songs, llm, progress_cb=progress_cb, run_llm=True, pct_start=6, pct_end=55)
    rows, by_id = _compact_catalog(all_songs, profiles)

    current_rows = [r for r in rows if r["id"] in current_set]
    other_rows = [r for r in rows if r["id"] not in current_set]

    if progress_cb:
        progress_cb(60, 0, len(rows), f"нейронка улучшает «{pl_name}»")

    instr = instruction.strip() or "Убери треки, которые выбиваются из вайба и энергии, добавь подходящие из библиотеки и красиво выстрой порядок."
    system = (
        "Ты строгий музыкальный куратор. Нужно улучшить существующий плейлист пользователя по его пожеланию.\n"
        "У тебя есть текущие треки плейлиста и остальные треки библиотеки с паспортами (g=поджанр, bpm, mode=min/maj, e=энергия 1..10, m=настроение, v=вайб).\n"
        "Определи итоговый упорядоченный список song_ids: смело убирай треки, которые выбиваются по настроению или энергии (например грустные/атмосферные треки из жёсткого кача), "
        "добавляй реально подходящие из остальных и выстраивай плавный порядок.\n"
        "Если сомневаешься в треке или пожелании — погугли через SearXNG (action: search).\n"
        "Используй ТОЛЬКО id из переданных списков. Не оставляй плейлист пустым.\n"
        'Верни ТОЛЬКО JSON: {"song_ids": [...], "summary": "кратко что поменял на русском"}'
    )
    user_msg = (
        f"Плейлист: {pl_name}\n"
        f"Задача: {instr}\n\n"
        f"Текущие треки ({len(current_rows)}):\n{json.dumps(current_rows, ensure_ascii=False)}\n\n"
        f"Остальная библиотека ({len(other_rows)}):\n{json.dumps(other_rows, ensure_ascii=False)}"
    )
    data = chat_json_with_searxng(
        llm,
        system,
        user_msg,
        temperature=0.25,
        max_steps=6,
        progress_cb=progress_cb,
        progress_pct=72,
        progress_done=0,
        progress_total=len(rows),
        reasoning="medium",
    )

    seen = set()
    final_ids = []
    for sid in (data.get("song_ids") or []):
        s = str(sid)
        if s in by_id and s not in seen:
            seen.add(s)
            final_ids.append(s)
    if not final_ids:
        raise RuntimeError("Нейронка вернула пустой список треков")

    added = sum(1 for sid in final_ids if sid not in current_set)
    removed = sum(1 for sid in current_set if sid not in set(final_ids))

    if progress_cb:
        progress_cb(88, len(final_ids), len(final_ids), "сохраняю изменения в Navidrome")
    nd.replace_playlist(playlist_id, final_ids)
    return {
        "id": playlist_id,
        "name": pl_name,
        "songs": len(final_ids),
        "added": added,
        "removed": removed,
        "summary": str(data.get("summary") or f"+{added}, -{removed}").strip(),
    }


def build_vibe_queue(nd: NavidromeClient, llm: LlmClient, prompt: str, count: int = 20) -> dict:
    songs = nd.all_songs()
    if not songs:
        raise RuntimeError("Библиотека пуста")
    profiles = ensure_track_profiles(songs, llm=None, run_llm=False)
    rows, by_id = _compact_catalog(songs, profiles)
    if not rows:
        raise RuntimeError("Библиотека пуста")

    system = (
        f"Ты AI-диджей. Подбери очередь до {count} треков из каталога пользователя точно под его запрос/вайб, "
        "выстрой их в плавном порядке прослушивания.\n"
        "Опирайся на паспорта треков (g=поджанр, bpm, mode=min/maj, e=энергия 1..10, m=настроение, v=вайб). "
        "Не вставляй треки с противоположным настроением (грустные в жёсткий кач и т.п.). "
        "Если нужно уточнить отсылку или трек — используй SearXNG (action: search). "
        "Используй ТОЛЬКО реальные id из каталога.\n"
        'Верни ТОЛЬКО JSON: {"title": "короткое название очереди", "song_ids": ["id1", ...]}'
    )
    user_msg = f"Вайб: {prompt.strip()}\n\nКаталог:\n{json.dumps(rows, ensure_ascii=False)}"
    data = chat_json_with_searxng(llm, system, user_msg, temperature=0.3, max_steps=3, reasoning="low")

    seen = set()
    valid_ids = []
    for sid in (data.get("song_ids") or []):
        s = str(sid)
        if s in by_id and s not in seen:
            seen.add(s)
            valid_ids.append(s)
    if not valid_ids:
        raise RuntimeError("Не нашлось подходящих треков под этот вайб")

    return {
        "title": str(data.get("title") or prompt.strip()[:40]).strip(),
        "song_ids": valid_ids[:count],
    }
