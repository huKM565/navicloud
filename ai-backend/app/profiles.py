import json
import os
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from scipy.ndimage import median_filter
from scipy.signal import stft

from app.clients import DATA_DIR, MUSIC_DIR, LlmClient, chat_json_with_searxng
from app.tags import list_audio_files, read_existing_lyrics, read_track_info

PROFILES_PATH = os.path.join(DATA_DIR, "track_profiles.json")
PROFILE_VERSION = 2
DSP_SR = 22050
DSP_MAX_SEC = 75
BATCH_SIZE = 25

LRC_TS_RE = re.compile(r"\[\d{1,2}:\d{2}(?:\.\d{1,3})?\]")
LRC_META_RE = re.compile(r"^\[[a-z]{2,8}:.*\]$", re.IGNORECASE)
PITCH_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
KS_MAJOR = np.array([6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88], dtype=np.float64)
KS_MINOR = np.array([6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17], dtype=np.float64)

_PROFILES_LOCK = threading.Lock()
_PROFILES_CACHE: dict[str, dict] = {}
_PROFILES_LOADED = False

PROFILE_SYSTEM_PROMPT = (
    "Ты музыкальный аналитик. Тебе дан батч треков с метаданными, реальными DSP-характеристиками звука (dsp) и фрагментом текста песни (lyrics_excerpt, если есть).\n"
    "Расшифровка dsp:\n"
    "- bpm: темп (ударов/мин)\n"
    "- mode/key: лад (minor/major) и тональность\n"
    "- dsp_energy (1..10): объективная акустическая энергия\n"
    "- rms_db: громкость (чем ближе к 0, тем громче; -14..-20 тише/мягче, -6..-9 громко/плотно)\n"
    "- dynamic_range_db: динамический диапазон (мало 4..7 = плотный компрессированный звук, много 10..18 = мягкий/акустический)\n"
    "- percussive_pct: доля ударных/транзиентов в % vs мелодия/вокал/пэды (низкий = атмосферно/мелодично, высокий = жёсткий ритм/барабаны)\n"
    "- bass_pct / high_pct / brightness_hz: баланс частот и яркость\n"
    "- onset_rate: плотность ударов в секунду\n\n"
    "Твоя задача — для КАЖДОГО трека в батче составить точный и честный паспорт его реального настроения и звучания.\n"
    "Жёсткие правила:\n"
    "1. Если трек без текста (инструментал/фонк/электроника/волна) или ты НЕ уверен на 100% в реальном вайбе/поджанре трека — "
    "ОБЯЗАТЕЛЬНО проверь его через SearXNG (можно до 4 треков за один search).\n"
    "2. НИКОГДА не вешай ярлык «жёсткий кач / агрессия» по одному лишь имени артиста или жанру «фонк/рэп/электроника». "
    "Меланхоличный/атмосферный/ночной фонк (например DVRST — Close Eyes, Izzamuzzic — Shootout, wave/chill phonk) — это грустный/атмосферный/ночной вайб, а НЕ жёсткий кач!\n"
    "3. По тексту (lyrics_excerpt) и поиску различай: грустный/депрессивный/лиричный, романтичный, весёлый/мемный/стёбный (напр. 5opka, пародии), ностальгичный, спокойный/чилл, и реально агрессивный/жёсткий кач.\n"
    "4. energy (1..10): оценивай субъективную боевую/танцевальную энергичность с учётом и dsp, и настроения (у грустного/меланхоличного трека energy обычно 3..6, даже если громкий бит; 8..10 только у реально жёстких/драйвовых/агрессивных треков).\n"
    "Рассуждай максимально кратко и сразу верни ТОЛЬКО JSON-объект вида:\n"
    '{"profiles": [{"key": "...", "subgenre": "точный поджанр на русском", "mood": ["настроение1", "настроение2"], "energy": 5, "vibe": "короткое описание вайба 5-10 слов на русском", "vocal": "ru|en|inst|mix"}]}'
)


def _load_cache_locked():
    global _PROFILES_LOADED, _PROFILES_CACHE
    if _PROFILES_LOADED:
        return
    if os.path.isfile(PROFILES_PATH):
        try:
            data = json.load(open(PROFILES_PATH, encoding="utf-8"))
            if isinstance(data, dict):
                _PROFILES_CACHE = data
        except Exception:
            _PROFILES_CACHE = {}
    _PROFILES_LOADED = True


def _save_cache_locked():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = PROFILES_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(_PROFILES_CACHE, fh, ensure_ascii=False)
        os.replace(tmp, PROFILES_PATH)
    except Exception:
        pass


def get_profiles_stats() -> dict:
    with _PROFILES_LOCK:
        _load_cache_locked()
        total = len(_PROFILES_CACHE)
        with_dsp = sum(1 for v in _PROFILES_CACHE.values() if v.get("dsp"))
        with_passport = sum(1 for v in _PROFILES_CACHE.values() if v.get("passport"))
    return {"cached": total, "with_dsp": with_dsp, "with_passport": with_passport}


def clear_profiles_cache():
    with _PROFILES_LOCK:
        _load_cache_locked()
        _PROFILES_CACHE.clear()
        _save_cache_locked()


def _track_sig(file_path: str) -> dict | None:
    try:
        st = os.stat(file_path)
        sig = {"size": int(st.st_size), "mtime": round(float(st.st_mtime), 2)}
    except OSError:
        return None
    lrc_path = os.path.splitext(file_path)[0] + ".lrc"
    try:
        lst = os.stat(lrc_path)
        sig["lrc_size"] = int(lst.st_size)
        sig["lrc_mtime"] = round(float(lst.st_mtime), 2)
    except OSError:
        sig["lrc_size"] = 0
        sig["lrc_mtime"] = 0.0
    return sig


def read_lyrics_excerpt(file_path: str, max_chars: int = 420) -> str:
    raw, _ = read_existing_lyrics(file_path)
    if not raw:
        return ""
    lines = []
    seen = set()
    for ln in raw.splitlines():
        s = ln.strip()
        if not s or LRC_META_RE.match(s):
            continue
        s = LRC_TS_RE.sub("", s).strip()
        if len(s) < 2:
            continue
        key = s.lower()
        if key in seen:
            continue
        seen.add(key)
        lines.append(s)
        if sum(len(x) + 3 for x in lines) >= max_chars + 80:
            break
    out = " / ".join(lines).strip()
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0].strip() + "…"
    return out


def _estimate_key_mode(freqs: np.ndarray, harmonic_power: np.ndarray) -> tuple[str, str]:
    mask = (freqs >= 65.0) & (freqs <= 2100.0)
    if not np.any(mask):
        return "", ""
    f_sel = freqs[mask]
    p_sel = harmonic_power[mask].mean(axis=1)
    midi = np.round(12.0 * np.log2(f_sel / 440.0) + 69.0).astype(np.int32)
    chroma = np.zeros(12, dtype=np.float64)
    np.add.at(chroma, midi % 12, p_sel)
    if chroma.sum() <= 1e-12:
        return "", ""
    c_norm = chroma - chroma.mean()
    c_std = np.linalg.norm(c_norm)
    if c_std <= 1e-12:
        return "", ""
    c_norm /= c_std

    best_score = -2.0
    best_key = ""
    best_mode = ""
    for mode_name, template in (("major", KS_MAJOR), ("minor", KS_MINOR)):
        t_base = template - template.mean()
        t_base /= np.linalg.norm(t_base)
        for shift in range(12):
            rot = np.roll(t_base, shift)
            score = float(np.dot(c_norm, rot))
            if score > best_score:
                best_score = score
                best_mode = mode_name
                best_key = f"{PITCH_NAMES[shift]}{'m' if mode_name == 'minor' else ''}"
    return best_key, best_mode


def analyze_audio_dsp(file_path: str, duration: int = 0) -> dict:
    if not file_path or not os.path.isfile(file_path):
        return {}
    start_sec = 15 if duration > 95 else (int(duration * 0.12) if duration > 30 else 0)
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin",
        "-ss", str(start_sec), "-t", str(DSP_MAX_SEC),
        "-i", file_path,
        "-ac", "1", "-ar", str(DSP_SR),
        "-f", "f32le", "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=25)
    except Exception:
        return {}
    if proc.returncode != 0 or len(proc.stdout) < DSP_SR * 4 * 2:
        return {}
    n_bytes = len(proc.stdout) - (len(proc.stdout) % 4)
    y = np.frombuffer(proc.stdout[:n_bytes], dtype=np.float32)
    if y.size < DSP_SR * 2:
        return {}
    y = np.nan_to_num(y, nan=0.0, posinf=0.0, neginf=0.0)
    analyzed_sec = y.size / float(DSP_SR)

    nperseg = 2048
    hop = 512
    freqs, _, zxx = stft(y, fs=DSP_SR, nperseg=nperseg, noverlap=nperseg - hop, boundary=None)
    mag = np.abs(zxx)
    if mag.ndim != 2 or mag.shape[1] < 20:
        return {}
    power = mag * mag

    n_frames = (y.size - nperseg) // hop + 1
    if n_frames < 10:
        return {}
    stride = y.strides[0]
    frames = np.lib.stride_tricks.as_strided(
        y, shape=(n_frames, nperseg), strides=(hop * stride, stride)
    )
    frame_rms = np.sqrt(np.mean(frames * frames, axis=1) + 1e-12)
    frame_db = 20.0 * np.log10(frame_rms + 1e-7)
    peak_db = float(np.max(frame_db))
    active = frame_db[frame_db > peak_db - 35.0]
    if active.size < 5:
        active = frame_db
    rms_db = round(float(np.median(active)), 1)
    dynamic_range_db = round(float(np.percentile(active, 95) - np.percentile(active, 20)), 1)

    total_p = float(np.sum(power)) + 1e-12
    bass_pct = round(100.0 * float(np.sum(power[(freqs >= 20.0) & (freqs < 150.0)])) / total_p)
    mid_pct = round(100.0 * float(np.sum(power[(freqs >= 150.0) & (freqs < 2000.0)])) / total_p)
    high_pct = round(100.0 * float(np.sum(power[(freqs >= 2000.0) & (freqs <= 8500.0)])) / total_p)

    col_sum = np.sum(mag, axis=0) + 1e-12
    centroids = np.sum(freqs[:, None] * mag, axis=0) / col_sum
    energy_weights = np.sum(power, axis=0)
    w_sum = float(np.sum(energy_weights)) + 1e-12
    brightness_hz = int(round(float(np.sum(centroids * energy_weights) / w_sum)))

    k_t = min(17, mag.shape[1] if mag.shape[1] % 2 == 1 else mag.shape[1] - 1)
    k_f = min(17, mag.shape[0] if mag.shape[0] % 2 == 1 else mag.shape[0] - 1)
    h_mag = median_filter(mag, size=(1, max(3, k_t)))
    p_mag = median_filter(mag, size=(max(3, k_f), 1))
    h_pow = float(np.sum(h_mag * h_mag))
    p_pow = float(np.sum(p_mag * p_mag))
    percussive_pct = round(100.0 * p_pow / (h_pow + p_pow + 1e-12))

    log_mag = np.log1p(10.0 * mag)
    flux = np.maximum(0.0, np.diff(log_mag, axis=1)).mean(axis=0)
    win = 21
    if flux.size > win:
        kernel = np.ones(win, dtype=np.float64) / win
        local_avg = np.convolve(flux, kernel, mode="same")
        env = np.maximum(0.0, flux - local_avg)
    else:
        env = flux

    fps = DSP_SR / float(hop)
    thr = float(np.mean(env) + 0.7 * np.std(env))
    min_gap = max(1, int(round(0.12 * fps)))
    onset_count = 0
    last_idx = -min_gap
    for i in range(1, env.size - 1):
        if i - last_idx >= min_gap and env[i] > thr and env[i] >= env[i - 1] and env[i] >= env[i + 1]:
            onset_count += 1
            last_idx = i
    onset_rate = round(onset_count / max(1.0, analyzed_sec), 2)

    bpm = 0
    env_zero = env - np.mean(env)
    if float(np.std(env_zero)) > 1e-6:
        k_min = max(1, int(round(60.0 * fps / 185.0)))
        k_max = min(env_zero.size // 2, int(round(60.0 * fps / 65.0)))
        if k_max > k_min:
            best_val = -1e9
            best_k = 0
            for k in range(k_min, k_max + 1):
                ac = float(np.dot(env_zero[:-k], env_zero[k:])) / (env_zero.size - k)
                cand_bpm = 60.0 * fps / k
                prior = float(np.exp(-0.5 * ((cand_bpm - 118.0) / 48.0) ** 2))
                val = ac * prior
                if val > best_val:
                    best_val = val
                    best_k = k
            if best_k > 0:
                bpm = int(round(60.0 * fps / best_k))

    key_name, mode_name = _estimate_key_mode(freqs, h_mag * h_mag)

    loud_n = min(1.0, max(0.0, (rms_db + 22.0) / 16.0))
    perc_n = min(1.0, max(0.0, (percussive_pct - 10.0) / 50.0))
    onset_n = min(1.0, max(0.0, (onset_rate - 1.0) / 5.0))
    bright_n = min(1.0, max(0.0, (brightness_hz - 900.0) / 2400.0))
    high_n = min(1.0, max(0.0, (high_pct - 2.0) / 22.0))
    score = 0.30 * loud_n + 0.25 * perc_n + 0.20 * onset_n + 0.15 * bright_n + 0.10 * high_n
    dsp_energy = max(1, min(10, int(round(1.0 + 9.0 * score))))

    return {
        "bpm": bpm,
        "key": key_name,
        "mode": mode_name,
        "dsp_energy": dsp_energy,
        "rms_db": rms_db,
        "dynamic_range_db": dynamic_range_db,
        "percussive_pct": percussive_pct,
        "bass_pct": bass_pct,
        "mid_pct": mid_pct,
        "high_pct": high_pct,
        "brightness_hz": brightness_hz,
        "onset_rate": onset_rate,
    }


def _norm_key(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip().lower().replace("ё", "е"))


def _build_disk_index() -> dict:
    by_base: dict[str, str] = {}
    by_pair: dict[tuple[str, str], str] = {}
    by_title: dict[str, list[tuple[str, int, str]]] = {}
    if not os.path.isdir(MUSIC_DIR):
        return {"by_base": by_base, "by_pair": by_pair, "by_title": by_title}
    for path in list_audio_files(MUSIC_DIR):
        by_base[os.path.basename(path).lower()] = path
        info = read_track_info(path, MUSIC_DIR)
        na = _norm_key(info.get("artist") or "")
        nt = _norm_key(info.get("title") or "")
        dur = int(info.get("duration") or 0)
        if nt:
            if na and (na, nt) not in by_pair:
                by_pair[(na, nt)] = path
            by_title.setdefault(nt, []).append((na, dur, path))
    return {"by_base": by_base, "by_pair": by_pair, "by_title": by_title}


def _resolve_song_file(song: dict, disk_index: dict) -> tuple[str, str]:
    rel = str(song.get("path") or "").strip().lstrip("/")
    if rel:
        candidate = os.path.join(MUSIC_DIR, rel)
        if os.path.isfile(candidate):
            return rel, candidate
        base = os.path.basename(rel).lower()
        hit = disk_index["by_base"].get(base)
        if hit:
            return os.path.relpath(hit, MUSIC_DIR), hit

    na = _norm_key(str(song.get("artist") or ""))
    nt = _norm_key(str(song.get("title") or ""))
    dur = int(song.get("duration") or 0)
    if na and nt:
        hit = disk_index["by_pair"].get((na, nt))
        if hit:
            return os.path.relpath(hit, MUSIC_DIR), hit
    if nt and nt in disk_index["by_title"]:
        cands = disk_index["by_title"][nt]
        if len(cands) == 1:
            hit = cands[0][2]
            return os.path.relpath(hit, MUSIC_DIR), hit
        if na:
            for ca, _, p in cands:
                if ca and (na in ca or ca in na):
                    return os.path.relpath(p, MUSIC_DIR), p
        if dur > 0:
            best = min(cands, key=lambda x: abs(x[1] - dur))
            if abs(best[1] - dur) <= 4:
                return os.path.relpath(best[2], MUSIC_DIR), best[2]
        return os.path.relpath(cands[0][2], MUSIC_DIR), cands[0][2]

    if nt:
        for base_name, path in disk_index["by_base"].items():
            nb = _norm_key(base_name)
            if nt in nb and (not na or any(tok in nb for tok in re.split(r"[,&]+", na) if len(tok.strip()) >= 2)):
                return os.path.relpath(path, MUSIC_DIR), path

    fallback_key = f"id:{song.get('id') or f'{na}-{nt}'}"
    return fallback_key, ""


def _profile_batch_with_llm(batch_items: list[dict], llm: LlmClient, progress_cb=None, pct: int = 30, done: int = 0, total: int = 0) -> dict[str, dict]:
    payload = []
    for item in batch_items:
        row = {
            "key": item["key"],
            "artist": item["artist"],
            "title": item["title"],
            "genre": item["genre"],
        }
        if item.get("album"):
            row["album"] = item["album"]
        if item.get("year"):
            row["year"] = item["year"]
        if item.get("duration"):
            row["duration"] = item["duration"]
        if item.get("dsp"):
            row["dsp"] = item["dsp"]
        if item.get("lyrics_excerpt"):
            row["lyrics_excerpt"] = item["lyrics_excerpt"]
        payload.append(row)

    user_msg = f"Составь паспорта для {len(payload)} треков:\n{json.dumps(payload, ensure_ascii=False)}"
    data = chat_json_with_searxng(
        llm,
        PROFILE_SYSTEM_PROMPT,
        user_msg,
        temperature=0.2,
        max_steps=4,
        progress_cb=progress_cb,
        progress_pct=pct,
        progress_done=done,
        progress_total=total,
        reasoning="low",
    )
    items = data.get("profiles") if isinstance(data, dict) else (data if isinstance(data, list) else [])
    parsed: dict[str, dict] = {}
    for entry in items:
        if not isinstance(entry, dict):
            continue
        k = str(entry.get("key") or "").strip()
        if not k:
            continue
        mood_raw = entry.get("mood")
        if isinstance(mood_raw, list):
            mood = [str(m).strip() for m in mood_raw if str(m).strip()][:4]
        elif isinstance(mood_raw, str) and mood_raw.strip():
            mood = [x.strip() for x in mood_raw.split(",") if x.strip()][:4]
        else:
            mood = []
        try:
            energy = max(1, min(10, int(round(float(entry.get("energy", 5))))))
        except (TypeError, ValueError):
            energy = 5
        parsed[k] = {
            "subgenre": str(entry.get("subgenre") or "").strip()[:60],
            "mood": mood,
            "energy": energy,
            "vibe": str(entry.get("vibe") or "").strip()[:140],
            "vocal": str(entry.get("vocal") or "").strip()[:16],
        }
    return parsed


def ensure_track_profiles(
    songs: list[dict],
    llm: LlmClient | None = None,
    progress_cb=None,
    run_llm: bool = True,
    force_rebuild: bool = False,
    pct_start: int = 8,
    pct_end: int = 58,
) -> dict[str, dict]:
    disk_index = _build_disk_index()
    resolved: list[dict] = []
    for s in songs:
        sid = str(s.get("id") or "").strip()
        if not sid:
            continue
        key, fpath = _resolve_song_file(s, disk_index)
        sig = _track_sig(fpath) if fpath else None
        resolved.append({
            "id": sid,
            "key": key,
            "file_path": fpath,
            "sig": sig,
            "artist": str(s.get("artist") or "").strip(),
            "title": str(s.get("title") or "").strip(),
            "album": str(s.get("album") or "").strip(),
            "genre": str(s.get("genre") or "").strip(),
            "year": int(s["year"]) if s.get("year") else 0,
            "duration": int(s.get("duration") or 0),
        })

    with _PROFILES_LOCK:
        _load_cache_locked()
        snapshot = {k: dict(v) for k, v in _PROFILES_CACHE.items()}

    need_dsp: list[dict] = []
    for item in resolved:
        cached = None if force_rebuild else snapshot.get(item["key"])
        same_file = (
            cached is not None
            and cached.get("version") == PROFILE_VERSION
            and cached.get("sig") == item["sig"]
        )
        if same_file and (cached.get("dsp") or not item["file_path"]):
            item["dsp"] = cached.get("dsp") or {}
            item["lyrics_excerpt"] = cached.get("lyrics_excerpt") or ""
        else:
            need_dsp.append(item)

    if need_dsp:
        if progress_cb:
            progress_cb(pct_start, 0, len(need_dsp), f"анализирую звук и тексты ({len(need_dsp)} треков)")

        def _compute_local(it: dict) -> tuple[str, dict, str]:
            dsp = analyze_audio_dsp(it["file_path"], it["duration"]) if it["file_path"] else {}
            lyr = read_lyrics_excerpt(it["file_path"]) if it["file_path"] else ""
            return it["key"], dsp, lyr

        with ThreadPoolExecutor(max_workers=6) as pool:
            for idx, (key, dsp, lyr) in enumerate(pool.map(_compute_local, need_dsp), 1):
                target = need_dsp[idx - 1]
                target["dsp"] = dsp
                target["lyrics_excerpt"] = lyr
                prev = snapshot.get(key) or {}
                meta_unchanged = (
                    not force_rebuild
                    and prev.get("version") == PROFILE_VERSION
                    and prev.get("sig") == target["sig"]
                    and prev.get("meta_tag") == f"{target['artist']}|{target['title']}|{target['genre']}"
                )
                entry = {
                    "version": PROFILE_VERSION,
                    "sig": target["sig"],
                    "meta_tag": f"{target['artist']}|{target['title']}|{target['genre']}",
                    "dsp": dsp,
                    "lyrics_excerpt": lyr,
                    "passport": prev.get("passport") if meta_unchanged else None,
                    "updated_at": time.time(),
                }
                snapshot[key] = entry
                if progress_cb and (idx % 10 == 0 or idx == len(need_dsp)):
                    span = max(1, (pct_end - pct_start) // 4)
                    pct = pct_start + int(idx * span / max(1, len(need_dsp)))
                    progress_cb(pct, idx, len(need_dsp), f"анализ звука: {idx}/{len(need_dsp)}")

        with _PROFILES_LOCK:
            _load_cache_locked()
            for it in need_dsp:
                _PROFILES_CACHE[it["key"]] = snapshot[it["key"]]
            _save_cache_locked()

    if run_llm and llm is not None:
        need_llm: list[dict] = []
        for item in resolved:
            cached = snapshot.get(item["key"])
            meta_tag = f"{item['artist']}|{item['title']}|{item['genre']}"
            has_valid_passport = (
                not force_rebuild
                and cached is not None
                and cached.get("version") == PROFILE_VERSION
                and cached.get("sig") == item["sig"]
                and cached.get("meta_tag") == meta_tag
                and isinstance(cached.get("passport"), dict)
                and bool(cached["passport"].get("mood"))
            )
            if not has_valid_passport:
                need_llm.append(item)

        if need_llm:
            llm_pct_start = pct_start + max(2, (pct_end - pct_start) // 4)
            total = len(need_llm)
            done = 0
            for start in range(0, total, BATCH_SIZE):
                batch = need_llm[start:start + BATCH_SIZE]
                pct = llm_pct_start + int(done * (pct_end - llm_pct_start) / max(1, total))
                if progress_cb:
                    progress_cb(pct, done, total, f"изучаю настроение треков (LLM + SearXNG): {done}/{total}")
                try:
                    passports = _profile_batch_with_llm(batch, llm, progress_cb=progress_cb, pct=pct, done=done, total=total)
                except Exception as exc:
                    print(f"[profiles] batch {start} failed: {exc}", flush=True)
                    passports = {}
                with _PROFILES_LOCK:
                    _load_cache_locked()
                    for it in batch:
                        p = passports.get(it["key"])
                        cur = dict(snapshot.get(it["key"]) or {})
                        cur["version"] = PROFILE_VERSION
                        cur["sig"] = it["sig"]
                        cur["meta_tag"] = f"{it['artist']}|{it['title']}|{it['genre']}"
                        cur["dsp"] = it.get("dsp") or cur.get("dsp") or {}
                        cur["lyrics_excerpt"] = it.get("lyrics_excerpt") if "lyrics_excerpt" in it else (cur.get("lyrics_excerpt") or "")
                        if p:
                            cur["passport"] = p
                        cur["updated_at"] = time.time()
                        snapshot[it["key"]] = cur
                        _PROFILES_CACHE[it["key"]] = cur
                    _save_cache_locked()
                done += len(batch)

    by_song_id: dict[str, dict] = {}
    for item in resolved:
        entry = snapshot.get(item["key"])
        if entry:
            by_song_id[item["id"]] = entry
    return by_song_id


def index_single_file(file_path: str, llm: LlmClient) -> dict | None:
    if not file_path or not os.path.isfile(file_path):
        return None
    info = read_track_info(file_path, MUSIC_DIR)
    rel = info["rel_path"]
    sig = _track_sig(file_path)
    dsp = analyze_audio_dsp(file_path, info.get("duration") or 0)
    lyr = read_lyrics_excerpt(file_path)
    item = {
        "key": rel,
        "artist": info["artist"],
        "title": info["title"],
        "album": info["album"],
        "genre": info["genre"],
        "year": int(info["year"]) if str(info["year"]).isdigit() else 0,
        "duration": info.get("duration") or 0,
        "dsp": dsp,
        "lyrics_excerpt": lyr,
    }
    passports = {}
    try:
        passports = _profile_batch_with_llm([item], llm)
    except Exception:
        pass
    entry = {
        "version": PROFILE_VERSION,
        "sig": sig,
        "meta_tag": f"{item['artist']}|{item['title']}|{item['genre']}",
        "dsp": dsp,
        "lyrics_excerpt": lyr,
        "passport": passports.get(rel),
        "updated_at": time.time(),
    }
    with _PROFILES_LOCK:
        _load_cache_locked()
        _PROFILES_CACHE[rel] = entry
        _save_cache_locked()
    return entry
