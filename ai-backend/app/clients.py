import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser
from urllib.parse import urlencode, urlparse

import httpx

LLM_URL = os.environ.get("LLM_URL", "http://192.168.31.122:8000/v1").rstrip("/")
LLM_MODEL = os.environ.get("LLM_MODEL", "local")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
WHISPER_URL = os.environ.get("WHISPER_URL", "http://192.168.31.122:9111").rstrip("/")
NAVIDROME_URL = os.environ.get("NAVIDROME_URL", "http://192.168.31.82:4533").rstrip("/")
NAVIDROME_USER = os.environ.get("NAVIDROME_USER", "").strip()
NAVIDROME_PASSWORD = os.environ.get("NAVIDROME_PASSWORD", "").strip()
SEARXNG_URL = os.environ.get("SEARXNG_URL", "http://192.168.31.82:1234").rstrip("/")
PROXY_URL = os.environ.get("PROXY_URL", "").strip()
MUSIC_DIR = os.environ.get("MUSIC_DIR", "/music")
MUSIC_TRASH_DIR = os.environ.get("MUSIC_TRASH_DIR", "/music_trash")
DATA_DIR = os.environ.get("DATA_DIR", "/data")

THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
UNCLOSED_THINK_RE = re.compile(r"<think>[\s\S]*$", re.IGNORECASE)
FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}

BLOCK_MARKERS = (
    "just a moment",
    "attention required",
    "access denied",
    "request has been denied",
    "checking your browser",
    "enable javascript",
    "cf-browser-verification",
    "ddos-guard",
    "too many requests",
    "captcha",
)

VOID_HTML_TAGS = {
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
}

SKIP_HTML_TAGS = {
    "script", "style", "noscript", "svg", "iframe", "nav", "header",
    "footer", "aside", "form", "button", "select", "textarea",
}

BLOCK_HTML_TAGS = {
    "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6",
    "section", "article", "pre", "blockquote",
}

NOISE_BRACKET_RE = re.compile(
    r"[\(\[][^\)\]]*(?:official|официальн|клип|премьера|видео|video|audio|lyric|караоке|минус|альбом|album|muzfunk|hitmo|mp3|slowed|reverb|speed\s*up|nightcore|remix|ремикс|хитяра|\b20\d{2}\b)[^\)\]]*[\)\]]",
    re.IGNORECASE,
)
HASHTAG_RE = re.compile(r"(?:^|\s)#\S+")
WORD_TOKEN_RE = re.compile(r"[a-zа-яё0-9]+", re.IGNORECASE)


def make_http_client(timeout: float = 30.0, use_proxy: bool = False) -> httpx.Client:
    kwargs = {"timeout": timeout, "follow_redirects": True}
    if use_proxy and PROXY_URL:
        kwargs["proxy"] = PROXY_URL
    return httpx.Client(**kwargs)


def extract_json(raw: str):
    cleaned = UNCLOSED_THINK_RE.sub("", THINK_RE.sub("", raw or "")).strip()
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
        body = urlencode(pairs).encode("utf-8")
        with make_http_client(timeout=timeout) as client:
            resp = client.post(
                f"{self.base_url}/rest/{endpoint}",
                content=body,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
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

    def chat_messages(
        self,
        messages: list[dict],
        temperature: float = 0.25,
        timeout: float = 300.0,
        retries: int = 3,
        reasoning: str | None = None,
    ) -> str:
        model = f"local-{reasoning}" if reasoning and self.model == "local" else self.model
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        last_exc = None
        for attempt in range(max(1, retries)):
            try:
                with make_http_client(timeout=timeout) as client:
                    resp = client.post(f"{self.url}/chat/completions", json=payload, headers=headers)
                if resp.status_code == 503:
                    wait = min(30, 8 * (attempt + 1))
                    time.sleep(wait)
                    last_exc = RuntimeError("LLM временно недоступен (503)")
                    continue
                resp.raise_for_status()
                data = resp.json()
                content = (data["choices"][0]["message"].get("content") or "").strip()
                content = THINK_RE.sub("", content)
                content = UNCLOSED_THINK_RE.sub("", content).strip()
                return content
            except Exception as exc:
                last_exc = exc
                if attempt + 1 < retries:
                    time.sleep(5 * (attempt + 1))
        raise last_exc if last_exc else RuntimeError("LLM не ответил")

    def chat(self, system: str, user: str, temperature: float = 0.25) -> str:
        return self.chat_messages(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            temperature=temperature,
            timeout=300.0,
            retries=4,
        )

    def chat_json(self, system: str, user: str, temperature: float = 0.2):
        text = self.chat(system, user, temperature=temperature)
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


def clean_track_query(artist: str, title: str) -> tuple[str, str]:
    def _clean_part(val: str) -> str:
        s = (val or "").strip()
        if not s:
            return ""
        cleaned = NOISE_BRACKET_RE.sub(" ", s)
        cleaned = HASHTAG_RE.sub(" ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" -–—|,")
        return cleaned if cleaned else s

    return _clean_part(artist), _clean_part(title)


def _tokens_match(expected: str, candidate: str) -> bool:
    exp_tokens = {t.lower().replace("ё", "е") for t in WORD_TOKEN_RE.findall(expected or "") if len(t) >= 2}
    if not exp_tokens:
        return True
    cand_tokens = {t.lower().replace("ё", "е") for t in WORD_TOKEN_RE.findall(candidate or "") if len(t) >= 2}
    if not cand_tokens:
        return False
    overlap = len(exp_tokens & cand_tokens)
    return overlap >= max(1, (len(exp_tokens) + 1) // 2)


def fetch_lrclib(artist: str, title: str, album: str | None = None, duration: int | None = None) -> dict | None:
    if not title.strip():
        return None
    clean_artist, clean_title = clean_track_query(artist, title)
    pairs = [(artist.strip(), title.strip())]
    if (clean_artist, clean_title) != pairs[0] and clean_title:
        pairs.append((clean_artist, clean_title))

    for use_proxy in (False, True) if PROXY_URL else (False,):
        try:
            with make_http_client(timeout=12.0, use_proxy=use_proxy) as client:
                for q_artist, q_title in pairs:
                    if not q_artist or not q_title:
                        continue
                    params = {"artist_name": q_artist, "track_name": q_title}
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
                q_str = f"{clean_artist} {clean_title}".strip() or f"{artist} {title}".strip()
                r2 = client.get("https://lrclib.net/api/search", params={"q": q_str})
                if r2.status_code == 200:
                    items = [
                        d for d in (r2.json() or [])[:8]
                        if _tokens_match(clean_title or title, str(d.get("trackName") or ""))
                        and (not (clean_artist or artist) or _tokens_match(clean_artist or artist, str(d.get("artistName") or "")))
                    ]
                    for d in items:
                        synced = (d.get("syncedLyrics") or "").strip()
                        if synced:
                            return {"lyrics": synced, "synced": True, "source": "lrclib"}
                    for d in items:
                        plain = (d.get("plainLyrics") or "").strip()
                        if plain:
                            return {"lyrics": plain, "synced": False, "source": "lrclib"}
                return None
        except Exception:
            continue
    return None


def searxng_search(query: str, limit: int = 8) -> list[dict]:
    q = (query or "").strip()
    if not q:
        return []
    try:
        with make_http_client(timeout=15.0) as client:
            r = client.get(
                f"{SEARXNG_URL}/search",
                params={"q": q, "format": "json"},
            )
            if r.status_code != 200:
                return []
            raw_results = r.json().get("results") or []
    except Exception:
        return []

    seen = set()
    items = []
    for item in raw_results:
        url = str(item.get("url") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        items.append({
            "title": str(item.get("title") or "").strip()[:160],
            "url": url,
            "content": str(item.get("content") or "").strip()[:280],
        })
        if len(items) >= limit:
            break
    return items


def _is_safe_public_url(url: str) -> bool:
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").strip().lower()
    if not host or host in {"localhost", "localhost.localdomain"} or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast)
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None)
        for info in infos:
            addr = info[4][0]
            ip = ipaddress.ip_address(addr)
            if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast:
                return False
    except Exception:
        return True
    return True


class _PageTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip_depth = 0
        self.genius_depth = 0
        self.genius_exclude_depth = 0
        self.genius_parts: list[str] = []
        self.parts: list[str] = []

    def _append_nl(self, buf: list[str]):
        if not buf or not buf[-1].endswith("\n"):
            buf.append("\n")

    def handle_starttag(self, tag, attrs):
        t = tag.lower()
        is_void = t in VOID_HTML_TAGS
        if t in SKIP_HTML_TAGS:
            if not is_void:
                self.skip_depth += 1
            return
        if self.skip_depth > 0:
            return
        attr_map = dict(attrs)
        if self.genius_depth > 0:
            if not is_void:
                self.genius_depth += 1
            if attr_map.get("data-exclude-from-selection") == "true":
                if not is_void:
                    self.genius_exclude_depth += 1
            elif self.genius_exclude_depth > 0:
                if not is_void:
                    self.genius_exclude_depth += 1
            if self.genius_exclude_depth == 0:
                if t == "br":
                    self.genius_parts.append("\n")
                elif t in BLOCK_HTML_TAGS:
                    self._append_nl(self.genius_parts)
        elif attr_map.get("data-lyrics-container") == "true":
            if not is_void:
                self.genius_depth = 1
            self._append_nl(self.genius_parts)

        if t == "br":
            self.parts.append("\n")
        elif t in BLOCK_HTML_TAGS:
            self._append_nl(self.parts)

    def handle_endtag(self, tag):
        t = tag.lower()
        if t in VOID_HTML_TAGS:
            return
        if t in SKIP_HTML_TAGS:
            if self.skip_depth > 0:
                self.skip_depth -= 1
            return
        if self.skip_depth > 0:
            return
        if self.genius_depth > 0:
            if self.genius_exclude_depth > 0:
                self.genius_exclude_depth -= 1
            elif t in BLOCK_HTML_TAGS:
                self._append_nl(self.genius_parts)
            self.genius_depth -= 1
        if t in BLOCK_HTML_TAGS:
            self._append_nl(self.parts)

    def handle_data(self, data):
        if self.skip_depth > 0:
            return
        if self.genius_depth > 0 and self.genius_exclude_depth == 0:
            self.genius_parts.append(data)
        self.parts.append(data)


def _normalize_extracted_text(raw: str) -> str:
    lines = [re.sub(r"[ \t\r]+", " ", ln).strip() for ln in raw.splitlines()]
    out = []
    blank = 0
    for ln in lines:
        if not ln:
            blank += 1
            if blank <= 1 and out:
                out.append("")
        else:
            blank = 0
            out.append(ln)
    return "\n".join(out).strip()


def _slice_around_hints(text: str, max_chars: int, hint_terms: list[str] | None) -> str:
    if len(text) <= max_chars:
        return text
    if hint_terms:
        low = text.lower()
        best_pos = -1
        for term in hint_terms:
            t = term.strip().lower()
            if len(t) < 3:
                continue
            pos = low.find(t)
            if pos != -1 and (best_pos == -1 or pos < best_pos):
                best_pos = pos
        if best_pos > max_chars // 3:
            start = max(0, best_pos - 1200)
            return text[start:start + max_chars]
    return text[:max_chars]


def _looks_blocked(text: str) -> bool:
    if len(text) < 120:
        return True
    if len(text) < 2200:
        low = text.lower()
        return any(m in low for m in BLOCK_MARKERS)
    return False


def fetch_page_text(url: str, max_chars: int = 16000, hint_terms: list[str] | None = None) -> dict:
    clean_url = (url or "").strip()
    if not _is_safe_public_url(clean_url):
        return {"ok": False, "url": clean_url, "error": "недопустимый URL"}

    domain = (urlparse(clean_url).hostname or "").lower()
    if domain.startswith("www."):
        domain = domain[4:]

    last_err = "не удалось загрузить страницу"
    modes = (False, True) if PROXY_URL else (False,)
    for use_proxy in modes:
        try:
            with make_http_client(timeout=12.0, use_proxy=use_proxy) as client:
                resp = client.get(clean_url, headers=BROWSER_HEADERS)
            if resp.status_code >= 400:
                last_err = f"HTTP {resp.status_code}"
                continue
            ctype = (resp.headers.get("content-type") or "").lower()
            if ctype and not any(k in ctype for k in ("text/", "html", "xhtml", "xml", "json")):
                return {"ok": False, "url": clean_url, "error": f"не текстовая страница ({ctype[:40]})"}
            if len(resp.content) > 2_500_000:
                return {"ok": False, "url": clean_url, "error": "страница слишком большая"}
            parser = _PageTextParser()
            parser.feed(resp.text)
            genius_text = _normalize_extracted_text("".join(parser.genius_parts))
            is_genius = len(genius_text) >= 40
            text = genius_text if is_genius else _normalize_extracted_text("".join(parser.parts))
            if _looks_blocked(text):
                last_err = f"страница пустая или заблокирована ({text[:120]})"
                continue
            text = _slice_around_hints(text, max_chars=max_chars, hint_terms=hint_terms)
            final_url = str(resp.url)
            final_domain = (urlparse(final_url).hostname or domain).lower()
            if final_domain.startswith("www."):
                final_domain = final_domain[4:]
            return {
                "ok": True,
                "url": final_url,
                "domain": final_domain,
                "text": text,
                "genius": is_genius,
            }
        except Exception as exc:
            last_err = f"{type(exc).__name__}: {str(exc)[:100]}"
            continue

    return {"ok": False, "url": clean_url, "error": last_err}


def _format_searxng_block(query: str, results: list[dict]) -> str:
    if not results:
        return f'Запрос "{query}": ничего не найдено.'
    lines = [f'Запрос "{query}":']
    for idx, item in enumerate(results, 1):
        snippet = item.get("content") or ""
        if len(snippet) > 220:
            snippet = snippet[:220] + "..."
        lines.append(f"{idx}. {item['title']} | {item['url']}")
        if snippet:
            lines.append(f"   {snippet}")
    return "\n".join(lines)


def _compact_fetched_messages(messages: list[dict]):
    for msg in messages[2:]:
        if msg.get("role") == "user" and isinstance(msg.get("content"), str) and msg["content"].startswith("Страница "):
            first_line = msg["content"].splitlines()[0]
            msg["content"] = f"{first_line}\n<содержимое предыдущей страницы скрыто>"


def chat_json_with_searxng(
    llm: LlmClient,
    system: str,
    user: str,
    temperature: float = 0.25,
    max_steps: int = 6,
    progress_cb=None,
    progress_pct: int = 50,
    progress_done: int = 0,
    progress_total: int = 0,
    reasoning: str | None = None,
):
    tools_hint = (
        "\n\nУ тебя есть доступ к поиску в интернете через SearXNG.\n"
        "Если ты не уверен в реальном звучании, жанре, настроении или тематике какого-либо трека, исполнителя или отсылки из запроса пользователя — "
        "НЕ угадывай, а сначала поищи в интернете, вернув ТОЛЬКО JSON-действие:\n"
        '- Поиск (1 запрос или сразу до 4 запросов за раз): {"action": "search", "queries": ["запрос 1", "запрос 2"]}\n'
        '- Открыть конкретную страницу из выдачи: {"action": "fetch", "url": "https://..."}\n'
        "Когда информации достаточно (или всё уже понятно из переданных профилей треков) — верни сразу итоговый JSON-ответ БЕЗ поля action."
    )
    messages: list[dict] = [
        {"role": "system", "content": system + tools_hint},
        {"role": "user", "content": user},
    ]
    searched: set[str] = set()
    fetched: set[str] = set()

    for step in range(max(1, max_steps)):
        is_last = step == max_steps - 1
        reply = llm.chat_messages(messages, temperature=temperature, timeout=300.0, retries=3, reasoning=reasoning)
        messages.append({"role": "assistant", "content": reply})

        try:
            obj = extract_json(reply)
        except ValueError:
            if is_last:
                raise
            messages.append({
                "role": "user",
                "content": "Верни строго валидный JSON: либо поисковое действие (search/fetch), либо итоговый JSON-ответ.",
            })
            continue

        action = ""
        if isinstance(obj, dict) and isinstance(obj.get("action"), str):
            action = obj["action"].strip().lower()

        if action not in {"search", "fetch"}:
            return obj

        if is_last:
            messages.append({
                "role": "user",
                "content": "Лимит поисковых шагов исчерпан. Теперь верни ТОЛЬКО итоговый JSON-ответ без поля action.",
            })
            final_reply = llm.chat_messages(messages, temperature=temperature, timeout=300.0, retries=3, reasoning=reasoning)
            return extract_json(final_reply)

        if action == "search":
            raw_queries: list[str] = []
            if isinstance(obj.get("queries"), list):
                raw_queries.extend(str(q).strip() for q in obj["queries"] if str(q).strip())
            if isinstance(obj.get("query"), str) and obj["query"].strip():
                raw_queries.append(obj["query"].strip())
            deduped: list[str] = []
            for q in raw_queries:
                low = q.lower()
                if low not in searched and low not in {x.lower() for x in deduped}:
                    deduped.append(q)
                if len(deduped) >= 4:
                    break
            if not deduped:
                messages.append({
                    "role": "user",
                    "content": "Эти запросы уже выполнялись или пустые. Используй другой запрос либо верни итоговый JSON-ответ без action.",
                })
                continue
            for q in deduped:
                searched.add(q.lower())
            if progress_cb:
                label = ", ".join(deduped)[:70]
                progress_cb(progress_pct, progress_done, progress_total, f"гуглю через SearXNG: {label}")
            with ThreadPoolExecutor(max_workers=min(4, len(deduped))) as pool:
                results_list = list(pool.map(lambda q: searxng_search(q, limit=6), deduped))
            blocks = [_format_searxng_block(q, res) for q, res in zip(deduped, results_list)]
            messages.append({
                "role": "user",
                "content": "Результаты поиска SearXNG:\n\n" + "\n\n".join(blocks) + "\n\nМожешь сделать ещё search/fetch или вернуть итоговый JSON-ответ.",
            })
            continue

        url = str(obj.get("url") or "").strip()
        if not url or url in fetched:
            messages.append({
                "role": "user",
                "content": "URL пустой или уже загружался. Выбери другой URL, сделай новый search или верни итоговый JSON-ответ.",
            })
            continue
        fetched.add(url)
        if progress_cb:
            progress_cb(progress_pct, progress_done, progress_total, f"читаю страницу: {url[:65]}")
        page = fetch_page_text(url, max_chars=6000)
        _compact_fetched_messages(messages)
        if page.get("ok"):
            messages.append({
                "role": "user",
                "content": f"Страница {page.get('url', url)}:\n{page.get('text', '')}\n\nИспользуй эти факты и верни итоговый JSON-ответ (или сделай ещё search).",
            })
        else:
            messages.append({
                "role": "user",
                "content": f"Не удалось загрузить {url}: {page.get('error', 'ошибка')}. Попробуй другой URL, новый search или верни итоговый JSON-ответ.",
            })

    raise RuntimeError("Не удалось получить итоговый JSON от LLM")
