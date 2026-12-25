from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any
from urllib.parse import parse_qs, urlparse

import aiohttp
import yt_dlp

from .spotify import SpotifyError, SpotifyResolver

logger = logging.getLogger(__name__)

_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}

_URL_RE = re.compile(r"https?://[^\s<>\"'()]+", re.IGNORECASE)
_YT_VIDEO_ID_RE = re.compile(r"/vi(?:_webp)?/([A-Za-z0-9_-]{11})/")
_SKIPPED_TITLES = {"[private video]", "[deleted video]"}
_UNWANTED_MODIFIERS = (
    "nightcore",
    "slowed",
    "reverb",
    "sped up",
    "8d audio",
    "8d ",
    "karaoke",
    "instrumental",
    "bass boosted",
    "cover",
    "1 hour",
    "10 hours",
)
_SUPPORTED_TELEGRAM_AUDIO_EXTS = {".m4a", ".mp3"}
_MAX_THUMBNAIL_BYTES = 200 * 1024
_MAX_VIDEO_HEIGHT = 1080


class MusicDownloadError(Exception):
    """User-facing error raised when music or media search/download fails."""


@dataclass(frozen=True, slots=True)
class SongCandidate:
    title: str
    url: str
    artist: str | None = None
    duration: int | None = None
    thumbnail: str | None = None
    source: str = "youtube"
    source_url: str | None = None

    @property
    def display_label(self) -> str:
        base = f"{self.artist} — {self.title}" if self.artist else self.title
        if self.duration and self.duration > 0:
            return f"{base} ({format_duration(self.duration)})"
        return base


@dataclass(frozen=True, slots=True)
class SongCollection:
    songs: list[SongCandidate]
    playlist_title: str | None = None
    playlist_url: str | None = None
    truncated_count: int = 0
    source: str = "youtube"


@dataclass(frozen=True, slots=True)
class VideoQualityOption:
    height: int
    format_spec: str
    estimated_bytes: int | None = None

    @property
    def button_label(self) -> str:
        if self.estimated_bytes and self.estimated_bytes > 0:
            mb = self.estimated_bytes / (1024 * 1024)
            return f"🎬 {self.height}p (~{mb:.1f} МБ)"
        return f"🎬 {self.height}p"


@dataclass(frozen=True, slots=True)
class YouTubeMediaInfo:
    title: str
    url: str
    artist: str | None
    duration: int | None
    thumbnail: str | None
    audio_candidate: SongCandidate
    audio_bytes: int | None
    video_options: list[VideoQualityOption]


@dataclass(slots=True)
class DownloadedAudio:
    audio_path: Path
    title: str
    artist: str | None = None
    duration: int | None = None
    thumbnail_path: Path | None = None
    source_url: str = ""
    temp_dir: Path | None = None

    def cleanup(self) -> None:
        if self.temp_dir is not None:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None


@dataclass(slots=True)
class DownloadedVideo:
    video_path: Path
    title: str
    artist: str | None = None
    duration: int | None = None
    width: int | None = None
    height: int | None = None
    thumbnail_path: Path | None = None
    source_url: str = ""
    temp_dir: Path | None = None

    def cleanup(self) -> None:
        if self.temp_dir is not None:
            shutil.rmtree(self.temp_dir, ignore_errors=True)
            self.temp_dir = None


def format_duration(seconds: int | None) -> str:
    """Format duration in seconds as M:SS or H:MM:SS."""
    if not seconds or seconds <= 0:
        return "--:--"
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def extract_youtube_urls(text: str | None) -> list[str]:
    """Extract unique YouTube / YouTube Music / youtu.be URLs from text."""
    if not text:
        return []
    seen: set[str] = set()
    urls: list[str] = []
    for raw in _URL_RE.findall(text):
        cleaned = raw.rstrip(".,!?;:)]}>\"'")
        parsed = urlparse(cleaned)
        host = (parsed.hostname or "").lower()
        if parsed.scheme in {"http", "https"} and host in _YOUTUBE_HOSTS and cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls


def has_any_url(text: str | None) -> bool:
    """Return True if text contains any HTTP(S) URL."""
    return bool(text and _URL_RE.search(text))


def is_youtube_playlist_url(url: str) -> bool:
    """Return True when the YouTube URL targets a playlist rather than a single watch video."""
    parsed = urlparse(url.strip())
    query = parse_qs(parsed.query)
    if parsed.path.rstrip("/").endswith("/playlist") and "list" in query:
        return True
    if "list" in query and "v" not in query and (parsed.hostname or "").lower() != "youtu.be":
        return True
    return False


def is_youtube_shorts_url(url: str) -> bool:
    """Return True if the URL points to YouTube Shorts."""
    parsed = urlparse(url.strip())
    return parsed.path.lower().startswith("/shorts/")


def is_youtube_music_url(url: str) -> bool:
    """Return True if the URL uses music.youtube.com."""
    return (urlparse(url.strip()).hostname or "").lower() == "music.youtube.com"


def _estimate_format_bytes(fmt: dict[str, Any], duration: int | None) -> int | None:
    raw_size = fmt.get("filesize") or fmt.get("filesize_approx")
    if isinstance(raw_size, (int, float)) and raw_size > 0:
        return int(raw_size)
    rate = fmt.get("tbr") or fmt.get("abr") or fmt.get("vbr")
    if isinstance(rate, (int, float)) and rate > 0 and duration and duration > 0:
        return int((float(rate) * 1000.0 / 8.0) * float(duration))
    return None


def _quality_resolution(fmt: dict[str, Any]) -> int | None:
    h = fmt.get("height")
    w = fmt.get("width")
    if isinstance(h, (int, float)) and isinstance(w, (int, float)) and h > 0 and w > 0:
        return int(min(h, w))
    if isinstance(h, (int, float)) and h > 0:
        return int(h)
    return None


def _clean_artist_name(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.endswith(" - Topic"):
        cleaned = cleaned[:-8].strip()
    return cleaned or None


def _entry_to_watch_url(entry: dict[str, Any]) -> str:
    url = entry.get("url") or entry.get("webpage_url") or ""
    if url.startswith("http"):
        return url
    vid = entry.get("id")
    if vid:
        return f"https://www.youtube.com/watch?v={vid}"
    return url


def _pick_thumbnail_url(info: dict[str, Any]) -> str | None:
    thumbs = info.get("thumbnails") or []
    for thumb in reversed(thumbs):
        url = (thumb.get("url") or "").strip()
        if url.startswith("http") and ".webp" not in url.lower():
            return url
    url = (info.get("thumbnail") or "").strip()
    if url:
        match = _YT_VIDEO_ID_RE.search(url)
        if ".webp" in url.lower() and match:
            return f"https://i.ytimg.com/vi/{match.group(1)}/hqdefault.jpg"
        return url
    vid = info.get("id")
    if vid and len(str(vid)) == 11:
        return f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
    return None


def score_spotify_candidate(
    candidate: dict[str, Any],
    *,
    target_title: str,
    target_duration: int | None,
) -> float:
    """Score a YouTube search result against known Spotify track metadata."""
    score = 0.0
    cand_title = (candidate.get("title") or "").lower()
    cand_channel = (candidate.get("channel") or candidate.get("uploader") or "").lower()
    target_lower = target_title.lower()

    if cand_title in _SKIPPED_TITLES or not cand_title:
        return -10000.0

    cand_dur = candidate.get("duration")
    if target_duration and target_duration > 0 and isinstance(cand_dur, (int, float)) and cand_dur > 0:
        diff = abs(float(cand_dur) - float(target_duration))
        if diff <= 5:
            score += 60.0
        elif diff <= 15:
            score += 30.0
        else:
            score -= min(diff, 120.0)
        if cand_dur > max(target_duration * 2.0, target_duration + 180):
            score -= 200.0

    for modifier in _UNWANTED_MODIFIERS:
        if modifier in cand_title and modifier not in target_lower:
            score -= 70.0

    if "topic" in cand_channel:
        score += 30.0
    if "official audio" in cand_title or "official music video" in cand_title:
        score += 15.0
    elif "official" in cand_title or "official" in cand_channel:
        score += 8.0

    return score


class _YtdlpErrorLogger:
    """Capture yt-dlp error lines for clean diagnostics."""

    def __init__(self) -> None:
        self.errors: list[str] = []

    def debug(self, msg: str) -> None:
        return None

    def warning(self, msg: str) -> None:
        logger.debug("yt-dlp warning: %s", msg)

    def error(self, msg: str) -> None:
        self.errors.append(msg)
        logger.warning("yt-dlp error: %s", msg)


class MusicDownloader:
    """Searches and downloads audio tracks from YouTube and Spotify under Telegram size limits."""

    def __init__(
        self,
        *,
        max_upload_mb: int = 49,
        max_concurrent_downloads: int = 4,
        max_playlist_songs: int = 10,
        ffmpeg_path: str | None = None,
        youtube_cookies_file: str | None = None,
        spotify_client_id: str | None = None,
        spotify_client_secret: str | None = None,
    ) -> None:
        self.max_bytes = max_upload_mb * 1024 * 1024
        self.max_upload_mb = max_upload_mb
        self.max_playlist_songs = max_playlist_songs
        self.ffmpeg_path = ffmpeg_path
        self.youtube_cookies_file = youtube_cookies_file
        self._semaphore = asyncio.Semaphore(max_concurrent_downloads)
        self.spotify = SpotifyResolver(
            client_id=spotify_client_id,
            client_secret=spotify_client_secret,
            max_playlist_items=max_playlist_songs,
        )

    async def close(self) -> None:
        await self.spotify.close()

    def _base_ydl_opts(
        self,
        *,
        flat: bool = False,
        noplaylist: bool = True,
        playlist_end: int | None = None,
        for_download: bool = False,
        outtmpl: str | None = None,
        format_override: str | None = None,
        merge_mp4: bool = False,
    ) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": False,
            "noprogress": True,
            "ignoreerrors": True,
            "noplaylist": noplaylist,
            "socket_timeout": 20,
            "retries": 3,
            "remote_components": ["ejs:github"],
        }
        if self.ffmpeg_path:
            opts["ffmpeg_location"] = self.ffmpeg_path
        if flat:
            opts["extract_flat"] = "in_playlist"
        if playlist_end is not None:
            opts["playlistend"] = playlist_end
        if for_download:
            max_b = self.max_bytes
            opts["format"] = format_override or (
                f"bestaudio[ext=m4a][filesize<{max_b}]/"
                f"bestaudio[ext=mp3][filesize<{max_b}]/"
                f"bestaudio[ext=m4a]/"
                f"bestaudio[ext=mp3]/"
                f"bestaudio[acodec^=mp4a]/"
                f"bestaudio[filesize<{max_b}]/"
                f"bestaudio/best[filesize<{max_b}]"
            )
            if merge_mp4:
                opts["merge_output_format"] = "mp4"
            if outtmpl:
                opts["outtmpl"] = outtmpl
        else:
            opts["skip_download"] = True

        if self.youtube_cookies_file and not flat:
            opts["cookiefile"] = self.youtube_cookies_file
        else:
            opts["extractor_args"] = {"youtube": {"player_client": ["visionos", "web", "android"]}}
        return opts

    def _run_ydl(self, target: str, opts: dict[str, Any], *, download: bool) -> dict[str, Any] | None:
        err_logger = _YtdlpErrorLogger()
        oversize_aborted = False
        run_opts = dict(opts)
        enforce_max_bytes = bool(run_opts.pop("_enforce_max_bytes", False))
        run_opts["logger"] = err_logger
        if download and enforce_max_bytes:
            limit_bytes = self.max_bytes

            def _size_guard(status: dict[str, Any]) -> None:
                nonlocal oversize_aborted
                if status.get("status") != "downloading":
                    return
                total = status.get("total_bytes") or 0
                downloaded = status.get("downloaded_bytes") or 0
                if (total and int(total) > limit_bytes) or int(downloaded) > limit_bytes:
                    oversize_aborted = True
                    raise yt_dlp.utils.DownloadCancelled()

            run_opts["progress_hooks"] = [_size_guard]

        with yt_dlp.YoutubeDL(run_opts) as ydl:
            info = ydl.extract_info(target, download=download)
            if info is not None and download:
                info["_downloaded_filename"] = ydl.prepare_filename(info)

        if oversize_aborted:
            raise MusicDownloadError(
                f"Размер файла превышает лимит Telegram ({self.max_upload_mb} МБ)."
            )

        if info is None and run_opts.get("cookiefile"):
            joined = " | ".join(err_logger.errors)
            if "Requested format is not available" in joined or "Sign in to confirm" in joined:
                logger.info("Retrying %s with visionos fallback without cookiefile.", target)
                fallback_opts = {k: v for k, v in run_opts.items() if k != "cookiefile"}
                fallback_opts["extractor_args"] = {"youtube": {"player_client": ["visionos", "web", "android"]}}
                with yt_dlp.YoutubeDL(fallback_opts) as ydl_fb:
                    info = ydl_fb.extract_info(target, download=download)
                    if info is not None and download:
                        info["_downloaded_filename"] = ydl_fb.prepare_filename(info)
                if oversize_aborted:
                    raise MusicDownloadError(
                        f"Размер файла превышает лимит Telegram ({self.max_upload_mb} МБ)."
                    )

        if info is None and err_logger.errors:
            joined = " | ".join(err_logger.errors)
            if "Sign in to confirm" in joined or "not a bot" in joined:
                raise MusicDownloadError(
                    "YouTube отклонил запрос (нужны свежие cookies для YouTube в YTDLP_COOKIES_FILE / cookies.txt)."
                )
        return info

    def _entry_to_candidate(self, entry: dict[str, Any], *, source: str = "youtube") -> SongCandidate | None:
        title = (entry.get("title") or "").strip()
        if not title or title.lower() in _SKIPPED_TITLES:
            return None
        if entry.get("live_status") == "is_live" or entry.get("is_live"):
            return None
        url = _entry_to_watch_url(entry)
        if not url:
            return None
        duration = entry.get("duration")
        duration_int = int(duration) if isinstance(duration, (int, float)) and duration > 0 else None
        artist = _clean_artist_name(entry.get("artist") or entry.get("channel") or entry.get("uploader"))
        return SongCandidate(
            title=title,
            url=url,
            artist=artist,
            duration=duration_int,
            thumbnail=_pick_thumbnail_url(entry),
            source=source,
            source_url=url,
        )

    async def search_tracks(self, query: str, *, limit: int = 5) -> list[SongCandidate]:
        """Search YouTube for tracks matching a text query."""
        cleaned = query.strip()
        if not cleaned:
            raise MusicDownloadError("Введите название песни для поиска.")

        opts = self._base_ydl_opts(flat=True, noplaylist=False, playlist_end=limit)
        try:
            info = await asyncio.to_thread(self._run_ydl, f"ytsearch{limit}:{cleaned}", opts, download=False)
        except MusicDownloadError:
            raise
        except Exception as exc:
            raise MusicDownloadError(f"Ошибка при поиске трека: {exc}") from exc

        entries = [e for e in ((info or {}).get("entries") or []) if isinstance(e, dict)]
        candidates = [c for e in entries if (c := self._entry_to_candidate(e, source="search")) is not None]
        if not candidates:
            raise MusicDownloadError("Ничего не найдено по этому запросу. Попробуйте уточнить название.")
        return candidates[:limit]

    async def _extract_single_youtube_info(self, url: str) -> tuple[dict[str, Any], SongCandidate]:
        opts = self._base_ydl_opts(flat=False, noplaylist=True)
        try:
            info = await asyncio.to_thread(self._run_ydl, url, opts, download=False)
        except MusicDownloadError:
            raise
        except Exception as exc:
            raise MusicDownloadError(f"Не удалось получить данные с YouTube: {exc}") from exc

        if info and "entries" in info:
            entries = [e for e in (info.get("entries") or []) if isinstance(e, dict)]
            info = entries[0] if entries else None
        if not info:
            raise MusicDownloadError("Видео на YouTube недоступно или удалено.")

        candidate = self._entry_to_candidate(info, source="youtube")
        if candidate is None:
            raise MusicDownloadError("Прямые трансляции и удалённые видео не поддерживаются.")
        return info, candidate

    async def resolve_youtube_url(self, url: str) -> SongCollection:
        """Resolve a single YouTube video or playlist URL into SongCandidate entries."""
        cleaned = url.strip()
        if is_youtube_playlist_url(cleaned):
            limit = self.max_playlist_songs
            opts = self._base_ydl_opts(flat=True, noplaylist=False, playlist_end=limit)
            try:
                info = await asyncio.to_thread(self._run_ydl, cleaned, opts, download=False)
            except MusicDownloadError:
                raise
            except Exception as exc:
                raise MusicDownloadError(f"Не удалось открыть плейлист YouTube: {exc}") from exc

            raw_entries = [e for e in ((info or {}).get("entries") or []) if isinstance(e, dict)]
            songs = [c for e in raw_entries if (c := self._entry_to_candidate(e, source="youtube")) is not None]
            if not songs:
                raise MusicDownloadError("В этом плейлисте YouTube нет доступных треков.")
            total = int((info or {}).get("playlist_count") or len(raw_entries))
            return SongCollection(
                songs=songs[:limit],
                playlist_title=((info or {}).get("title") or "Плейлист YouTube").strip(),
                playlist_url=cleaned,
                truncated_count=max(0, total - len(songs[:limit])),
                source="youtube",
            )

        _, candidate = await self._extract_single_youtube_info(cleaned)
        return SongCollection(songs=[candidate], source="youtube")

    def _build_video_options(self, info: dict[str, Any]) -> tuple[list[VideoQualityOption], int | None]:
        formats = [f for f in (info.get("formats") or []) if isinstance(f, dict) and f.get("url")]
        duration = info.get("duration")
        dur_int = int(duration) if isinstance(duration, (int, float)) and duration > 0 else None

        audio_formats: list[tuple[dict[str, Any], int | None, bool, float]] = []
        for fmt in formats:
            if fmt.get("vcodec") != "none" or fmt.get("acodec") in (None, "none"):
                continue
            proto = (fmt.get("protocol") or "").lower()
            is_hls = "m3u8" in proto
            is_m4a = fmt.get("ext") == "m4a" or str(fmt.get("acodec") or "").startswith("mp4a")
            est = _estimate_format_bytes(fmt, dur_int)
            abr = float(fmt.get("abr") or fmt.get("tbr") or 0.0)
            audio_formats.append((fmt, est, is_m4a and not is_hls, abr))

        audio_formats.sort(key=lambda item: (item[2], item[3]), reverse=True)
        best_audio_bytes = next(
            (est for _, est, is_pref, _ in audio_formats if is_pref and (est is None or est <= self.max_bytes)),
            None,
        )
        if best_audio_bytes is None:
            best_audio_bytes = next(
                (est for _, est, _, _ in audio_formats if est is None or est <= self.max_bytes),
                None,
            )

        best_by_key: dict[tuple[int, bool], tuple[float, VideoQualityOption]] = {}
        for fmt in formats:
            vcodec = str(fmt.get("vcodec") or "")
            if not vcodec or vcodec == "none":
                continue
            proto = (fmt.get("protocol") or "").lower()
            if "m3u8" in proto:
                continue
            res = _quality_resolution(fmt)
            if res is None or res > _MAX_VIDEO_HEIGHT:
                continue
            ext = (fmt.get("ext") or "").lower()
            acodec = str(fmt.get("acodec") or "")
            is_muxed = acodec not in {"", "none"}
            is_avc = vcodec.startswith("avc1")
            if is_muxed:
                if ext != "mp4":
                    continue
                v_bytes = _estimate_format_bytes(fmt, dur_int)
                if v_bytes is not None and v_bytes > self.max_bytes:
                    continue
                fmt_id = str(fmt.get("format_id") or "")
                if not fmt_id:
                    continue
                rank = (2.0 if is_avc else 0.5) + float(fmt.get("tbr") or 0.0) / 10000.0
                cand = VideoQualityOption(height=res, format_spec=fmt_id, estimated_bytes=v_bytes)
                key = (res, is_avc)
                if key not in best_by_key or rank > best_by_key[key][0]:
                    best_by_key[key] = (rank, cand)
                continue

            if not self.ffmpeg_path or not audio_formats or not is_avc or ext != "mp4":
                continue
            v_bytes = _estimate_format_bytes(fmt, dur_int)
            v_id = str(fmt.get("format_id") or "")
            if not v_id:
                continue

            chosen_audio: tuple[str, int | None] | None = None
            for a_fmt, a_est, is_pref_audio, _ in audio_formats:
                a_id = str(a_fmt.get("format_id") or "")
                if not a_id or not is_pref_audio:
                    continue
                if v_bytes is not None and a_est is not None:
                    if v_bytes + a_est <= self.max_bytes:
                        chosen_audio = (a_id, v_bytes + a_est)
                        break
                else:
                    chosen_audio = (a_id, None)
                    break

            if chosen_audio is None:
                continue
            a_id, combined = chosen_audio
            rank = 3.0 + float(fmt.get("fps") or 0) / 100.0 + float(fmt.get("tbr") or 0.0) / 10000.0
            cand = VideoQualityOption(height=res, format_spec=f"{v_id}+{a_id}", estimated_bytes=combined)
            key = (res, True)
            if key not in best_by_key or rank > best_by_key[key][0]:
                best_by_key[key] = (rank, cand)

        avc_per_height: dict[int, VideoQualityOption] = {}
        fallback_per_height: dict[int, VideoQualityOption] = {}
        for (res, is_avc), (_, opt) in best_by_key.items():
            target_map = avc_per_height if is_avc else fallback_per_height
            if res not in target_map or (opt.estimated_bytes or 0) > (target_map[res].estimated_bytes or 0):
                target_map[res] = opt

        selected_map = avc_per_height or fallback_per_height
        options = [selected_map[h] for h in sorted(selected_map.keys(), reverse=True)]
        if not options and not any(
            (_estimate_format_bytes(f, dur_int) or 0) > self.max_bytes
            for f in formats
            if f.get("vcodec") not in (None, "none")
        ):
            default_spec = (
                f"bestvideo[ext=mp4][vcodec^=avc1][height<=720]+bestaudio[ext=m4a]/best[ext=mp4][vcodec^=avc1]/best[ext=mp4]"
                if self.ffmpeg_path
                else "best[ext=mp4][vcodec^=avc1]/best[ext=mp4]"
            )
            options = [VideoQualityOption(height=720, format_spec=default_spec, estimated_bytes=None)]
        return options[:3], best_audio_bytes

    async def inspect_youtube_options(self, url: str) -> YouTubeMediaInfo:
        """Fetch YouTube metadata and downloadable video/audio options fitting Telegram limits."""
        cleaned = url.strip()
        if is_youtube_playlist_url(cleaned):
            raise MusicDownloadError("Для скачивания видео укажите ссылку на конкретный ролик, а не плейлист.")

        info, candidate = await self._extract_single_youtube_info(cleaned)
        video_options, audio_bytes = self._build_video_options(info)
        return YouTubeMediaInfo(
            title=candidate.title,
            url=candidate.url,
            artist=candidate.artist,
            duration=candidate.duration,
            thumbnail=candidate.thumbnail,
            audio_candidate=candidate,
            audio_bytes=audio_bytes,
            video_options=video_options,
        )

    async def resolve_spotify_url(self, url_or_uri: str) -> SongCollection:
        """Resolve a Spotify track, album, playlist, or artist URL/URI into SongCandidates."""
        try:
            collection = await self.spotify.resolve(url_or_uri, max_items=self.max_playlist_songs)
        except SpotifyError as exc:
            raise MusicDownloadError(str(exc)) from exc
        except Exception as exc:
            raise MusicDownloadError(f"Не удалось загрузить данные со Spotify: {exc}") from exc

        songs = [
            SongCandidate(
                title=track.title,
                url="",
                artist=track.artist,
                duration=track.duration,
                thumbnail=track.thumbnail,
                source="spotify",
                source_url=track.spotify_url,
            )
            for track in collection.tracks
        ]
        return SongCollection(
            songs=songs,
            playlist_title=collection.title,
            playlist_url=collection.url,
            truncated_count=collection.truncated_count,
            source="spotify",
        )

    async def _match_spotify_candidate(self, candidate: SongCandidate) -> SongCandidate:
        query = f"{candidate.artist} - {candidate.title}" if candidate.artist else candidate.title
        opts = self._base_ydl_opts(flat=True, noplaylist=False, playlist_end=5)
        info = await asyncio.to_thread(self._run_ydl, f"ytsearch5:{query}", opts, download=False)
        entries = [e for e in ((info or {}).get("entries") or []) if isinstance(e, dict)]
        if not entries:
            raise MusicDownloadError(f"Не удалось найти на YouTube трек: {query}")

        best = max(
            entries,
            key=lambda item: score_spotify_candidate(
                item,
                target_title=candidate.title,
                target_duration=candidate.duration,
            ),
        )
        matched_url = _entry_to_watch_url(best)
        if not matched_url:
            raise MusicDownloadError(f"Не удалось подобрать аудиопоток для трека: {query}")

        best_dur = best.get("duration")
        duration = candidate.duration or (
            int(best_dur) if isinstance(best_dur, (int, float)) and best_dur > 0 else None
        )
        return SongCandidate(
            title=candidate.title,
            url=matched_url,
            artist=candidate.artist or _clean_artist_name(best.get("channel") or best.get("uploader")),
            duration=duration,
            thumbnail=candidate.thumbnail or _pick_thumbnail_url(best),
            source="spotify",
            source_url=candidate.source_url or matched_url,
        )

    async def _ensure_telegram_audio(self, downloaded: Path, tmp_dir: Path) -> Path:
        ext = downloaded.suffix.lower()
        if ext in _SUPPORTED_TELEGRAM_AUDIO_EXTS:
            return downloaded

        if not self.ffmpeg_path:
            raise MusicDownloadError(
                f"Формат аудио ({ext or 'unknown'}) требует FFmpeg для конвертации в M4A/MP3."
            )

        converted = tmp_dir / f"{downloaded.stem}.m4a"
        cmd = [
            self.ffmpeg_path,
            "-y",
            "-i",
            str(downloaded),
            "-vn",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
            str(converted),
        ]

        def _convert() -> None:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode != 0 or not converted.is_file() or converted.stat().st_size == 0:
                raise MusicDownloadError("Не удалось конвертировать аудио для Telegram.")

        await asyncio.to_thread(_convert)
        downloaded.unlink(missing_ok=True)
        return converted

    async def _download_thumbnail(
        self,
        thumb_url: str | None,
        tmp_dir: Path,
        *,
        youtube_id: str | None = None,
    ) -> Path | None:
        candidates: list[str] = []
        if thumb_url and thumb_url.startswith("http"):
            candidates.append(thumb_url)
        if youtube_id:
            hq_url = f"https://i.ytimg.com/vi/{youtube_id}/hqdefault.jpg"
            if hq_url not in candidates:
                candidates.append(hq_url)
        if not candidates:
            return None

        timeout = aiohttp.ClientTimeout(total=8)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            for url in candidates:
                try:
                    async with session.get(url) as resp:
                        if resp.status != 200:
                            continue
                        ctype = (resp.headers.get("Content-Type") or "").lower()
                        if "webp" in ctype or not any(kind in ctype for kind in ("jpeg", "jpg", "png")):
                            continue
                        data = await resp.read()
                except Exception:
                    continue

                if data and len(data) <= _MAX_THUMBNAIL_BYTES:
                    ext = ".png" if "png" in ctype else ".jpg"
                    thumb_path = tmp_dir / f"cover{ext}"
                    thumb_path.write_bytes(data)
                    return thumb_path
        return None

    def _locate_downloaded_file(self, tmp_dir: Path, info: dict[str, Any], *, preferred_name: str | None = None) -> Path:
        if preferred_name and (tmp_dir / preferred_name).is_file():
            return tmp_dir / preferred_name
        raw_path_str = info.get("_downloaded_filename") or ""
        if raw_path_str and Path(raw_path_str).is_file():
            return Path(raw_path_str)
        files = [
            p
            for p in tmp_dir.iterdir()
            if p.is_file() and not p.name.endswith(".part") and not p.name.endswith(".ytdl")
        ]
        if not files:
            raise MusicDownloadError("Файл не сохранился после загрузки.")
        return max(files, key=lambda p: p.stat().st_size)

    def _validate_size(self, file_path: Path, kind_label: str) -> None:
        file_size = file_path.stat().st_size
        if file_size == 0:
            raise MusicDownloadError(f"Загруженный файл ({kind_label}) оказался пустым.")
        if file_size > self.max_bytes:
            raise MusicDownloadError(
                f"Размер {kind_label} ({file_size / (1024 * 1024):.1f} МБ) превышает лимит Telegram ({self.max_upload_mb} МБ)."
            )

    async def download_song(self, candidate: SongCandidate) -> DownloadedAudio:
        """Download an audio track into a temporary directory ready for Telegram answer_audio."""
        async with self._semaphore:
            target = candidate
            if not target.url:
                target = await self._match_spotify_candidate(target)

            tmp_dir = Path(tempfile.mkdtemp(prefix="tg_music_"))
            try:
                outtmpl = str(tmp_dir / "track.%(ext)s")
                opts = self._base_ydl_opts(flat=False, noplaylist=True, for_download=True, outtmpl=outtmpl)
                opts["_enforce_max_bytes"] = True

                info = await asyncio.to_thread(self._run_ydl, target.url, opts, download=True)
                if not info:
                    raise MusicDownloadError("Не удалось скачать аудио с YouTube.")

                declared_size = info.get("filesize") or info.get("filesize_approx") or 0
                if declared_size and int(declared_size) > int(self.max_bytes * 1.25):
                    raise MusicDownloadError(
                        f"Трек слишком большой для отправки в Telegram (лимит {self.max_upload_mb} МБ)."
                    )

                downloaded_path = self._locate_downloaded_file(tmp_dir, info)
                audio_path = await self._ensure_telegram_audio(downloaded_path, tmp_dir)
                self._validate_size(audio_path, "аудио")

                info_dur = info.get("duration")
                duration = target.duration or (
                    int(info_dur) if isinstance(info_dur, (int, float)) and info_dur > 0 else None
                )
                title = (
                    target.title
                    if target.source == "spotify"
                    else (info.get("track") or info.get("title") or target.title).strip()
                )
                artist = (
                    target.artist
                    if target.source == "spotify"
                    else _clean_artist_name(
                        info.get("artist") or info.get("channel") or info.get("uploader") or target.artist
                    )
                )
                thumb_url = target.thumbnail or _pick_thumbnail_url(info)
                thumb_path = await self._download_thumbnail(thumb_url, tmp_dir, youtube_id=info.get("id"))

                return DownloadedAudio(
                    audio_path=audio_path,
                    title=title,
                    artist=artist,
                    duration=duration,
                    thumbnail_path=thumb_path,
                    source_url=target.source_url or target.url,
                    temp_dir=tmp_dir,
                )
            except MusicDownloadError:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise
            except Exception as exc:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise MusicDownloadError(f"Ошибка при скачивании трека: {exc}") from exc

    async def download_video(
        self,
        url: str,
        *,
        format_spec: str | None = None,
        media_info: YouTubeMediaInfo | None = None,
    ) -> DownloadedVideo:
        """Download a YouTube video as Telegram-ready MP4 under the upload limit."""
        async with self._semaphore:
            cleaned_url = url.strip()
            fallback_spec = (
                f"bestvideo[ext=mp4][vcodec^=avc1][height<=720][filesize<{self.max_bytes}]+bestaudio[ext=m4a]/"
                f"bestvideo[ext=mp4][vcodec^=avc1][height<=480]+bestaudio[ext=m4a]/"
                f"best[ext=mp4][vcodec^=avc1][filesize<{self.max_bytes}]/best[ext=mp4][vcodec^=avc1]/best[ext=mp4]"
                if self.ffmpeg_path
                else f"best[ext=mp4][vcodec^=avc1][filesize<{self.max_bytes}]/best[ext=mp4][vcodec^=avc1]/best[ext=mp4]"
            )
            fmt_selector = f"{format_spec}/{fallback_spec}" if format_spec else fallback_spec

            tmp_dir = Path(tempfile.mkdtemp(prefix="tg_ytvid_"))
            try:
                outtmpl = str(tmp_dir / "video.%(ext)s")
                opts = self._base_ydl_opts(
                    flat=False,
                    noplaylist=True,
                    for_download=True,
                    outtmpl=outtmpl,
                    format_override=fmt_selector,
                    merge_mp4=bool(self.ffmpeg_path),
                )
                opts["_enforce_max_bytes"] = True

                info = await asyncio.to_thread(self._run_ydl, cleaned_url, opts, download=True)
                if not info:
                    raise MusicDownloadError("Не удалось скачать видео с YouTube.")

                video_path = self._locate_downloaded_file(tmp_dir, info, preferred_name="video.mp4")
                if video_path.suffix.lower() != ".mp4" and self.ffmpeg_path:
                    converted = tmp_dir / "video.mp4"
                    proc = await asyncio.to_thread(
                        subprocess.run,
                        [
                            self.ffmpeg_path,
                            "-y",
                            "-i",
                            str(video_path),
                            "-c",
                            "copy",
                            "-movflags",
                            "+faststart",
                            str(converted),
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    if proc.returncode == 0 and converted.is_file() and converted.stat().st_size > 0:
                        video_path.unlink(missing_ok=True)
                        video_path = converted

                self._validate_size(video_path, "видео")

                req_fmts = info.get("requested_formats") or []
                primary_v = next((f for f in req_fmts if f.get("vcodec") not in (None, "none")), info)
                width = primary_v.get("width") or info.get("width")
                height = primary_v.get("height") or info.get("height")
                duration = (media_info.duration if media_info else None) or info.get("duration")
                duration_int = int(duration) if isinstance(duration, (int, float)) and duration > 0 else None
                title = ((media_info.title if media_info else None) or info.get("title") or "YouTube Video").strip()
                artist = (media_info.artist if media_info else None) or _clean_artist_name(
                    info.get("channel") or info.get("uploader")
                )
                thumb_url = (media_info.thumbnail if media_info else None) or _pick_thumbnail_url(info)
                thumb_path = await self._download_thumbnail(thumb_url, tmp_dir, youtube_id=info.get("id"))

                return DownloadedVideo(
                    video_path=video_path,
                    title=title,
                    artist=artist,
                    duration=duration_int,
                    width=int(width) if isinstance(width, (int, float)) and width > 0 else None,
                    height=int(height) if isinstance(height, (int, float)) and height > 0 else None,
                    thumbnail_path=thumb_path,
                    source_url=(media_info.url if media_info else None) or info.get("webpage_url") or cleaned_url,
                    temp_dir=tmp_dir,
                )
            except MusicDownloadError:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise
            except Exception as exc:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise MusicDownloadError(f"Ошибка при скачивании видео: {exc}") from exc
