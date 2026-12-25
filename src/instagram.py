from __future__ import annotations

import asyncio
import html
import json
import logging
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import aiohttp
import yt_dlp

from .config import ensure_ascii_ca_bundle
from .tiktok import (
    DownloadedTikTok,
    MediaKind,
    _build_impersonate_target,
    _pick_audio_url,
    pick_clean_formats,
)

logger = logging.getLogger(__name__)

_INSTAGRAM_URL_RE = re.compile(
    r"https?://(?:(?:www|m)\.)?(?:instagram\.com|instagr\.am)/"
    r"(?:(?:[A-Za-z0-9._-]+/)?(?:reel|reels|p|tv)/[A-Za-z0-9_-]+"
    r"|share/(?:reel/|p/)?[A-Za-z0-9_-]+"
    r"|stories/[A-Za-z0-9._-]+/[0-9]+)[^\s<>\"'()]*",
    re.IGNORECASE,
)
_SHORTCODE_RE = re.compile(r"/(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)", re.IGNORECASE)

_TRACKING_PARAMS = {"igsh", "igshid", "utm_source", "utm_medium", "utm_campaign", "utm_content", "utm_term"}

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.instagram.com/",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
}


class InstagramDownloadError(Exception):
    """User-facing error raised when an Instagram video download fails."""


DownloadedInstagram = DownloadedTikTok


def _strip_tracking_query(url: str) -> str:
    parsed = urlparse(url)
    if not parsed.query:
        return url
    filtered = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_PARAMS
    ]
    return urlunparse(parsed._replace(query=urlencode(filtered)))


def extract_instagram_urls(text: str | None) -> list[str]:
    """Extract unique Instagram Reel/Post/TV/Share URLs from a message string."""
    if not text:
        return []
    seen: set[str] = set()
    urls: list[str] = []
    for raw in _INSTAGRAM_URL_RE.findall(text):
        cleaned = _strip_tracking_query(raw.rstrip(".,!?;:)]}>\"'"))
        parsed = urlparse(cleaned)
        if parsed.scheme in {"http", "https"} and parsed.netloc and cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls


def extract_shortcode(url: str) -> str | None:
    match = _SHORTCODE_RE.search(urlparse(url).path)
    return match.group(1) if match else None


def _unescape_json_str(raw: str) -> str:
    try:
        decoded = json.loads(f'"{raw}"')
    except Exception:
        decoded = raw.replace("\\/", "/")
    return html.unescape(decoded)


def parse_instagram_embed_html(html_text: str, *, url: str) -> dict[str, Any] | None:
    """Extract watermark-free video URL and basic metadata from Instagram embed HTML."""
    if not html_text:
        return None

    video_url: str | None = None
    json_match = re.search(r'"video_url"\s*:\s*"([^"]+)"', html_text)
    if json_match:
        video_url = _unescape_json_str(json_match.group(1))
    else:
        src_match = re.search(r'<video[^>]+src=["\']([^"\']+)["\']', html_text, re.IGNORECASE)
        if src_match:
            video_url = html.unescape(src_match.group(1))

    if not video_url or not video_url.startswith(("http://", "https://")):
        return None

    author: str | None = None
    user_match = re.search(r'"username"\s*:\s*"([^"]+)"', html_text)
    if user_match:
        author = _unescape_json_str(user_match.group(1)).strip() or None
    else:
        alt_user = re.search(r'class="UsernameText"[^>]*>([^<]+)<', html_text)
        if alt_user:
            author = html.unescape(alt_user.group(1)).strip() or None

    title = "Instagram видео"
    cap_match = re.search(r'<div class="Caption"[^>]*>(.*?)</div>', html_text, re.DOTALL | re.IGNORECASE)
    if cap_match:
        plain = re.sub(r"<[^>]+>", " ", cap_match.group(1))
        plain = re.sub(r"\s+", " ", html.unescape(plain)).strip()
        if plain:
            title = plain

    width: int | None = None
    height: int | None = None
    dim_match = re.search(r'"dimensions"\s*:\s*\{\s*"height"\s*:\s*(\d+)\s*,\s*"width"\s*:\s*(\d+)\s*\}', html_text)
    if dim_match:
        height = int(dim_match.group(1))
        width = int(dim_match.group(2))

    return {
        "video_url": video_url,
        "author": author,
        "title": title,
        "width": width,
        "height": height,
        "url": url,
    }


def _select_video_entry(info: dict[str, Any]) -> dict[str, Any]:
    """Select the first video entry from an extracted Instagram carousel or single post."""
    if "entries" not in info:
        return info
    entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
    if not entries:
        raise InstagramDownloadError("Медиа по ссылке Instagram не найдено.")
    for entry in entries:
        formats = entry.get("formats") or []
        if any(f.get("vcodec") not in (None, "none") for f in formats) or entry.get("ext") == "mp4":
            return entry
    return entries[0]


class InstagramDownloader:
    """Downloads watermark-free Instagram Reels/Posts/TV videos using yt-dlp + embed fallback."""

    def __init__(
        self,
        *,
        max_upload_mb: int = 49,
        max_concurrent_downloads: int = 4,
        cookies_file: str | None = None,
        ffmpeg_path: str | None = None,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.max_bytes = max(1, max_upload_mb) * 1024 * 1024
        self.cookies_file = cookies_file
        self.ffmpeg_path = ffmpeg_path
        self._semaphore = asyncio.Semaphore(max(1, max_concurrent_downloads))
        self._external_session = session is not None
        self._session = session

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=45)
            self._session = aiohttp.ClientSession(timeout=timeout, headers=_BROWSER_HEADERS)
            self._external_session = False
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._external_session and not self._session.closed:
            await self._session.close()

    def _base_ytdlp_opts(self) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "socket_timeout": 20,
            "retries": 3,
        }
        imp = _build_impersonate_target()
        if imp is not None:
            opts["impersonate"] = imp
        if self.cookies_file:
            opts["cookiefile"] = self.cookies_file
        if self.ffmpeg_path:
            opts["ffmpeg_location"] = self.ffmpeg_path
        return opts

    def _extract_and_download_ytdlp_sync(self, url: str, temp_dir: Path) -> DownloadedTikTok:
        ensure_ascii_ca_bundle()
        opts = self._base_ytdlp_opts()

        with yt_dlp.YoutubeDL(opts) as ydl:
            raw_info = ydl.extract_info(url, download=False)
            if not raw_info:
                raise InstagramDownloadError("Не удалось получить данные о посте Instagram.")
            info = _select_video_entry(raw_info)

            formats = list(info.get("formats") or [])
            clean_formats = pick_clean_formats(formats, max_bytes=self.max_bytes)
            if not clean_formats and info.get("url") and info.get("vcodec") not in (None, "none"):
                clean_formats = [info]

            audio_url = _pick_audio_url(formats)
            title = (info.get("title") or info.get("description") or "Instagram видео").strip()
            author = (info.get("uploader") or info.get("uploader_id") or info.get("channel") or "").strip() or None
            duration = int(info["duration"]) if isinstance(info.get("duration"), (int, float)) else None
            target_url = str(info.get("webpage_url") or url)

            for idx, fmt in enumerate(clean_formats[:4]):
                dest = temp_dir / f"ig_{idx}.mp4"
                headers = dict(fmt.get("http_headers") or info.get("http_headers") or _BROWSER_HEADERS)
                try:
                    req = yt_dlp.networking.Request(str(fmt["url"]), headers=headers)
                    resp = ydl.urlopen(req)
                    try:
                        content_len = resp.headers.get("Content-Length")
                        if content_len and content_len.isdigit() and int(content_len) > self.max_bytes:
                            raise InstagramDownloadError("Файл слишком большой для Telegram (> 50 МБ).")
                        written = 0
                        with dest.open("wb") as fh:
                            while True:
                                chunk = resp.read(65536)
                                if not chunk:
                                    break
                                written += len(chunk)
                                if written > self.max_bytes:
                                    raise InstagramDownloadError("Файл превысил лимит Telegram (50 МБ).")
                                fh.write(chunk)
                    finally:
                        resp.close()
                    if written == 0:
                        raise InstagramDownloadError("Скачался пустой файл.")
                    return DownloadedTikTok(
                        kind=MediaKind.VIDEO,
                        url=target_url,
                        title=title,
                        author=author,
                        duration=duration,
                        width=int(fmt["width"]) if fmt.get("width") else None,
                        height=int(fmt["height"]) if fmt.get("height") else None,
                        video_path=dest,
                        audio_url=audio_url,
                        temp_dir=temp_dir,
                    )
                except Exception:
                    dest.unlink(missing_ok=True)
                    continue

        # Instagram frequently serves separate DASH H.264 + AAC streams; merge with FFmpeg if present.
        has_dash_video = any(f.get("vcodec") not in (None, "none") for f in formats)
        if has_dash_video and self.ffmpeg_path:
            merge_opts = self._base_ytdlp_opts()
            merge_opts.update(
                {
                    "format": (
                        f"bestvideo[vcodec^=avc1][filesize<={self.max_bytes}]+bestaudio[ext=m4a]"
                        f"/bestvideo[ext=mp4][filesize<={self.max_bytes}]+bestaudio"
                        "/best[vcodec^=avc1][ext=mp4]/best[ext=mp4]/best"
                    ),
                    "merge_output_format": "mp4",
                    "outtmpl": str(temp_dir / "ig_merged.%(ext)s"),
                }
            )
            with yt_dlp.YoutubeDL(merge_opts) as merge_ydl:
                merge_ydl.extract_info(target_url, download=True)

            merged_files = sorted(temp_dir.glob("ig_merged*.mp4"))
            if not merged_files:
                merged_files = sorted(
                    p for p in temp_dir.iterdir() if p.is_file() and p.suffix.lower() in {".mp4", ".mov", ".mkv"}
                )
            if merged_files:
                merged = merged_files[0]
                if merged.stat().st_size > self.max_bytes:
                    merged.unlink(missing_ok=True)
                    raise InstagramDownloadError("Видео превышает лимит Telegram (50 МБ).")
                if merged.stat().st_size > 0:
                    return DownloadedTikTok(
                        kind=MediaKind.VIDEO,
                        url=target_url,
                        title=title,
                        author=author,
                        duration=duration,
                        width=int(info["width"]) if info.get("width") else None,
                        height=int(info["height"]) if info.get("height") else None,
                        video_path=merged,
                        audio_url=audio_url,
                        temp_dir=temp_dir,
                    )

        raise InstagramDownloadError("Не найден видеопоток Instagram без водяного знака подходящего размера.")

    async def _download_via_ytdlp(self, url: str, temp_dir: Path) -> DownloadedTikTok:
        return await asyncio.to_thread(self._extract_and_download_ytdlp_sync, url, temp_dir)

    async def _download_file(self, url: str, dest: Path) -> int:
        session = await self._get_session()
        async with session.get(url, headers=_BROWSER_HEADERS, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise InstagramDownloadError(f"Сервер Instagram вернул HTTP {resp.status} при загрузке видео.")
            if resp.content_length and resp.content_length > self.max_bytes:
                raise InstagramDownloadError("Видео превышает лимит Telegram (50 МБ).")
            written = 0
            with dest.open("wb") as fh:
                async for chunk in resp.content.iter_chunked(65536):
                    written += len(chunk)
                    if written > self.max_bytes:
                        raise InstagramDownloadError("Видео превысило лимит Telegram (50 МБ).")
                    fh.write(chunk)
        if written == 0:
            raise InstagramDownloadError("Скачался пустой видеофайл.")
        return written

    async def _fetch_embed_html(self, embed_url: str) -> str:
        # Prefer curl_cffi Chrome TLS impersonation when available for reliable public embed access.
        def _curl_fetch() -> str | None:
            try:
                ca_bundle = ensure_ascii_ca_bundle()
                from curl_cffi import requests as cffi_requests

                resp = cffi_requests.get(
                    embed_url,
                    headers=_BROWSER_HEADERS,
                    impersonate="chrome",
                    timeout=20,
                    verify=ca_bundle if ca_bundle else True,
                )
                if resp.status_code < 400:
                    return resp.text
            except Exception:
                return None
            return None

        if not self._external_session:
            cffi_html = await asyncio.to_thread(_curl_fetch)
            if cffi_html:
                return cffi_html

        session = await self._get_session()
        async with session.get(embed_url, headers=_BROWSER_HEADERS, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise InstagramDownloadError(f"Instagram embed вернул HTTP {resp.status}.")
            return await resp.text()

    async def _resolve_share_url(self, url: str) -> str:
        if "/share/" not in urlparse(url).path.lower():
            return url
        try:
            session = await self._get_session()
            async with session.get(url, headers=_BROWSER_HEADERS, allow_redirects=True) as resp:
                final_url = str(resp.url)
                if extract_shortcode(final_url):
                    return _strip_tracking_query(final_url)
        except Exception:
            pass
        return url

    async def _download_via_embed(self, url: str, temp_dir: Path) -> DownloadedTikTok:
        shortcode = extract_shortcode(url)
        if not shortcode:
            raise InstagramDownloadError("Не удалось определить код поста Instagram (нужна ссылка /reel/ или /p/).")

        embed_url = f"https://www.instagram.com/p/{shortcode}/embed/captioned/"
        html_text = await self._fetch_embed_html(embed_url)
        parsed = parse_instagram_embed_html(html_text, url=url)
        if parsed is None:
            raise InstagramDownloadError(
                "Не удалось получить видео с Instagram (возможно, пост приватный, возрастной 18+ или содержит только фото)."
            )

        dest = temp_dir / "ig_embed.mp4"
        await self._download_file(str(parsed["video_url"]), dest)
        return DownloadedTikTok(
            kind=MediaKind.VIDEO,
            url=url,
            title=str(parsed["title"]),
            author=parsed.get("author"),
            width=parsed.get("width"),
            height=parsed.get("height"),
            video_path=dest,
            temp_dir=temp_dir,
        )

    async def download(self, url: str) -> DownloadedTikTok:
        """Download an Instagram Reel/Post/TV video without watermark."""
        cleaned = url.strip()
        if not extract_instagram_urls(cleaned):
            raise InstagramDownloadError("Пожалуйста, отправьте корректную ссылку на Instagram (Reels / пост / TV).")

        async with self._semaphore:
            temp_dir = Path(tempfile.mkdtemp(prefix="ig_"))
            try:
                resolved = await self._resolve_share_url(cleaned)
                try:
                    return await self._download_via_ytdlp(resolved, temp_dir)
                except Exception as yt_err:
                    logger.warning("yt-dlp failed for Instagram %s (%s); trying embed fallback.", resolved, yt_err)
                    try:
                        return await self._download_via_embed(resolved, temp_dir)
                    except InstagramDownloadError:
                        raise
                    except Exception as emb_err:
                        raise InstagramDownloadError(
                            f"Не удалось скачать видео с Instagram ({emb_err}). "
                            "Если аккаунт закрытый или 18+, добавьте INSTAGRAM_COOKIES_FILE в .env."
                        ) from emb_err
            except Exception:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise

    async def download_audio(self, audio_url: str) -> tuple[Path, Path]:
        """Download extracted Instagram audio stream into a temporary directory."""
        async with self._semaphore:
            temp_dir = Path(tempfile.mkdtemp(prefix="ig_aud_"))
            dest = temp_dir / "instagram_audio.m4a"
            try:
                await self._download_file(audio_url, dest)
                return temp_dir, dest
            except Exception:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
