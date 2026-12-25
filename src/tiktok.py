from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from enum import Enum
import logging
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any
from urllib.parse import urlparse

import aiohttp
import yt_dlp

from .config import ensure_ascii_ca_bundle

logger = logging.getLogger(__name__)

_TIKTOK_URL_RE = re.compile(
    r"https?://(?:(?:www|m|vm|vt)\.)?tiktok\.com/[^\s<>\"'()]+",
    re.IGNORECASE,
)

_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.tiktok.com/",
}


class MediaKind(str, Enum):
    VIDEO = "video"
    PHOTOS = "photos"


class TikTokDownloadError(Exception):
    """User-facing error raised when a TikTok download fails."""


@dataclass(slots=True)
class DownloadedTikTok:
    kind: MediaKind
    url: str
    title: str
    author: str | None = None
    duration: int | None = None
    width: int | None = None
    height: int | None = None
    video_path: Path | None = None
    photo_paths: list[Path] = field(default_factory=list)
    audio_url: str | None = None
    temp_dir: Path | None = None

    def cleanup(self) -> None:
        if self.temp_dir is not None:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None


def extract_tiktok_urls(text: str | None) -> list[str]:
    """Extract unique TikTok URLs from a message string."""
    if not text:
        return []
    seen: set[str] = set()
    urls: list[str] = []
    for raw in _TIKTOK_URL_RE.findall(text):
        cleaned = raw.rstrip(".,!?;:)]}>\"'")
        parsed = urlparse(cleaned)
        if parsed.scheme in {"http", "https"} and parsed.netloc and cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls


def is_watermarked_format(fmt: dict[str, Any]) -> bool:
    """Return True if a yt-dlp TikTok format carries a watermark."""
    fmt_id = (fmt.get("format_id") or "").strip().lower()
    fmt_note = (fmt.get("format_note") or "").strip().lower()
    return fmt_id == "download" or "watermark" in fmt_note


def pick_clean_formats(formats: list[dict[str, Any]], *, max_bytes: int) -> list[dict[str, Any]]:
    """Order watermark-free muxed MP4 formats by compatibility (H.264 first), quality, and size."""
    candidates: list[dict[str, Any]] = []
    for fmt in formats:
        if is_watermarked_format(fmt):
            continue
        if not fmt.get("url"):
            continue
        if fmt.get("vcodec") in (None, "none") or fmt.get("acodec") in (None, "none"):
            continue
        size = fmt.get("filesize") or fmt.get("filesize_approx")
        if isinstance(size, (int, float)) and size > max_bytes:
            continue
        candidates.append(fmt)

    def _score(fmt: dict[str, Any]) -> tuple[int, int, int, float]:
        vcodec = (fmt.get("vcodec") or "").lower()
        is_h264 = 1 if ("h264" in vcodec or "avc" in vcodec) else 0
        ext_mp4 = 1 if (fmt.get("ext") or "").lower() == "mp4" else 0
        height = int(fmt.get("height") or 0)
        tbr = float(fmt.get("tbr") or fmt.get("vbr") or 0.0)
        return (is_h264, ext_mp4, height, tbr)

    return sorted(candidates, key=_score, reverse=True)


def _pick_audio_url(formats: list[dict[str, Any]]) -> str | None:
    for fmt in formats:
        if fmt.get("url") and fmt.get("vcodec") in (None, "none") and fmt.get("acodec") not in (None, "none"):
            return str(fmt["url"])
    return None


def _build_impersonate_target() -> Any | None:
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget

        return ImpersonateTarget.from_str("chrome")
    except Exception:
        return None


class TikTokDownloader:
    """Downloads watermark-free TikTok videos and photo slideshows using yt-dlp + TikWM fallback."""

    def __init__(
        self,
        *,
        max_upload_mb: int = 49,
        max_concurrent_downloads: int = 4,
        cookies_file: str | None = None,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self.max_bytes = max(1, max_upload_mb) * 1024 * 1024
        self.cookies_file = cookies_file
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

    def _extract_and_download_ytdlp_sync(self, url: str, temp_dir: Path) -> DownloadedTikTok:
        ensure_ascii_ca_bundle()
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

        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                raise TikTokDownloadError("Не удалось получить данные о видео.")
            if "entries" in info:
                entries = [e for e in (info.get("entries") or []) if e]
                if not entries:
                    raise TikTokDownloadError("Видео по ссылке не найдено.")
                info = entries[0]

            formats = list(info.get("formats") or [])
            clean_formats = pick_clean_formats(formats, max_bytes=self.max_bytes)
            if not clean_formats:
                if info.get("url") and not is_watermarked_format(info):
                    clean_formats = [info]
                else:
                    raise TikTokDownloadError("Не найден поток без водяного знака подходящего размера.")

            audio_url = _pick_audio_url(formats)
            title = (info.get("title") or info.get("description") or "TikTok видео").strip()
            author = (info.get("uploader") or info.get("creator") or info.get("channel") or "").strip() or None
            duration = int(info["duration"]) if isinstance(info.get("duration"), (int, float)) else None

            last_err: Exception | None = None
            for idx, fmt in enumerate(clean_formats[:4]):
                dest = temp_dir / f"tiktok_{idx}.mp4"
                headers = dict(fmt.get("http_headers") or info.get("http_headers") or _BROWSER_HEADERS)
                try:
                    req = yt_dlp.networking.Request(str(fmt["url"]), headers=headers)
                    resp = ydl.urlopen(req)
                    try:
                        content_len = resp.headers.get("Content-Length")
                        if content_len and content_len.isdigit() and int(content_len) > self.max_bytes:
                            raise TikTokDownloadError("Файл слишком большой для Telegram (> 50 МБ).")
                        written = 0
                        with dest.open("wb") as fh:
                            while True:
                                chunk = resp.read(65536)
                                if not chunk:
                                    break
                                written += len(chunk)
                                if written > self.max_bytes:
                                    raise TikTokDownloadError("Файл превысил лимит Telegram (50 МБ).")
                                fh.write(chunk)
                    finally:
                        resp.close()
                    if written == 0:
                        raise TikTokDownloadError("Скачался пустой файл.")
                    return DownloadedTikTok(
                        kind=MediaKind.VIDEO,
                        url=info.get("webpage_url") or url,
                        title=title,
                        author=author,
                        duration=duration,
                        width=int(fmt["width"]) if fmt.get("width") else None,
                        height=int(fmt["height"]) if fmt.get("height") else None,
                        video_path=dest,
                        audio_url=audio_url,
                        temp_dir=temp_dir,
                    )
                except Exception as exc:
                    last_err = exc
                    dest.unlink(missing_ok=True)
                    continue

            raise TikTokDownloadError(f"Не удалось скачать видео без водяного знака: {last_err}")

    async def _download_via_ytdlp(self, url: str, temp_dir: Path) -> DownloadedTikTok:
        return await asyncio.to_thread(self._extract_and_download_ytdlp_sync, url, temp_dir)

    async def _download_file(
        self,
        url: str,
        dest: Path,
        *,
        headers: dict[str, str] | None = None,
        enforce_limit: bool = True,
    ) -> int:
        session = await self._get_session()
        async with session.get(url, headers=headers or _BROWSER_HEADERS, allow_redirects=True) as resp:
            if resp.status >= 400:
                raise TikTokDownloadError(f"Сервер вернул ошибку HTTP {resp.status} при скачивании файла.")
            if enforce_limit and resp.content_length and resp.content_length > self.max_bytes:
                raise TikTokDownloadError("Файл слишком большой для Telegram (> 50 МБ).")
            written = 0
            with dest.open("wb") as fh:
                async for chunk in resp.content.iter_chunked(65536):
                    written += len(chunk)
                    if enforce_limit and written > self.max_bytes:
                        raise TikTokDownloadError("Файл превысил лимит Telegram (50 МБ).")
                    fh.write(chunk)
        if written == 0:
            raise TikTokDownloadError("Скачался пустой файл.")
        return written

    async def _download_via_tikwm(self, url: str, temp_dir: Path) -> DownloadedTikTok:
        session = await self._get_session()
        async with session.post(
            "https://www.tikwm.com/api/",
            data={"url": url, "hd": "1"},
            headers={**_BROWSER_HEADERS, "Accept": "application/json"},
        ) as resp:
            if resp.status >= 400:
                raise TikTokDownloadError(f"Резервный сервис TikWM вернул HTTP {resp.status}.")
            payload = await resp.json()

        if payload.get("code") != 0 or not isinstance(payload.get("data"), dict):
            msg = payload.get("msg") or "неизвестная ошибка"
            raise TikTokDownloadError(f"Не удалось получить видео с TikTok ({msg}).")

        data = payload["data"]
        title = (data.get("title") or "TikTok").strip()
        author_obj = data.get("author") or {}
        author = (author_obj.get("unique_id") or author_obj.get("nickname") or "").strip() or None
        duration = int(data["duration"]) if isinstance(data.get("duration"), (int, float)) and data["duration"] > 0 else None
        audio_url = data.get("music") or None

        images = data.get("images") or []
        if images:
            photo_paths: list[Path] = []
            for idx, img_url in enumerate(images[:20]):
                p = temp_dir / f"slide_{idx}.jpg"
                await self._download_file(str(img_url), p, enforce_limit=True)
                photo_paths.append(p)
            return DownloadedTikTok(
                kind=MediaKind.PHOTOS,
                url=url,
                title=title,
                author=author,
                photo_paths=photo_paths,
                audio_url=audio_url,
                temp_dir=temp_dir,
            )

        candidates: list[str] = []
        hdplay = data.get("hdplay")
        play = data.get("play")
        hd_size = data.get("hd_size") or 0
        play_size = data.get("size") or 0
        if hdplay and (not hd_size or hd_size <= self.max_bytes):
            candidates.append(str(hdplay))
        if play and (not play_size or play_size <= self.max_bytes):
            candidates.append(str(play))
        if not candidates and play:
            candidates.append(str(play))

        if not candidates:
            raise TikTokDownloadError("Видео без водяного знака не найдено или превышает 50 МБ.")

        last_err: Exception | None = None
        for idx, media_url in enumerate(candidates):
            dest = temp_dir / f"tikwm_{idx}.mp4"
            try:
                await self._download_file(media_url, dest, enforce_limit=True)
                return DownloadedTikTok(
                    kind=MediaKind.VIDEO,
                    url=url,
                    title=title,
                    author=author,
                    duration=duration,
                    video_path=dest,
                    audio_url=audio_url,
                    temp_dir=temp_dir,
                )
            except Exception as exc:
                last_err = exc
                dest.unlink(missing_ok=True)

        raise TikTokDownloadError(f"Не удалось скачать видео: {last_err}")

    async def download(self, url: str) -> DownloadedTikTok:
        """Download a TikTok video or photo slideshow without watermark."""
        cleaned = url.strip()
        if not extract_tiktok_urls(cleaned):
            raise TikTokDownloadError("Пожалуйста, отправьте корректную ссылку на TikTok.")

        async with self._semaphore:
            temp_dir = Path(tempfile.mkdtemp(prefix="tt_"))
            try:
                is_photo_link = "/photo/" in cleaned.lower()
                if not is_photo_link:
                    try:
                        return await self._download_via_ytdlp(cleaned, temp_dir)
                    except Exception as yt_err:
                        logger.warning("yt-dlp failed for %s (%s); trying TikWM fallback.", cleaned, yt_err)
                return await self._download_via_tikwm(cleaned, temp_dir)
            except Exception:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise

    async def download_audio(self, audio_url: str) -> tuple[Path, Path]:
        """Download extracted TikTok audio track into a temporary directory."""
        async with self._semaphore:
            temp_dir = Path(tempfile.mkdtemp(prefix="tt_aud_"))
            ext = ".mp3" if ".mp3" in audio_url.lower() else ".m4a"
            dest = temp_dir / f"tiktok_audio{ext}"
            try:
                try:
                    await self._download_file(audio_url, dest, enforce_limit=True)
                except TikTokDownloadError:
                    def _ytdlp_fetch() -> None:
                        ensure_ascii_ca_bundle()
                        opts: dict[str, Any] = {"quiet": True, "no_warnings": True}
                        imp = _build_impersonate_target()
                        if imp is not None:
                            opts["impersonate"] = imp
                        with yt_dlp.YoutubeDL(opts) as ydl:
                            resp = ydl.urlopen(yt_dlp.networking.Request(audio_url, headers=_BROWSER_HEADERS))
                            try:
                                written = 0
                                with dest.open("wb") as fh:
                                    while chunk := resp.read(65536):
                                        written += len(chunk)
                                        if written > self.max_bytes:
                                            raise TikTokDownloadError("Аудиофайл превышает 50 МБ.")
                                        fh.write(chunk)
                            finally:
                                resp.close()

                    await asyncio.to_thread(_ytdlp_fetch)
                return temp_dir, dest
            except Exception:
                shutil.rmtree(temp_dir, ignore_errors=True)
                raise
