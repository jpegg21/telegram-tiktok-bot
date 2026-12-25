from __future__ import annotations

import base64
from dataclasses import dataclass
from html import unescape
import json
import logging
import re
import time
from typing import Any
from urllib.parse import quote

import aiohttp

logger = logging.getLogger(__name__)

_SPOTIFY_URI_RE = re.compile(r"\bspotify:(track|album|playlist|artist):([A-Za-z0-9]+)\b", re.IGNORECASE)
_SPOTIFY_URL_RE = re.compile(
    r"https?://open\.spotify\.com/(?:intl-[a-z-]+/)?(?:embed/)?(track|album|playlist|artist)/([A-Za-z0-9]+)[^\s<>\"'()]*",
    re.IGNORECASE,
)
_SPOTIFY_SHORT_RE = re.compile(
    r"https?://(?:spotify\.link|spoti\.fi|spotify\.app\.link)/[A-Za-z0-9_-]+[^\s<>\"'()]*",
    re.IGNORECASE,
)
_NEXT_DATA_RE = re.compile(r'<script[^>]+id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', re.DOTALL)
_OG_TITLE_RE = re.compile(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', re.IGNORECASE)
_OG_DESC_RE = re.compile(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']+)["\']', re.IGNORECASE)
_OG_IMAGE_RE = re.compile(r'<meta[^>]+property=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']', re.IGNORECASE)

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
}


class SpotifyError(Exception):
    """User-facing error raised when Spotify metadata resolution fails."""


@dataclass(frozen=True, slots=True)
class SpotifyTrack:
    title: str
    artist: str | None
    duration: int | None
    spotify_url: str
    search_query: str
    thumbnail: str | None = None


@dataclass(frozen=True, slots=True)
class SpotifyCollection:
    kind: str
    tracks: list[SpotifyTrack]
    title: str | None = None
    url: str | None = None
    truncated_count: int = 0


def _clean_text(value: str | None) -> str:
    if not value:
        return ""
    return unescape(value).replace("\xa0", " ").strip()


def extract_spotify_inputs(text: str | None) -> list[str]:
    """Extract unique Spotify URLs or URIs from a message string in order of appearance."""
    if not text:
        return []
    matches: list[tuple[int, str]] = []
    for pattern in (_SPOTIFY_URL_RE, _SPOTIFY_SHORT_RE, _SPOTIFY_URI_RE):
        for match in pattern.finditer(text):
            cleaned = match.group(0).rstrip(".,!?;:)]}>\"'")
            matches.append((match.start(), cleaned))
    matches.sort(key=lambda item: item[0])

    seen: set[str] = set()
    ordered: list[str] = []
    for _, value in matches:
        key = value.lower()
        if key not in seen:
            seen.add(key)
            ordered.append(value)
    return ordered


def parse_spotify_target(text: str) -> tuple[str, str] | None:
    """Parse Spotify track/album/playlist/artist kind and ID from a URL or URI."""
    cleaned = text.strip()
    m = _SPOTIFY_URI_RE.fullmatch(cleaned)
    if m:
        return m.group(1).lower(), m.group(2)
    m = _SPOTIFY_URL_RE.search(cleaned)
    if m:
        return m.group(1).lower(), m.group(2)
    return None


def is_spotify_short_url(text: str) -> bool:
    return bool(_SPOTIFY_SHORT_RE.fullmatch(text.strip()))


def _pick_thumbnail_image(images: list[dict[str, Any]] | None) -> str | None:
    """Pick an image around 300px wide (clean for Telegram audio thumbnails) or best fallback."""
    if not images:
        return None
    valid = [img for img in images if img.get("url")]
    if not valid:
        return None
    medium = [img for img in valid if int(img.get("maxWidth") or img.get("width") or 0) <= 320]
    pool = medium or valid
    best = max(pool, key=lambda img: int(img.get("maxWidth") or img.get("width") or 0))
    return best.get("url")


def _make_spotify_track(
    *,
    title: str,
    artist: str | None,
    duration_ms: int | None,
    track_id_or_uri: str | None,
    thumbnail: str | None,
) -> SpotifyTrack:
    clean_title = _clean_text(title)
    clean_artist = _clean_text(artist) or None
    track_id = (track_id_or_uri or "").strip()
    if track_id.startswith("spotify:track:"):
        track_id = track_id.split(":")[-1]
    spotify_url = f"https://open.spotify.com/track/{track_id}" if track_id else "https://open.spotify.com"
    search_query = f"{clean_artist} - {clean_title}" if clean_artist else clean_title
    duration_sec = int(duration_ms // 1000) if duration_ms and duration_ms > 0 else None
    return SpotifyTrack(
        title=clean_title,
        artist=clean_artist,
        duration=duration_sec,
        spotify_url=spotify_url,
        search_query=search_query,
        thumbnail=thumbnail,
    )


def _format_api_artists(data: dict[str, Any]) -> str:
    return ", ".join(a["name"] for a in (data.get("artists") or []) if a.get("name"))


class SpotifyResolver:
    """Resolve Spotify tracks, albums, playlists, and artists without requiring API credentials."""

    def __init__(
        self,
        *,
        client_id: str | None = None,
        client_secret: str | None = None,
        max_playlist_items: int = 10,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.max_playlist_items = max_playlist_items
        self._external_session = session is not None
        self._session = session
        self._access_token: str | None = None
        self._token_expires_at: float = 0.0

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=15)
            self._session = aiohttp.ClientSession(timeout=timeout, headers=_BROWSER_HEADERS)
            self._external_session = False
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._external_session and not self._session.closed:
            await self._session.close()

    async def _resolve_short_url(self, url: str) -> str:
        session = await self._get_session()
        async with session.get(url, allow_redirects=True) as resp:
            return str(resp.url)

    async def _get_api_token(self) -> str | None:
        if not (self.client_id and self.client_secret):
            return None
        if self._access_token and time.monotonic() < self._token_expires_at - 30:
            return self._access_token

        session = await self._get_session()
        creds = f"{self.client_id}:{self.client_secret}".encode("utf-8")
        auth_header = base64.b64encode(creds).decode("ascii")
        async with session.post(
            "https://accounts.spotify.com/api/token",
            data={"grant_type": "client_credentials"},
            headers={"Authorization": f"Basic {auth_header}"},
        ) as resp:
            if resp.status != 200:
                logger.warning("Spotify API token request returned HTTP %s; falling back to embed.", resp.status)
                return None
            payload = await resp.json()
        token = payload.get("access_token")
        expires_in = int(payload.get("expires_in") or 3600)
        if not token:
            return None
        self._access_token = token
        self._token_expires_at = time.monotonic() + expires_in
        return token

    async def _api_get(self, url: str, token: str) -> dict[str, Any]:
        session = await self._get_session()
        async with session.get(url, headers={"Authorization": f"Bearer {token}"}) as resp:
            if resp.status >= 400:
                raise RuntimeError(f"Spotify API HTTP {resp.status}")
            return await resp.json()

    async def _collect_paginated_tracks(
        self,
        initial_page: dict[str, Any],
        token: str,
        max_items: int,
        *,
        is_playlist: bool,
        fallback_thumb: str | None,
    ) -> tuple[list[SpotifyTrack], int]:
        tracks: list[SpotifyTrack] = []
        truncated = 0
        page = initial_page
        while True:
            for entry in page.get("items") or []:
                item = entry.get("track") if is_playlist else entry
                if not item or not item.get("name"):
                    continue
                if is_playlist and item.get("type") != "track":
                    continue
                if len(tracks) >= max_items:
                    truncated += 1
                    continue
                thumb = (
                    _pick_thumbnail_image((item.get("album") or {}).get("images"))
                    if is_playlist
                    else None
                ) or fallback_thumb
                tracks.append(
                    _make_spotify_track(
                        title=item["name"],
                        artist=_format_api_artists(item),
                        duration_ms=item.get("duration_ms"),
                        track_id_or_uri=item.get("id"),
                        thumbnail=thumb,
                    )
                )
            next_url = page.get("next")
            if not next_url or len(tracks) >= max_items:
                if next_url and page.get("total"):
                    truncated = max(truncated, int(page["total"]) - len(tracks))
                break
            page = await self._api_get(next_url, token)
        return tracks, max(0, truncated)

    async def _resolve_via_api(self, kind: str, item_id: str, max_items: int) -> SpotifyCollection | None:
        token = await self._get_api_token()
        if not token:
            return None

        base = "https://api.spotify.com/v1"
        if kind == "track":
            data = await self._api_get(f"{base}/tracks/{item_id}", token)
            track = _make_spotify_track(
                title=data["name"],
                artist=_format_api_artists(data),
                duration_ms=data.get("duration_ms"),
                track_id_or_uri=data.get("id") or item_id,
                thumbnail=_pick_thumbnail_image((data.get("album") or {}).get("images")),
            )
            return SpotifyCollection(kind="track", tracks=[track], url=track.spotify_url)

        if kind in {"album", "playlist"}:
            data = await self._api_get(f"{base}/{kind}s/{item_id}", token)
            thumb = _pick_thumbnail_image(data.get("images"))
            tracks, truncated = await self._collect_paginated_tracks(
                data.get("tracks") or {},
                token,
                max_items,
                is_playlist=(kind == "playlist"),
                fallback_thumb=thumb,
            )
            if not tracks:
                raise SpotifyError("В этой подборке Spotify не найдено доступных треков.")
            return SpotifyCollection(
                kind=kind,
                tracks=tracks,
                title=_clean_text(data.get("name")) or None,
                url=f"https://open.spotify.com/{kind}/{item_id}",
                truncated_count=truncated,
            )

        if kind == "artist":
            artist = await self._api_get(f"{base}/artists/{item_id}", token)
            top = await self._api_get(f"{base}/artists/{item_id}/top-tracks?market=US", token)
            thumb = _pick_thumbnail_image(artist.get("images"))
            raw_tracks = top.get("tracks") or []
            tracks = [
                _make_spotify_track(
                    title=t["name"],
                    artist=_format_api_artists(t),
                    duration_ms=t.get("duration_ms"),
                    track_id_or_uri=t.get("id"),
                    thumbnail=_pick_thumbnail_image((t.get("album") or {}).get("images")) or thumb,
                )
                for t in raw_tracks[:max_items]
                if t.get("name")
            ]
            if not tracks:
                raise SpotifyError("Не удалось найти популярные треки этого исполнителя в Spotify.")
            return SpotifyCollection(
                kind="artist",
                tracks=tracks,
                title=_clean_text(artist.get("name")) or None,
                url=f"https://open.spotify.com/artist/{item_id}",
                truncated_count=max(0, len(raw_tracks) - len(tracks)),
            )

        return None

    async def _resolve_via_embed(self, kind: str, item_id: str, max_items: int) -> SpotifyCollection:
        session = await self._get_session()
        embed_url = f"https://open.spotify.com/embed/{kind}/{item_id}"
        async with session.get(embed_url) as resp:
            if resp.status == 404:
                raise SpotifyError("Трек или плейлист Spotify не найден (возможно, ссылка устарела или он приватный).")
            if resp.status >= 400:
                raise SpotifyError(f"Spotify временно вернул ошибку HTTP {resp.status}.")
            html = await resp.text()

        match = _NEXT_DATA_RE.search(html)
        if not match:
            return await self._resolve_via_oembed_fallback(kind, item_id)

        try:
            payload = json.loads(match.group(1))
        except json.JSONDecodeError:
            return await self._resolve_via_oembed_fallback(kind, item_id)

        entity = (
            payload.get("props", {})
            .get("pageProps", {})
            .get("state", {})
            .get("data", {})
            .get("entity")
        )
        if not isinstance(entity, dict):
            return await self._resolve_via_oembed_fallback(kind, item_id)

        thumb = _pick_thumbnail_image(((entity.get("visualIdentity") or {}).get("image")))

        if kind == "track":
            title = entity.get("name") or entity.get("title")
            if not title:
                return await self._resolve_via_oembed_fallback(kind, item_id)
            artists = ", ".join(a.get("name", "") for a in (entity.get("artists") or []) if a.get("name"))
            if not artists:
                artists = entity.get("subtitle") or ""
            track = _make_spotify_track(
                title=title,
                artist=artists,
                duration_ms=entity.get("duration"),
                track_id_or_uri=entity.get("uri") or item_id,
                thumbnail=thumb,
            )
            return SpotifyCollection(kind="track", tracks=[track], url=track.spotify_url)

        raw_list = entity.get("trackList") or []
        if not raw_list:
            raise SpotifyError("В этой подборке Spotify не найдено треков.")

        tracks = [
            _make_spotify_track(
                title=entry["title"],
                artist=entry.get("subtitle"),
                duration_ms=entry.get("duration"),
                track_id_or_uri=entry.get("uri"),
                thumbnail=thumb,
            )
            for entry in raw_list[:max_items]
            if entry.get("title")
        ]
        if not tracks:
            raise SpotifyError("Не удалось извлечь треки из этой ссылки Spotify.")

        return SpotifyCollection(
            kind=kind,
            tracks=tracks,
            title=_clean_text(entity.get("name") or entity.get("title") or "Spotify"),
            url=f"https://open.spotify.com/{kind}/{item_id}",
            truncated_count=max(0, len(raw_list) - max_items),
        )

    async def _resolve_via_oembed_fallback(self, kind: str, item_id: str) -> SpotifyCollection:
        session = await self._get_session()
        canonical = f"https://open.spotify.com/{kind}/{item_id}"
        oembed_url = f"https://open.spotify.com/oembed?url={quote(canonical, safe='')}"
        title = ""
        thumb: str | None = None
        async with session.get(oembed_url) as resp:
            if resp.status == 200:
                data = await resp.json()
                title = _clean_text(data.get("title"))
                thumb = data.get("thumbnail_url")

        artist = ""
        async with session.get(canonical) as page_resp:
            if page_resp.status == 200:
                html = await page_resp.text()
                if not title:
                    m_title = _OG_TITLE_RE.search(html)
                    if m_title:
                        title = _clean_text(m_title.group(1))
                m_desc = _OG_DESC_RE.search(html)
                if m_desc and kind == "track":
                    parts = [_clean_text(p) for p in m_desc.group(1).split("·")]
                    if parts and parts[0]:
                        artist = parts[0]
                if not thumb:
                    m_img = _OG_IMAGE_RE.search(html)
                    if m_img:
                        thumb = m_img.group(1)

        if not title:
            raise SpotifyError("Не удалось получить данные из ссылки Spotify.")

        track = _make_spotify_track(
            title=title,
            artist=artist or None,
            duration_ms=None,
            track_id_or_uri=item_id,
            thumbnail=thumb,
        )
        return SpotifyCollection(kind=kind, tracks=[track], title=track.title, url=canonical)

    async def resolve(self, url_or_uri: str, *, max_items: int | None = None) -> SpotifyCollection:
        """Resolve a Spotify URL or URI into tracks without needing an account."""
        target = url_or_uri.strip()
        if is_spotify_short_url(target):
            try:
                target = await self._resolve_short_url(target)
            except Exception as exc:
                raise SpotifyError("Не удалось раскрыть короткую ссылку Spotify.") from exc

        parsed = parse_spotify_target(target)
        if not parsed:
            raise SpotifyError(
                "Не удалось распознать ссылку Spotify. Поддерживаются треки, альбомы, плейлисты и исполнители."
            )

        kind, item_id = parsed
        limit = max_items or self.max_playlist_items

        if self.client_id and self.client_secret:
            try:
                api_res = await self._resolve_via_api(kind, item_id, limit)
                if api_res is not None:
                    return api_res
            except SpotifyError:
                raise
            except Exception as exc:
                logger.warning("Spotify API failed (%s); falling back to embed parser.", exc)

        return await self._resolve_via_embed(kind, item_id, limit)
