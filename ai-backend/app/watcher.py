import json
import os
import threading
import time

from app.clients import DATA_DIR, LlmClient, MUSIC_DIR, NavidromeClient
from app.lyrics import resolve_single_lyrics
from app.profiles import index_single_file
from app.tags import list_audio_files, propose_tags_for_tracks, read_track_info, write_track_tags

WATCHER_STATE_PATH = os.path.join(DATA_DIR, "watcher_seen.json")
POLL_INTERVAL_SEC = 10.0
STABLE_WAIT_SEC = 6.0

_WATCHER_LOCK = threading.Lock()
_SEEN: dict[str, dict] = {}
_SEEN_LOADED = False
_WATCHER_STATUS = {
    "running": False,
    "tracked_files": 0,
    "processed": 0,
    "last_track": "",
    "last_at": 0.0,
    "last_error": "",
}


def _file_sig(path: str) -> dict | None:
    try:
        st = os.stat(path)
        return {"size": int(st.st_size), "mtime": round(float(st.st_mtime), 2)}
    except OSError:
        return None


def _rel(path: str) -> str:
    return os.path.relpath(path, MUSIC_DIR)


def _save_seen_locked():
    os.makedirs(DATA_DIR, exist_ok=True)
    tmp = WATCHER_STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(_SEEN, fh, ensure_ascii=False)
    os.replace(tmp, WATCHER_STATE_PATH)


def _scan_current_files() -> dict[str, str]:
    found = {}
    for path in list_audio_files(MUSIC_DIR):
        if os.path.basename(path).startswith("."):
            continue
        found[_rel(path)] = path
    return found


def _init_seen_locked():
    global _SEEN_LOADED, _SEEN
    if _SEEN_LOADED:
        return
    if os.path.isfile(WATCHER_STATE_PATH):
        try:
            data = json.load(open(WATCHER_STATE_PATH, encoding="utf-8"))
            if isinstance(data, dict):
                _SEEN = data
        except Exception:
            _SEEN = {}
    else:
        _SEEN = {}
        for rel, path in _scan_current_files().items():
            sig = _file_sig(path)
            if sig:
                _SEEN[rel] = sig
        try:
            _save_seen_locked()
        except Exception:
            pass
    _SEEN_LOADED = True
    _WATCHER_STATUS["tracked_files"] = len(_SEEN)


def mark_file_seen(path: str):
    sig = _file_sig(path)
    if not sig:
        return
    rel = _rel(path)
    with _WATCHER_LOCK:
        _init_seen_locked()
        _SEEN[rel] = sig
        _WATCHER_STATUS["tracked_files"] = len(_SEEN)
        try:
            _save_seen_locked()
        except Exception:
            pass


def get_watcher_status() -> dict:
    with _WATCHER_LOCK:
        return dict(_WATCHER_STATUS)


def _process_new_file(path: str, llm: LlmClient, get_nd_client):
    rel = _rel(path)
    track_info = read_track_info(path, MUSIC_DIR)
    proposals = propose_tags_for_tracks([track_info], llm, only_needed=False)
    final_artist = track_info["artist"]
    final_title = track_info["title"]
    final_album = track_info["album"]
    if proposals:
        p = proposals[0]
        write_track_tags(p)
        final_artist = p.get("new_artist") or final_artist
        final_title = p.get("new_title") or final_title
        final_album = p.get("new_album") or final_album

    if final_artist or final_title:
        try:
            resolve_single_lyrics(
                artist=final_artist,
                title=final_title,
                llm=llm,
                whisper=None,
                file_path=path,
                album=final_album or None,
                duration=track_info.get("duration") or None,
                use_whisper=False,
                save_to_disk=True,
            )
        except Exception:
            pass

    try:
        index_single_file(path, llm)
    except Exception:
        pass

    mark_file_seen(path)
    label = f"{final_artist} — {final_title}".strip(" —") or rel
    with _WATCHER_LOCK:
        _WATCHER_STATUS["processed"] += 1
        _WATCHER_STATUS["last_track"] = label
        _WATCHER_STATUS["last_at"] = time.time()
        _WATCHER_STATUS["last_error"] = ""

    nd: NavidromeClient | None = get_nd_client()
    if nd is not None:
        try:
            nd.start_scan(full=False)
        except Exception:
            pass

    print(f"[watcher] auto-tagged new track: {label} ({rel})", flush=True)


def start_music_watcher(llm: LlmClient, is_job_busy, get_nd_client):
    with _WATCHER_LOCK:
        if _WATCHER_STATUS["running"]:
            return
        _init_seen_locked()
        _WATCHER_STATUS["running"] = True

    def loop():
        pending: dict[str, tuple[int, float, float]] = {}
        while True:
            try:
                current = _scan_current_files()
                now = time.time()

                with _WATCHER_LOCK:
                    removed = [r for r in list(_SEEN.keys()) if r not in current]
                    if removed:
                        for r in removed:
                            _SEEN.pop(r, None)
                        _WATCHER_STATUS["tracked_files"] = len(_SEEN)
                        try:
                            _save_seen_locked()
                        except Exception:
                            pass
                    known = set(_SEEN.keys())

                for r in list(pending.keys()):
                    if r not in current or r in known:
                        pending.pop(r, None)

                ready: list[str] = []
                for rel, path in current.items():
                    if rel in known:
                        continue
                    sig = _file_sig(path)
                    if not sig or sig["size"] <= 0:
                        continue
                    prev = pending.get(rel)
                    if prev is None or prev[0] != sig["size"] or prev[1] != sig["mtime"]:
                        pending[rel] = (sig["size"], sig["mtime"], now)
                    elif (now - prev[2]) >= STABLE_WAIT_SEC:
                        ready.append(path)

                for path in ready:
                    if is_job_busy():
                        break
                    rel = _rel(path)
                    if not os.path.isfile(path):
                        pending.pop(rel, None)
                        continue
                    try:
                        _process_new_file(path, llm, get_nd_client)
                        pending.pop(rel, None)
                    except Exception as exc:
                        with _WATCHER_LOCK:
                            _WATCHER_STATUS["last_error"] = f"{rel}: {str(exc)[:180]}"
                        print(f"[watcher] failed {rel}: {exc}", flush=True)
                        mark_file_seen(path)
                        pending.pop(rel, None)
            except Exception as exc:
                with _WATCHER_LOCK:
                    _WATCHER_STATUS["last_error"] = str(exc)[:180]
            time.sleep(POLL_INTERVAL_SEC)

    threading.Thread(target=loop, daemon=True, name="music-watcher").start()
