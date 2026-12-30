import hashlib
import json
import os
import re
import secrets
import time
from urllib.parse import quote

import httpx

LLM_URL = os.environ.get("LLM_URL", "http://192.168.31.122:8000/v1").rstrip("/")
LLM_MODEL = os.environ.get("LLM_MODEL", "local")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
WHISPER_URL = os.environ.get("WHISPER_URL", "http://192.168.31.122:9111").rstrip("/")
NAVIDROME_URL = os.environ.get("NAVIDROME_URL", "http://192.168.31.82:4533").rstrip("/")
SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://192.168.31.82:1234").rstrip("/")
PROXY_URL = os.environ.get("PROXY_URL", "").strip()
MUSIC_DIR = os.environ.get("MUSIC_DIR", "/music")
MUSIC_TRASH_DIR = os.environ.get("MUSIC_TRASH_DIR", "/music_trash")
DATA_DIR = os.environ.get("DATA_DIR", "/data")

THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def make_http_client(timeout: float = 30.0, use_proxy: bool = False) -> httpx.Client:
    kwargs = {"timeout": timeout, "follow_redirects": True}
    if use_proxy and PROXY_URL:
        kwargs["proxy"] = PROXY_URL
    return httpx.Client(**kwargs)


def extract_json(raw: str):
    cleaned = THINK_RE.sub("", raw or "").strip()
    m = FENCE_RE.search(cleaned)
    if m:
        cleaned = m.group(1).strip()
    try:
        return json.loads(cleaned)
    except ValueError:
        pass
    for open_ch, close_ch in [("{", "}"), ("[", "]")]:
        start = cleaned.find(open_ch)
        end = cleaned.rfind(close_ch)
        if start != -1 and end > start:
            try:
                return json.loads(cleaned[start:end + 1])
            except ValueError:
                continue
    raise ValueError(f"LLM вернул невалидный JSON: {cleaned[:200]}")


class NavidromeClient:
    def __init__(self, user: str, password: str, base_url: str | None = None):
        self.base_url = (base_url or NAVIDROME_URL).rstrip("/")
        self.user = user
        self.password = password

    def _auth_params(self) -> dict:
        salt = secrets.token_hex(6)
        token = hashlib.md5((self.password + salt).encode("utf-8")).hexdigest()
        return {
            "u": self.user,
            "t": token,
            "s": salt,
            "v": "1.16.1",
            "c": "NaviCloudAI",
            "f": "json",
        }

    def get(self, endpoint: str, params: dict | None = None, timeout: float = 30.0) -> dict:
        query = self._auth_params()
        if params:
            query.update(params)
        with make_http_client(timeout=timeout) as client:
            resp = client.get(f"{self.base_url}/rest/{endpoint}", params=query)
            resp.raise_for_status()
            data = resp.json()
        root = data.get("subsonic-response") or {}
        if root.get("status") != "ok":
            err = root.get("error") or {}
            raise RuntimeError(f"Navidrome ({err.get('code', '?')}): {err.get('message', 'ошибка')}")
        return root

    def post_form(self, endpoint: str, items: list[tuple[str, str]], timeout: float = 30.0) -> dict:
        pairs = list(self._auth_params().items()) + list(items)
        with make_http_client(timeout=timeout) as client:
            resp = client.post(f"{self.base_url}/rest/{endpoint}", data=pairs)
            resp.raise_for_status()
            data = resp.json()
        root = data.get("subsonic-response") or {}
        if root.get("status") != "ok":
            err = root.get("error") or {}
            raise RuntimeError(f"Navidrome ({err.get('code', '?')}): {err.get('message', 'ошибка')}")
        return root

    def ping(self) -> bool:
        self.get("ping", timeout=10.0)
        return True

    def all_songs(self) -> list[dict]:
        songs = []
        offset = 0
        while True:
            root = self.get(
                "search3",
                {"query": "", "artistCount": 0, "albumCount": 0, "songCount": 500, "songOffset": offset},
            )
            batch = (root.get("searchResult3") or {}).get("song") or []
            if not batch:
                break
            songs.extend(batch)
            if len(batch) < 500:
                break
            offset += 500
        return songs

    def playlists(self) -> list[dict]:
        root = self.get("getPlaylists")
        return (root.get("playlists") or {}).get("playlist") or []

    def playlist_detail(self, playlist_id: str) -> dict:
        root = self.get("getPlaylist", {"id": playlist_id})
        return root.get("playlist") or {}

    def create_playlist(self, name: str, song_ids: list[str]) -> dict:
        items = [("name", name)] + [("songId", sid) for sid in song_ids]
        root = self.post_form("createPlaylist", items)
        pl = root.get("playlist") or {}
        if pl.get("id"):
            return pl
        for item in self.playlists():
            if item.get("name") == name:
                return item
        return pl

    def replace_playlist(self, playlist_id: str, song_ids: list[str]) -> dict:
        items = [("playlistId", playlist_id)] + [("songId", sid) for sid in song_ids]
        root = self.post_form("createPlaylist", items)
        return root.get("playlist") or {}

    def delete_playlist(self, playlist_id: str):
        self.get("deletePlaylist", {"id": playlist_id})

    def start_scan(self, full: bool = False) -> dict:
        try:
            root = self.get("startScan", {"fullScan": "true" if full else "false"}, timeout=15.0)
            return root.get("scanStatus") or {}
        except Exception:
            return {}


class LlmClient:
    def __init__(self, url: str | None = None, model: str | None = None, api_key: str | None = None):
        self.url = (url or LLM_URL).rstrip("/")
        self.model = model or LLM_MODEL
        self.api_key = api_key if api_key is not None else LLM_API_KEY

    def chat(self, system: str, user: str, temperature: float = 0.25, max_tokens: int = 3500) -> str:
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        last_exc = None
        for attempt in range(4):
            try:
                with make_http_client(timeout=300.0) as client:
                    resp = client.post(f"{self.url}/chat/completions", json=payload, headers=headers)
                if resp.status_code == 503:
                    wait = min(30, 8 * (attempt + 1))
                    time.sleep(wait)
                    last_exc = RuntimeError("LLM временно недоступен (503)")
                    continue
                resp.raise_for_status()
                data = resp.json()
                content = (data["choices"][0]["message"].get("content") or "").strip()
                return THINK_RE.sub("", content).strip()
            except Exception as exc:
                last_exc = exc
                time.sleep(5 * (attempt + 1))
        raise last_exc if last_exc else RuntimeError("LLM не ответил")

    def chat_json(self, system: str, user: str, temperature: float = 0.2, max_tokens: int = 4000):
        text = self.chat(system, user, temperature=temperature, max_tokens=max_tokens)
        return extract_json(text)


class WhisperClient:
    def __init__(self, url: str | None = None):
        self.url = (url or WHISPER_URL).rstrip("/")

    def transcribe_segments(self, file_path: str, language: str | None = None) -> tuple[list[dict], str]:
        with open(file_path, "rb") as fh:
            data = fh.read()
        form = {"model": "whisper-1", "response_format": "verbose_json", "temperature": "0"}
        if language:
            form["language"] = language
        files = {"file": (os.path.basename(file_path), data, "application/octet-stream")}
        with make_http_client(timeout=420.0) as client:
            resp = client.post(f"{self.url}/v1/audio/transcriptions", data=form, files=files)
            resp.raise_for_status()
            payload = resp.json()
        return payload.get("segments") or [], payload.get("language") or ""


def lookup_track_metadata(artist: str, title: str) -> dict:
    q = f"{artist} {title}".strip()
    if not q:
        return {}
    candidates = []
    for use_proxy in (False, True) if PROXY_URL else (False,):
        try:
            with make_http_client(timeout=10.0, use_proxy=use_proxy) as client:
                r = client.get("https://api.deezer.com/search", params={"q": q, "limit": 5})
                if r.status_code == 200:
                    for item in (r.json().get("data") or []):
                        alb = item.get("album") or {}
                        art = item.get("artist") or {}
                        cover = alb.get("cover_xl") or alb.get("cover_big") or alb.get("cover_medium") or ""
                        alb_id = alb.get("id")
                        year = ""
                        genre = ""
                        if alb_id and not candidates:
                            try:
                                ar = client.get(f"https://api.deezer.com/album/{alb_id}")
                                if ar.status_code == 200:
                                    ad = ar.json()
                                    rd = str(ad.get("release_date") or "")
                                    if len(rd) >= 4 and rd[:4].isdigit():
                                        year = rd[:4]
                                    gs = ((ad.get("genres") or {}).get("data") or [])
                                    if gs:
                                        genre = str(gs[0].get("name") or "")
                            except Exception:
                                pass
                        candidates.append({
                            "source": "deezer",
                            "artist": str(art.get("name") or "").strip(),
                            "title": str(item.get("title") or "").strip(),
                            "album": str(alb.get("title") or "").strip(),
                            "year": year,
                            "genre": genre,
                            "cover_url": cover,
                        })
                    if candidates:
                        break
        except Exception:
            continue

    for use_proxy in (False, True) if PROXY_URL else (False,):
        try:
            with make_http_client(timeout=10.0, use_proxy=use_proxy) as client:
                r = client.get(
                    "https://itunes.apple.com/search",
                    params={"term": q, "media": "music", "entity": "song", "limit": 5, "country": "ru"},
                )
                if r.status_code == 200:
                    for item in (r.json().get("results") or []):
                        rd = str(item.get("releaseDate") or "")
                        year = rd[:4] if len(rd) >= 4 and rd[:4].isdigit() else ""
                        art_url = str(item.get("artworkUrl100") or "")
                        if art_url:
                            art_url = art_url.replace("100x100bb", "600x600bb")
                        candidates.append({
                            "source": "itunes",
                            "artist": str(item.get("artistName") or "").strip(),
                            "title": str(item.get("trackName") or "").strip(),
                            "album": str(item.get("collectionName") or "").strip(),
                            "year": year,
                            "genre": str(item.get("primaryGenreName") or "").strip(),
                            "cover_url": art_url,
                        })
                    if any(c["source"] == "itunes" for c in candidates):
                        break
        except Exception:
            continue

    if not candidates:
        return {}

    low_a = artist.lower().strip()
    low_t = title.lower().strip()

    def score(c: dict) -> float:
        ca = c["artist"].lower()
        ct = c["title"].lower()
        s = 0.0
        if low_t and (low_t == ct or low_t in ct or ct in low_t):
            s += 4.0
        if low_a:
            for tok in re.split(r"[,&x×]+", low_a):
                tok = tok.strip()
                if len(tok) >= 2 and (tok in ca or ca in tok):
                    s += 3.0
                    break
        if c.get("cover_url"):
            s += 1.0
        if c.get("year"):
            s += 0.5
        if c.get("genre"):
            s += 0.5
        return s

    candidates.sort(key=score, reverse=True)
    best = candidates[0]
    if score(best) < 3.5:
        return {}
    return best


def fetch_lrclib(artist: str, title: str, album: str | None = None, duration: int | None = None) -> dict | None:
    if not title.strip():
        return None
    for use_proxy in (False, True) if PROXY_URL else (False,):
        try:
            with make_http_client(timeout=12.0, use_proxy=use_proxy) as client:
                if artist.strip():
                    params = {"artist_name": artist.strip(), "track_name": title.strip()}
                    if album:
                        params["album_name"] = album.strip()
                    if duration and duration > 0:
                        params["duration"] = int(duration)
                    r = client.get("https://lrclib.net/api/get", params=params)
                    if r.status_code == 200:
                        d = r.json()
                        synced = (d.get("syncedLyrics") or "").strip()
                        plain = (d.get("plainLyrics") or "").strip()
                        if synced:
                            return {"lyrics": synced, "synced": True, "source": "lrclib"}
                        if plain:
                            return {"lyrics": plain, "synced": False, "source": "lrclib"}
                r2 = client.get(
                    "https://lrclib.net/api/search",
                    params={"q": f"{artist} {title}".strip()},
                )
                if r2.status_code == 200:
                    items = r2.json() or []
                    for d in items[:5]:
                        synced = (d.get("syncedLyrics") or "").strip()
                        if synced:
                            return {"lyrics": synced, "synced": True, "source": "lrclib"}
                    for d in items[:5]:
                        plain = (d.get("plainLyrics") or "").strip()
                        if plain:
                            return {"lyrics": plain, "synced": False, "source": "lrclib"}
                return None
        except Exception:
            continue
    return None


def fetch_lyrics_web(artist: str, title: str) -> dict | None:
    if artist.strip() and title.strip():
        try:
            url = f"https://api.lyrics.ovh/v1/{quote(artist.strip())}/{quote(title.strip())}"
            with make_http_client(timeout=10.0, use_proxy=bool(PROXY_URL)) as client:
                r = client.get(url)
                if r.status_code == 200:
                    text = (r.json().get("lyrics") or "").strip()
                    if len(text) > 40:
                        return {"lyrics": text, "synced": False, "source": "lyrics.ovh"}
        except Exception:
            pass
    try:
        with make_http_client(timeout=12.0) as client:
            r = client.get(
                f"{SEARXNG_URL}/search",
                params={"q": f"{artist} {title} текст песни lyrics", "format": "json"},
            )
            if r.status_code == 200:
                results = r.json().get("results") or []
                snippets = []
                for item in results[:5]:
                    c = (item.get("content") or "").strip()
                    if len(c) > 60:
                        snippets.append(c)
                if snippets:
                    return {"lyrics": "\n".join(snippets), "synced": False, "source": "searxng_snippet"}
    except Exception:
        pass
    return None
