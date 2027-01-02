import hashlib
import json
import os
import threading
import time
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from app.clients import (
    DATA_DIR,
    LLM_URL,
    MUSIC_DIR,
    MUSIC_TRASH_DIR,
    NAVIDROME_PASSWORD,
    NAVIDROME_USER,
    WHISPER_URL,
    LlmClient,
    NavidromeClient,
    WhisperClient,
    make_http_client,
)
from app.downloader import download_and_tag, search_youtube
from app.duplicates import move_to_trash, scan_duplicates
from app.lyrics import batch_generate_lyrics, resolve_single_lyrics
from app.playlists import auto_build_playlists, build_vibe_queue, improve_playlist, prompt_build_playlist
from app.profiles import ensure_track_profiles, get_profiles_stats
from app.tags import list_audio_files, propose_tags_for_tracks, read_track_info, write_track_tags
from app.watcher import get_watcher_status, start_music_watcher

app = FastAPI(title="navicloud-ai")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.middleware("http")
async def private_network_header(request, call_next):
    response = await call_next(request)
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    return response


llm_client = LlmClient()
whisper_client = WhisperClient()

AUTH_CACHE: dict[str, float] = {}
AUTH_LOCK = threading.Lock()
LAST_ND_CREDS: list[str] = []

STATE_LOCK = threading.Lock()
JOB_STATE = {
    "id": "",
    "kind": "",
    "status": "idle",
    "stage": "",
    "progress": 0,
    "done": 0,
    "total": 0,
    "error": "",
    "playlists_created": [],
    "scan_id": "",
    "summary": "",
}

SCANS_PATH = os.path.join(DATA_DIR, "scans.json")
SCANS_LOCK = threading.Lock()
TAG_SCANS: dict[str, list[dict]] = {}
DUP_SCANS: dict[str, list[dict]] = {}


def _load_scans():
    if not os.path.isfile(SCANS_PATH):
        return
    try:
        data = json.load(open(SCANS_PATH, encoding="utf-8"))
        if isinstance(data, dict):
            with SCANS_LOCK:
                if isinstance(data.get("tags"), dict):
                    TAG_SCANS.update(data["tags"])
                if isinstance(data.get("dups"), dict):
                    DUP_SCANS.update(data["dups"])
    except Exception:
        pass


def _save_scans():
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with SCANS_LOCK:
            payload = {"tags": dict(TAG_SCANS), "dups": dict(DUP_SCANS)}
        tmp = SCANS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, SCANS_PATH)
    except Exception:
        pass


_load_scans()


def verify_navidrome(user: str, password: str) -> NavidromeClient:
    if not user or not password:
        raise HTTPException(401, "Требуются логин и пароль Navidrome")
    key = hashlib.sha256(f"{user}:{password}".encode("utf-8")).hexdigest()
    now = time.time()
    nd = NavidromeClient(user, password)
    with AUTH_LOCK:
        exp = AUTH_CACHE.get(key, 0.0)
    if exp > now:
        with AUTH_LOCK:
            LAST_ND_CREDS[:] = [user, password]
        return nd
    try:
        nd.ping()
    except Exception as exc:
        raise HTTPException(401, f"Ошибка авторизации Navidrome: {exc}")
    with AUTH_LOCK:
        AUTH_CACHE[key] = now + 120.0
        LAST_ND_CREDS[:] = [user, password]
    return nd


def _get_watcher_nd_client() -> NavidromeClient | None:
    if NAVIDROME_USER and NAVIDROME_PASSWORD:
        return NavidromeClient(NAVIDROME_USER, NAVIDROME_PASSWORD)
    with AUTH_LOCK:
        if len(LAST_ND_CREDS) == 2:
            return NavidromeClient(LAST_ND_CREDS[0], LAST_ND_CREDS[1])
    return None


def _is_job_busy() -> bool:
    with STATE_LOCK:
        return JOB_STATE["status"] == "running"


@app.on_event("startup")
def _startup_watcher():
    start_music_watcher(llm_client, _is_job_busy, _get_watcher_nd_client)


def set_job(**kwargs):
    with STATE_LOCK:
        JOB_STATE.update(kwargs)


def get_job() -> dict:
    with STATE_LOCK:
        return dict(JOB_STATE)


def start_background_job(kind: str, stage: str, fn):
    with STATE_LOCK:
        if JOB_STATE["status"] == "running":
            raise HTTPException(409, f"Уже выполняется задача: {JOB_STATE['stage'] or JOB_STATE['kind']}")
        job_id = uuid4().hex[:10]
        JOB_STATE.update({
            "id": job_id,
            "kind": kind,
            "status": "running",
            "stage": stage,
            "progress": 1,
            "done": 0,
            "total": 0,
            "error": "",
            "scan_id": "",
            "summary": "",
        })

    def runner():
        try:
            fn(job_id)
        except Exception as exc:
            set_job(status="failed", stage="", error=str(exc)[:400])

    threading.Thread(target=runner, daemon=True).start()
    return {"status": "started", "job_id": job_id}


class AuthBody(BaseModel):
    u: str
    p: str


class AutoPlaylistBody(AuthBody):
    max_playlists: int = 12


class FixAllLibraryBody(AuthBody):
    fix_tags: bool = True
    fix_lyrics: bool = True
    only_needed: bool = True
    use_whisper: bool = False
    lyrics_limit: int = 0


class PromptPlaylistBody(AuthBody):
    prompt: str
    name: str = ""
    max_songs: int = 35


class ImprovePlaylistBody(AuthBody):
    playlist_id: str
    instruction: str = ""


class VibeQueueBody(AuthBody):
    prompt: str
    count: int = 20


class TagScanBody(AuthBody):
    only_needed: bool = True
    limit: int = 0


class TagApplyBody(AuthBody):
    scan_id: str
    files: list[str] = []


class LyricsBatchBody(AuthBody):
    only_missing: bool = True
    use_whisper: bool = False
    limit: int = 30


class DownloadSearchBody(AuthBody):
    query: str
    limit: int = 5


class DownloadFetchBody(AuthBody):
    url: str


class DupApplyBody(AuthBody):
    scan_id: str
    files: list[str] = []


@app.get("/health")
def health():
    llm_model = ""
    try:
        base = LLM_URL[:-3] if LLM_URL.endswith("/v1") else LLM_URL
        with make_http_client(timeout=3.0) as c:
            r = c.get(f"{base}/health")
            if r.status_code == 200:
                llm_model = str(((r.json().get("active") or {}).get("model")) or "local")
    except Exception:
        pass
    whisper_ok = False
    try:
        with make_http_client(timeout=3.0) as c:
            whisper_ok = c.get(f"{WHISPER_URL}/health").status_code == 200
    except Exception:
        pass
    files = list_audio_files(MUSIC_DIR) if os.path.isdir(MUSIC_DIR) else []
    return {
        "status": "ok",
        "llm_model": llm_model,
        "whisper_ok": whisper_ok,
        "music_files": len(files),
    }


@app.get("/status")
def status():
    return get_job()


@app.get("/api/watcher/status")
def watcher_status():
    return get_watcher_status()


@app.post("/api/profiles/status")
def api_profiles_status(body: AuthBody):
    verify_navidrome(body.u, body.p)
    return get_profiles_stats()


@app.post("/api/profiles/rebuild")
def api_profiles_rebuild(body: AuthBody):
    nd = verify_navidrome(body.u, body.p)

    def task(_jid):
        def cb(pct, done, total, stage):
            set_job(progress=pct, done=done, total=total, stage=stage)
        songs = nd.all_songs()
        profiles = ensure_track_profiles(
            songs, llm_client, progress_cb=cb, run_llm=True, force_rebuild=True, pct_start=5, pct_end=98
        )
        set_job(
            status="done",
            stage="",
            progress=100,
            summary=f"Проиндексировано треков: {len(profiles)}",
        )

    return start_background_job("profiles_rebuild", "индексация профилей треков (звук + тексты + SearXNG)", task)


@app.post("/run")
def legacy_run(u: str = Query(""), p: str = Query("")):
    nd = verify_navidrome(u, p)

    def task(_jid):
        def cb(pct, done, total, stage):
            set_job(progress=pct, done=done, total=total, stage=stage)
        created = auto_build_playlists(nd, llm_client, max_playlists=12, progress_cb=cb)
        set_job(
            status="done",
            stage="",
            progress=100,
            playlists_created=created,
            summary=f"Собрано плейлистов: {len(created)}",
        )

    return start_background_job("playlists_auto", "сборка AI-плейлистов", task)


@app.get("/lyrics_one")
def lyrics_one(
    artist: str = Query(""),
    title: str = Query(""),
    u: str = Query(""),
    p: str = Query(""),
    whisper: bool = Query(False),
):
    nd = verify_navidrome(u, p)
    res = resolve_single_lyrics(
        artist=artist,
        title=title,
        llm=llm_client,
        whisper=whisper_client,
        use_whisper=whisper,
        save_to_disk=True,
    )
    if res.get("lyrics") and res.get("source") not in {"local", "none"}:
        threading.Thread(target=nd.start_scan, kwargs={"full": False}, daemon=True).start()
    return res


@app.post("/api/playlists/list")
def api_playlists_list(body: AuthBody):
    nd = verify_navidrome(body.u, body.p)
    pls = nd.playlists()
    return {
        "playlists": [
            {
                "id": str(pl.get("id") or ""),
                "name": str(pl.get("name") or ""),
                "songs": int(pl.get("songCount") or 0),
            }
            for pl in pls
        ]
    }


@app.post("/api/playlists/auto")
def api_playlists_auto(body: AutoPlaylistBody):
    nd = verify_navidrome(body.u, body.p)

    def task(_jid):
        def cb(pct, done, total, stage):
            set_job(progress=pct, done=done, total=total, stage=stage)
        created = auto_build_playlists(nd, llm_client, max_playlists=max(3, min(15, body.max_playlists)), progress_cb=cb)
        set_job(
            status="done",
            stage="",
            progress=100,
            playlists_created=created,
            summary=f"Собрано плейлистов: {len(created)}",
        )

    return start_background_job("playlists_auto", "авто-разбор библиотеки на плейлисты", task)


@app.post("/api/library/fix_all")
def api_library_fix_all(body: FixAllLibraryBody):
    nd = verify_navidrome(body.u, body.p)
    if not body.fix_tags and not body.fix_lyrics:
        raise HTTPException(400, "Выбери хотя бы теги или тексты")

    def task(_jid):
        tags_ok = 0
        tags_total = 0
        lyrics_written = 0
        lyrics_total = 0

        if body.fix_tags:
            files = list_audio_files(MUSIC_DIR)
            tracks = [read_track_info(p, MUSIC_DIR) for p in files]

            def tag_cb(done, total, stage):
                base = 45 if body.fix_lyrics else 80
                pct = max(3, int(done * base / max(1, total)))
                set_job(progress=pct, done=done, total=total, stage=stage)

            proposals = propose_tags_for_tracks(tracks, llm_client, progress_cb=tag_cb, only_needed=body.only_needed)
            tags_total = len(proposals)
            for idx, item in enumerate(proposals):
                base_start = 45 if body.fix_lyrics else 80
                base_span = 15 if body.fix_lyrics else 15
                pct = base_start + int((idx + 1) * base_span / max(1, tags_total))
                set_job(
                    progress=pct,
                    done=idx + 1,
                    total=tags_total,
                    stage=f"пишу теги и обложку: {item['new_artist']} — {item['new_title']}"[:80],
                )
                try:
                    if write_track_tags(item):
                        tags_ok += 1
                except Exception:
                    pass

        if body.fix_lyrics:
            start_pct = 60 if body.fix_tags else 5
            span_pct = 35 if body.fix_tags else 90

            def lyr_cb(done, total, stage):
                pct = start_pct + int(done * span_pct / max(1, total))
                set_job(progress=min(96, pct), done=done, total=total, stage=stage)

            lres = batch_generate_lyrics(
                llm=llm_client,
                whisper=whisper_client,
                only_missing=body.only_needed,
                use_whisper=body.use_whisper,
                limit=body.lyrics_limit,
                progress_cb=lyr_cb,
            )
            lyrics_written = lres["written"]
            lyrics_total = lres["total"]

        set_job(progress=97, stage="запускаю рескан Navidrome")
        nd.start_scan(full=False)
        parts = []
        if body.fix_tags:
            parts.append(f"теги/обложки: {tags_ok}/{tags_total}")
        if body.fix_lyrics:
            parts.append(f"тексты: {lyrics_written}/{lyrics_total}")
        set_job(
            status="done",
            stage="",
            progress=100,
            summary="Готово — " + ", ".join(parts) + ", запущен рескан Navidrome",
        )

    return start_background_job("library_fix_all", "привожу треки в порядок (теги, обложки, тексты)", task)


@app.post("/api/playlists/prompt")
def api_playlists_prompt(body: PromptPlaylistBody):
    nd = verify_navidrome(body.u, body.p)
    if not body.prompt.strip():
        raise HTTPException(400, "Напиши запрос для плейлиста")

    def task(_jid):
        def cb(pct, done, total, stage):
            set_job(progress=pct, done=done, total=total, stage=stage)
        pl = prompt_build_playlist(nd, llm_client, body.prompt, body.name, body.max_songs, progress_cb=cb)
        cur = get_job().get("playlists_created") or []
        merged = [pl] + [x for x in cur if x.get("id") != pl.get("id")]
        set_job(
            status="done",
            stage="",
            progress=100,
            playlists_created=merged[:12],
            summary=f"Создан плейлист «{pl['name']}» ({pl['songs']} треков)",
        )

    return start_background_job("playlists_prompt", "подбор плейлиста по запросу", task)


@app.post("/api/playlists/improve")
def api_playlists_improve(body: ImprovePlaylistBody):
    nd = verify_navidrome(body.u, body.p)
    if not body.playlist_id.strip():
        raise HTTPException(400, "Выбери плейлист")

    def task(_jid):
        def cb(pct, done, total, stage):
            set_job(progress=pct, done=done, total=total, stage=stage)
        res = improve_playlist(nd, llm_client, body.playlist_id, body.instruction, progress_cb=cb)
        set_job(
            status="done",
            stage="",
            progress=100,
            summary=f"«{res['name']}»: {res['songs']} треков (+{res['added']}, -{res['removed']}). {res['summary']}",
        )

    return start_background_job("playlists_improve", "улучшение плейлиста", task)


@app.post("/api/queue/vibe")
def api_queue_vibe(body: VibeQueueBody):
    nd = verify_navidrome(body.u, body.p)
    if not body.prompt.strip():
        raise HTTPException(400, "Напиши настроение или запрос")
    try:
        return build_vibe_queue(nd, llm_client, body.prompt, count=max(5, min(50, body.count)))
    except Exception as exc:
        raise HTTPException(500, str(exc))


@app.post("/api/tags/scan")
def api_tags_scan(body: TagScanBody):
    verify_navidrome(body.u, body.p)

    def task(job_id):
        files = list_audio_files(MUSIC_DIR)
        tracks = [read_track_info(p, MUSIC_DIR) for p in files]
        if body.limit and body.limit > 0:
            tracks = tracks[:body.limit]

        def cb(done, total, stage):
            pct = int(done * 95 / max(1, total))
            set_job(progress=max(5, pct), done=done, total=total, stage=stage)

        proposals = propose_tags_for_tracks(tracks, llm_client, progress_cb=cb, only_needed=body.only_needed)
        with SCANS_LOCK:
            TAG_SCANS[job_id] = proposals
            while len(TAG_SCANS) > 10:
                TAG_SCANS.pop(next(iter(TAG_SCANS)))
        _save_scans()
        set_job(
            status="done",
            stage="",
            progress=100,
            scan_id=job_id,
            summary=f"Найдено треков для правки тегов/обложек: {len(proposals)}",
        )

    return start_background_job("tags_scan", "анализ тегов и поиск обложек", task)


@app.get("/api/tags/scan/{scan_id}")
def api_tags_scan_result(scan_id: str, u: str = Query(""), p: str = Query("")):
    verify_navidrome(u, p)
    items = TAG_SCANS.get(scan_id)
    if items is None:
        raise HTTPException(404, "Скан устарел, запусти повторно")
    return {"scan_id": scan_id, "items": items}


@app.post("/api/tags/apply")
def api_tags_apply(body: TagApplyBody):
    nd = verify_navidrome(body.u, body.p)
    items = TAG_SCANS.get(body.scan_id)
    if items is None:
        raise HTTPException(404, "Скан устарел, запусти повторно")
    selected_set = set(body.files)
    targets = [it for it in items if (not selected_set or it["rel_path"] in selected_set)]
    if not targets:
        raise HTTPException(400, "Ничего не выбрано")

    def task(_jid):
        total = len(targets)
        ok = 0
        for idx, it in enumerate(targets):
            set_job(
                progress=int((idx + 1) * 90 / max(1, total)),
                done=idx + 1,
                total=total,
                stage=f"записываю теги: {it['new_artist']} — {it['new_title']}"[:80],
            )
            try:
                if write_track_tags(it):
                    ok += 1
            except Exception:
                pass
        set_job(progress=95, stage="обновляю библиотеку Navidrome")
        nd.start_scan(full=False)
        set_job(
            status="done",
            stage="",
            progress=100,
            summary=f"Обновлено треков: {ok} из {total}, запущен рескан Navidrome",
        )

    return start_background_job("tags_apply", "запись тегов и обложек", task)


@app.post("/api/lyrics/batch")
def api_lyrics_batch(body: LyricsBatchBody):
    nd = verify_navidrome(body.u, body.p)

    def task(_jid):
        def cb(done, total, stage):
            pct = int(done * 95 / max(1, total))
            set_job(progress=max(5, pct), done=done, total=total, stage=stage)

        res = batch_generate_lyrics(
            llm=llm_client,
            whisper=whisper_client,
            only_missing=body.only_missing,
            use_whisper=body.use_whisper,
            limit=body.limit,
            progress_cb=cb,
        )
        set_job(progress=97, stage="запускаю скан Navidrome")
        nd.start_scan(full=False)
        set_job(
            status="done",
            stage="",
            progress=100,
            summary=f"Тексты записаны для {res['written']} из {res['total']} треков (ошибок/пустых: {res['failed']})",
        )

    return start_background_job("lyrics_batch", "поиск текстов песен (LRCLIB + SearXNG)", task)


@app.post("/api/download/search")
def api_download_search(body: DownloadSearchBody):
    verify_navidrome(body.u, body.p)
    if not body.query.strip():
        raise HTTPException(400, "Введи запрос для поиска")
    try:
        items = search_youtube(body.query, limit=max(1, min(8, body.limit)))
        return {"items": items}
    except Exception as exc:
        raise HTTPException(500, f"Ошибка поиска YouTube: {exc}")


@app.post("/api/download/fetch")
def api_download_fetch(body: DownloadFetchBody):
    nd = verify_navidrome(body.u, body.p)
    if not body.url.strip():
        raise HTTPException(400, "Укажи ссылку")

    def task(_jid):
        def cb(pct, done, total, stage):
            set_job(progress=pct, done=done, total=total, stage=stage)

        res = download_and_tag(body.url, llm_client, nd, progress_cb=cb)
        set_job(
            status="done",
            stage="",
            progress=100,
            summary=f"Скачан и размечен: {res['artist']} — {res['title']} ({res['filename']})",
        )

    return start_background_job("download", "скачивание трека с YouTube", task)


@app.post("/api/duplicates/scan")
def api_duplicates_scan(body: AuthBody):
    verify_navidrome(body.u, body.p)

    def task(job_id):
        def cb(done, total, stage):
            pct = int(done * 95 / max(1, total))
            set_job(progress=max(5, pct), done=done, total=total, stage=stage)

        res = scan_duplicates(MUSIC_DIR, progress_cb=cb)
        with SCANS_LOCK:
            DUP_SCANS[job_id] = res["groups"]
            while len(DUP_SCANS) > 10:
                DUP_SCANS.pop(next(iter(DUP_SCANS)))
        _save_scans()
        extra_cnt = sum(len(g["remove"]) for g in res["groups"])
        set_job(
            status="done",
            stage="",
            progress=100,
            scan_id=job_id,
            summary=f"Проверено {res['total_files']} треков: найдено {len(res['groups'])} групп дублей ({extra_cnt} лишних)",
        )

    return start_background_job("duplicates_scan", "поиск дублей по Chromaprint", task)


@app.get("/api/duplicates/scan/{scan_id}")
def api_duplicates_result(scan_id: str, u: str = Query(""), p: str = Query("")):
    verify_navidrome(u, p)
    groups = DUP_SCANS.get(scan_id)
    if groups is None:
        raise HTTPException(404, "Скан дублей устарел, запусти повторно")
    return {"scan_id": scan_id, "groups": groups}


@app.post("/api/duplicates/apply")
def api_duplicates_apply(body: DupApplyBody):
    nd = verify_navidrome(body.u, body.p)
    groups = DUP_SCANS.get(body.scan_id)
    if groups is None:
        raise HTTPException(404, "Скан дублей устарел")
    allowed = {item["rel_path"] for g in groups for item in g["remove"]}
    to_move = [f for f in body.files if f in allowed] if body.files else list(allowed)
    if not to_move:
        raise HTTPException(400, "Нет файлов для удаления")

    def task(_jid):
        moved = move_to_trash(to_move, MUSIC_DIR, MUSIC_TRASH_DIR)
        set_job(progress=90, stage="обновляю библиотеку Navidrome")
        nd.start_scan(full=False)
        set_job(
            status="done",
            stage="",
            progress=100,
            summary=f"Перенесено в корзину /home/music_trash: {len(moved)} файлов",
        )

    return start_background_job("duplicates_apply", "перенос дублей в корзину", task)
