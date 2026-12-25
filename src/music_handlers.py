from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
import html
import logging
import re
import secrets
import time
from typing import Awaitable, Callable, Generic, TypeVar

from aiogram import F, Router
from aiogram.enums import ChatAction, ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramEntityTooLarge, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .config import BotConfig
from .music import (
    DownloadedAudio,
    DownloadedVideo,
    MusicDownloadError,
    MusicDownloader,
    SongCandidate,
    SongCollection,
    YouTubeMediaInfo,
    extract_youtube_urls,
    format_duration,
    is_youtube_music_url,
    is_youtube_playlist_url,
    is_youtube_shorts_url,
)
from .promo import append_ad_to_caption
from .spotify import extract_spotify_inputs

logger = logging.getLogger(__name__)

_INVALID_FILENAME_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_MAX_QUERY_LENGTH = 200
_MAX_BUTTON_TEXT = 54

T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class SearchSelectionEntry:
    query: str
    candidates: list[SongCandidate]
    user_id: int | None
    created_at: float


@dataclass(frozen=True, slots=True)
class YouTubeSelectionEntry:
    media_info: YouTubeMediaInfo
    user_id: int | None
    created_at: float


class BoundedTTLCache(Generic[T]):
    """Bounded FIFO+TTL callback token cache."""

    def __init__(self, *, max_items: int = 512, ttl_seconds: float = 3600.0) -> None:
        self._items: OrderedDict[str, T] = OrderedDict()
        self._max_items = max_items
        self._ttl_seconds = ttl_seconds

    def _prune_expired(self, now: float) -> None:
        expired = [k for k, entry in self._items.items() if now - entry.created_at > self._ttl_seconds]  # type: ignore[attr-defined]
        for key in expired:
            self._items.pop(key, None)

    def put_entry(self, entry: T) -> str:
        now = time.monotonic()
        self._prune_expired(now)
        while len(self._items) >= self._max_items:
            self._items.popitem(last=False)
        token = secrets.token_hex(6)
        self._items[token] = entry
        return token

    def get(self, token: str) -> T | None:
        now = time.monotonic()
        self._prune_expired(now)
        return self._items.get(token)

    def pop(self, token: str) -> T | None:
        now = time.monotonic()
        self._prune_expired(now)
        return self._items.pop(token, None)


class SearchSelectionCache(BoundedTTLCache[SearchSelectionEntry]):
    """Bounded TTL cache storing song search results for inline button selection."""

    def put(self, query: str, candidates: list[SongCandidate], *, user_id: int | None = None) -> str:
        return self.put_entry(
            SearchSelectionEntry(
                query=query,
                candidates=candidates,
                user_id=user_id,
                created_at=time.monotonic(),
            )
        )


def build_audio_filename(title: str, artist: str | None, ext: str) -> str:
    """Construct a clean, filesystem-safe Telegram upload filename."""
    raw_base = f"{artist} - {title}" if artist else title
    cleaned = _INVALID_FILENAME_CHARS_RE.sub(" ", raw_base).strip(" .")
    if not cleaned:
        cleaned = "media"
    cleaned = re.sub(r"\s+", " ", cleaned)[:120].strip()
    suffix = ext if ext.startswith(".") else f".{ext}"
    return f"{cleaned}{suffix}"


def _trim_button_label(text: str, limit: int = _MAX_BUTTON_TEXT) -> str:
    if len(text) <= limit:
        return text
    return f"{text[: limit - 1].rstrip()}…"


def build_search_keyboard(token: str, candidates: list[SongCandidate]) -> InlineKeyboardMarkup:
    """Create inline selection buttons for song search results."""
    rows: list[list[InlineKeyboardButton]] = []
    for idx, song in enumerate(candidates):
        btn_text = _trim_button_label(f"{idx + 1}. {song.display_label}")
        rows.append([InlineKeyboardButton(text=btn_text, callback_data=f"msel:{token}:{idx}")])
    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"msel:{token}:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_youtube_choice_keyboard(
    token: str,
    media_info: YouTubeMediaInfo,
    *,
    max_bytes: int,
) -> InlineKeyboardMarkup:
    """Create inline format choice buttons (video qualities + audio) for a YouTube link."""
    rows: list[list[InlineKeyboardButton]] = []
    for idx, opt in enumerate(media_info.video_options):
        rows.append([InlineKeyboardButton(text=opt.button_label, callback_data=f"ytv:{token}:{idx}")])

    if media_info.audio_bytes is None or media_info.audio_bytes <= max_bytes:
        if media_info.audio_bytes and media_info.audio_bytes > 0:
            mb = media_info.audio_bytes / (1024 * 1024)
            aud_label = f"🎵 Аудио (M4A, ~{mb:.1f} МБ)"
        else:
            aud_label = "🎵 Аудио (M4A)"
        rows.append([InlineKeyboardButton(text=aud_label, callback_data=f"ytv:{token}:aud")])

    rows.append([InlineKeyboardButton(text="❌ Отмена", callback_data=f"ytv:{token}:cancel")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_audio_caption(
    downloaded: DownloadedAudio,
    *,
    source: str,
    show_captions: bool,
    config: BotConfig | None = None,
) -> str | None:
    base: str | None = None
    if show_captions and downloaded.source_url:
        label = "Spotify" if source == "spotify" else "YouTube"
        safe_url = html.escape(downloaded.source_url, quote=True)
        base = f'🎵 <a href="{safe_url}">{label}</a>'
    if config is not None:
        return append_ad_to_caption(base, config)
    return base


def build_video_caption(
    downloaded: DownloadedVideo,
    *,
    show_captions: bool,
    config: BotConfig | None = None,
) -> str | None:
    base: str | None = None
    if show_captions:
        parts: list[str] = []
        if downloaded.artist:
            parts.append(f"👤 <b>{html.escape(downloaded.artist)}</b>")
        if downloaded.title:
            short_title = downloaded.title if len(downloaded.title) <= 220 else downloaded.title[:217] + "..."
            parts.append(html.escape(short_title))
        if parts:
            base = "\n".join(parts)[:1024]
    if config is not None:
        return append_ad_to_caption(base, config)
    return base


async def _safe_edit_status(status_msg: Message, text: str, reply_markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await status_msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=reply_markup)
    except TelegramBadRequest:
        pass


async def _safe_delete_message(msg: Message) -> None:
    try:
        await msg.delete()
    except TelegramBadRequest:
        pass


async def _send_with_retry(sender: Callable[[], Awaitable[None]]) -> None:
    try:
        await sender()
    except TelegramRetryAfter as exc:
        await asyncio.sleep(exc.retry_after)
        await sender()


async def _send_downloaded_audio(
    message: Message,
    downloaded: DownloadedAudio,
    *,
    source: str,
    config: BotConfig,
) -> None:
    await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_VOICE)
    filename = build_audio_filename(downloaded.title, downloaded.artist, downloaded.audio_path.suffix)
    audio_file = FSInputFile(downloaded.audio_path, filename=filename)
    thumb_file = FSInputFile(downloaded.thumbnail_path) if downloaded.thumbnail_path else None
    caption = build_audio_caption(
        downloaded,
        source=source,
        show_captions=config.show_captions,
        config=config,
    )

    await _send_with_retry(
        lambda: message.answer_audio(
            audio=audio_file,
            caption=caption,
            parse_mode=ParseMode.HTML if caption else None,
            duration=downloaded.duration,
            performer=downloaded.artist,
            title=downloaded.title,
            thumbnail=thumb_file,
        )
    )


async def _send_downloaded_video(
    message: Message,
    downloaded: DownloadedVideo,
    *,
    config: BotConfig,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    await message.bot.send_chat_action(message.chat.id, ChatAction.UPLOAD_VIDEO)
    filename = build_audio_filename(downloaded.title, downloaded.artist, downloaded.video_path.suffix)
    video_file = FSInputFile(downloaded.video_path, filename=filename)
    thumb_file = FSInputFile(downloaded.thumbnail_path) if downloaded.thumbnail_path else None
    caption = build_video_caption(
        downloaded,
        show_captions=config.show_captions,
        config=config,
    )

    await _send_with_retry(
        lambda: message.answer_video(
            video=video_file,
            caption=caption,
            parse_mode=ParseMode.HTML if caption else None,
            duration=downloaded.duration,
            width=downloaded.width,
            height=downloaded.height,
            thumbnail=thumb_file,
            supports_streaming=True,
            reply_markup=reply_markup,
        )
    )


async def _download_and_send_single_audio(
    reply_target: Message,
    status_msg: Message,
    candidate: SongCandidate,
    *,
    music_downloader: MusicDownloader,
    config: BotConfig,
) -> None:
    """Download one candidate audio track, send it to Telegram, and clean up the status message."""
    await _safe_edit_status(
        status_msg,
        f"⏬ Скачиваю: <b>{html.escape(candidate.display_label)}</b>...",
    )
    downloaded: DownloadedAudio | None = None
    try:
        downloaded = await music_downloader.download_song(candidate)
        await _send_downloaded_audio(
            reply_target,
            downloaded,
            source=candidate.source,
            config=config,
        )
        await _safe_delete_message(status_msg)
    except TelegramEntityTooLarge:
        await _safe_edit_status(
            status_msg,
            f"Аудиофайл оказался больше лимита Telegram ({config.max_upload_mb} МБ).",
        )
    except MusicDownloadError as exc:
        await _safe_edit_status(status_msg, html.escape(str(exc)))
    except Exception:
        logger.exception("Unexpected error downloading/sending song")
        await _safe_edit_status(status_msg, "Произошла ошибка при скачивании или отправке трека.")
    finally:
        if downloaded is not None:
            downloaded.cleanup()


async def _download_and_send_video(
    reply_target: Message,
    status_msg: Message,
    media_info: YouTubeMediaInfo,
    *,
    format_spec: str | None,
    music_downloader: MusicDownloader,
    youtube_cache: BoundedTTLCache[YouTubeSelectionEntry],
    config: BotConfig,
    attach_audio_button: bool,
) -> None:
    await _safe_edit_status(
        status_msg,
        f"⏬ Скачиваю видео: <b>{html.escape(media_info.title)}</b>...",
    )
    downloaded: DownloadedVideo | None = None
    try:
        downloaded = await music_downloader.download_video(
            media_info.url,
            format_spec=format_spec,
            media_info=media_info,
        )
        reply_markup: InlineKeyboardMarkup | None = None
        if attach_audio_button and (
            media_info.audio_bytes is None or media_info.audio_bytes <= music_downloader.max_bytes
        ):
            aud_tok = youtube_cache.put_entry(
                YouTubeSelectionEntry(media_info=media_info, user_id=None, created_at=time.monotonic())
            )
            reply_markup = InlineKeyboardMarkup(
                inline_keyboard=[[InlineKeyboardButton(text="🎵 Скачать звук", callback_data=f"ytva:{aud_tok}")]]
            )

        await _send_downloaded_video(
            reply_target,
            downloaded,
            config=config,
            reply_markup=reply_markup,
        )
        await _safe_delete_message(status_msg)
    except TelegramEntityTooLarge:
        await _safe_edit_status(
            status_msg,
            f"Видео оказалось больше лимита Telegram ({config.max_upload_mb} МБ). Попробуйте качество ниже или аудио.",
        )
    except MusicDownloadError as exc:
        await _safe_edit_status(status_msg, html.escape(str(exc)))
    except Exception:
        logger.exception("Unexpected error downloading/sending YouTube video")
        await _safe_edit_status(status_msg, "Произошла ошибка при скачивании или отправке видео.")
    finally:
        if downloaded is not None:
            downloaded.cleanup()


async def _deliver_youtube_video_direct(
    message: Message,
    url: str,
    *,
    music_downloader: MusicDownloader,
    youtube_cache: BoundedTTLCache[YouTubeSelectionEntry],
    config: BotConfig,
) -> None:
    status_msg = await message.answer("⏳ Проверяю видео на YouTube...", parse_mode=ParseMode.HTML)
    try:
        media_info = await music_downloader.inspect_youtube_options(url)
    except MusicDownloadError as exc:
        await _safe_edit_status(status_msg, html.escape(str(exc)))
        return
    except Exception:
        logger.exception("Unexpected error inspecting YouTube URL %s", url)
        await _safe_edit_status(status_msg, "Произошла ошибка при проверке ссылки YouTube.")
        return

    if not media_info.video_options:
        user_id = message.from_user.id if message.from_user else None
        tok = youtube_cache.put_entry(
            YouTubeSelectionEntry(media_info=media_info, user_id=user_id, created_at=time.monotonic())
        )
        kb = build_youtube_choice_keyboard(tok, media_info, max_bytes=music_downloader.max_bytes)
        await _safe_edit_status(
            status_msg,
            f"🎬 <b>{html.escape(media_info.title)}</b>\n"
            f"Видео превышает лимит Telegram ({config.max_upload_mb} МБ), но вы можете скачать аудио:",
            reply_markup=kb,
        )
        return

    await _download_and_send_video(
        message,
        status_msg,
        media_info,
        format_spec=media_info.video_options[0].format_spec,
        music_downloader=music_downloader,
        youtube_cache=youtube_cache,
        config=config,
        attach_audio_button=True,
    )


async def _prompt_youtube_choice(
    message: Message,
    url: str,
    *,
    music_downloader: MusicDownloader,
    youtube_cache: BoundedTTLCache[YouTubeSelectionEntry],
    config: BotConfig,
) -> None:
    status_msg = await message.answer("⏳ Получаю информацию с YouTube...", parse_mode=ParseMode.HTML)
    try:
        media_info = await music_downloader.inspect_youtube_options(url)
    except MusicDownloadError as exc:
        await _safe_edit_status(status_msg, html.escape(str(exc)))
        return
    except Exception:
        logger.exception("Unexpected error inspecting YouTube URL %s", url)
        await _safe_edit_status(status_msg, "Произошла ошибка при загрузке информации с YouTube.")
        return

    user_id = message.from_user.id if message.from_user else None
    token = youtube_cache.put_entry(
        YouTubeSelectionEntry(media_info=media_info, user_id=user_id, created_at=time.monotonic())
    )
    meta_parts: list[str] = []
    if media_info.artist:
        meta_parts.append(html.escape(media_info.artist))
    if media_info.duration:
        meta_parts.append(format_duration(media_info.duration))
    meta_line = f"\n<i>{' • '.join(meta_parts)}</i>" if meta_parts else ""

    if media_info.video_options:
        hint = "Выберите, что скачать (видео или аудио):"
    else:
        hint = f"Видео превышает лимит Telegram ({config.max_upload_mb} МБ), доступно аудио:"

    kb = build_youtube_choice_keyboard(token, media_info, max_bytes=music_downloader.max_bytes)
    await _safe_edit_status(
        status_msg,
        f"📺 <b>{html.escape(media_info.title)}</b>{meta_line}\n\n{hint}",
        reply_markup=kb,
    )


async def _deliver_collection(
    message: Message,
    *,
    label: str,
    resolver: Callable[[], Awaitable[SongCollection]],
    music_downloader: MusicDownloader,
    config: BotConfig,
) -> None:
    status_msg = await message.answer(f"🎵 Получаю информацию ({html.escape(label)})...", parse_mode=ParseMode.HTML)
    try:
        collection = await resolver()
    except MusicDownloadError as exc:
        await _safe_edit_status(status_msg, f"Не удалось загрузить ({html.escape(label)}): {html.escape(str(exc))}")
        return
    except Exception:
        logger.exception("Unexpected error resolving %s music collection", label)
        await _safe_edit_status(status_msg, f"Произошла ошибка при загрузке из {html.escape(label)}.")
        return

    total = len(collection.songs)
    if total == 1:
        await _download_and_send_single_audio(
            message,
            status_msg,
            collection.songs[0],
            music_downloader=music_downloader,
            config=config,
        )
        return

    header_title = html.escape(collection.playlist_title or label)
    note = ""
    if collection.truncated_count > 0:
        note = f"\n<i>(будут скачаны первые {total} из {total + collection.truncated_count} треков)</i>"
    await _safe_edit_status(status_msg, f"🎶 <b>{header_title}</b>{note}\nНачинаю загрузку {total} треков...")

    sent = 0
    failed = 0
    for idx, song in enumerate(collection.songs, start=1):
        await _safe_edit_status(
            status_msg,
            f"🎶 <b>{header_title}</b>{note}\n⏬ {idx}/{total}: <b>{html.escape(song.title)}</b>...",
        )
        downloaded = None
        try:
            downloaded = await music_downloader.download_song(song)
            await _send_downloaded_audio(
                message,
                downloaded,
                source=collection.source,
                config=config,
            )
            sent += 1
        except (MusicDownloadError, TelegramEntityTooLarge, TelegramBadRequest) as exc:
            failed += 1
            logger.warning("Skipping track %r (%s): %s", song.title, song.source_url, exc)
        except Exception:
            failed += 1
            logger.exception("Unexpected error downloading playlist track %r", song.title)
        finally:
            if downloaded is not None:
                downloaded.cleanup()

    if sent == 0:
        await _safe_edit_status(status_msg, f"Не удалось скачать ни одного трека из подборки <b>{header_title}</b>.")
    elif failed == 0:
        await _safe_delete_message(status_msg)
    else:
        await _safe_edit_status(
            status_msg,
            f"✅ <b>{header_title}</b>: отправлено {sent} из {total} треков (не удалось скачать: {failed}).",
        )


async def handle_music_links(
    message: Message,
    raw_text: str,
    *,
    music_downloader: MusicDownloader,
    config: BotConfig,
    youtube_cache: BoundedTTLCache[YouTubeSelectionEntry] | None = None,
    prefer_youtube_audio: bool = False,
) -> bool:
    """Process Spotify and YouTube links in raw_text. Return True if at least one link was handled."""
    spotify_inputs = extract_spotify_inputs(raw_text)
    youtube_urls = extract_youtube_urls(raw_text)
    if not spotify_inputs and not youtube_urls:
        return False

    for target in spotify_inputs:
        await _deliver_collection(
            message,
            label="Spotify",
            resolver=lambda u=target: music_downloader.resolve_spotify_url(u),
            music_downloader=music_downloader,
            config=config,
        )

    for url in youtube_urls:
        if prefer_youtube_audio or is_youtube_music_url(url) or is_youtube_playlist_url(url):
            await _deliver_collection(
                message,
                label="YouTube",
                resolver=lambda u=url: music_downloader.resolve_youtube_url(u),
                music_downloader=music_downloader,
                config=config,
            )
        elif youtube_cache is not None and is_youtube_shorts_url(url):
            await _deliver_youtube_video_direct(
                message,
                url,
                music_downloader=music_downloader,
                youtube_cache=youtube_cache,
                config=config,
            )
        elif youtube_cache is not None:
            await _prompt_youtube_choice(
                message,
                url,
                music_downloader=music_downloader,
                youtube_cache=youtube_cache,
                config=config,
            )
        else:
            await _deliver_collection(
                message,
                label="YouTube",
                resolver=lambda u=url: music_downloader.resolve_youtube_url(u),
                music_downloader=music_downloader,
                config=config,
            )

    return True


async def handle_music_search(
    message: Message,
    query: str,
    *,
    music_downloader: MusicDownloader,
    search_cache: SearchSelectionCache,
) -> None:
    """Search tracks by title and send inline keyboard choices to the user."""
    cleaned = query.strip()
    if not cleaned:
        await message.answer(
            "Напиши название песни после команды, например:\n<code>/song Rick Astley - Never Gonna Give You Up</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    if len(cleaned) > _MAX_QUERY_LENGTH:
        await message.answer(f"Запрос слишком длинный (максимум {_MAX_QUERY_LENGTH} символов).")
        return

    await message.bot.send_chat_action(message.chat.id, ChatAction.TYPING)
    status_msg = await message.answer(f"🔎 Ищу: <b>{html.escape(cleaned)}</b>...", parse_mode=ParseMode.HTML)

    try:
        candidates = await music_downloader.search_tracks(cleaned, limit=5)
    except MusicDownloadError as exc:
        await _safe_edit_status(status_msg, html.escape(str(exc)))
        return
    except Exception:
        logger.exception("Unexpected error during song search for %r", cleaned)
        await _safe_edit_status(status_msg, "Произошла ошибка во время поиска песни.")
        return

    user_id = message.from_user.id if message.from_user else None
    token = search_cache.put(cleaned, candidates, user_id=user_id)
    lines = [f"🎵 Результаты по запросу <b>{html.escape(cleaned)}</b>:"]
    for idx, song in enumerate(candidates, start=1):
        lines.append(f"{idx}. {html.escape(song.display_label)}")
    lines.append("\nВыберите нужный трек кнопкой ниже:")

    keyboard = build_search_keyboard(token, candidates)
    await _safe_edit_status(status_msg, "\n".join(lines), reply_markup=keyboard)


async def _extract_owned_callback_action(
    callback: CallbackQuery,
    cache: BoundedTTLCache[T],
    *,
    expired_text: str,
) -> tuple[str, T, str] | None:
    parts = (callback.data or "").split(":", 2)
    if len(parts) != 3:
        await callback.answer("Некорректные данные кнопки.", show_alert=True)
        return None
    _, token, action = parts
    entry = cache.get(token)
    if entry is None:
        await callback.answer(expired_text, show_alert=True)
        return None
    owner_id = getattr(entry, "user_id", None)
    if owner_id and callback.from_user and callback.from_user.id != owner_id:
        await callback.answer("Это меню вызвал другой пользователь.", show_alert=True)
        return None
    if action == "cancel":
        cache.pop(token)
        await callback.answer("Отменено")
        if callback.message:
            await _safe_delete_message(callback.message)
        return None
    return token, entry, action


def register_music_handlers(
    router: Router,
    *,
    music_downloader: MusicDownloader,
    config: BotConfig,
) -> tuple[SearchSelectionCache, BoundedTTLCache[YouTubeSelectionEntry]]:
    """Attach /song, /video, and inline selection callbacks onto router."""
    search_cache = SearchSelectionCache()
    youtube_cache: BoundedTTLCache[YouTubeSelectionEntry] = BoundedTTLCache()

    @router.message(Command("song", "music", "search", "audio"))
    async def cmd_song(message: Message, command: CommandObject) -> None:
        query = (command.args or "").strip()
        if query and (extract_spotify_inputs(query) or extract_youtube_urls(query)):
            await handle_music_links(
                message,
                query,
                music_downloader=music_downloader,
                config=config,
                youtube_cache=youtube_cache,
                prefer_youtube_audio=True,
            )
            return
        await handle_music_search(
            message,
            query,
            music_downloader=music_downloader,
            search_cache=search_cache,
        )

    @router.message(Command("video", "yt", "vid"))
    async def cmd_video(message: Message, command: CommandObject) -> None:
        args = (command.args or "").strip()
        yt_urls = extract_youtube_urls(args)
        if not yt_urls:
            await message.answer(
                "Отправь ссылку на видео YouTube после команды, например:\n"
                "<code>/video https://youtu.be/dQw4w9WgXcQ</code>",
                parse_mode=ParseMode.HTML,
            )
            return
        for url in yt_urls[:2]:
            await _deliver_youtube_video_direct(
                message,
                url,
                music_downloader=music_downloader,
                youtube_cache=youtube_cache,
                config=config,
            )

    @router.callback_query(F.data.startswith("msel:"))
    async def handle_search_callback(callback: CallbackQuery) -> None:
        resolved = await _extract_owned_callback_action(
            callback,
            search_cache,
            expired_text="Результаты поиска устарели, отправьте запрос заново.",
        )
        if resolved is None:
            return
        token, entry, action = resolved

        try:
            index = int(action)
        except ValueError:
            await callback.answer("Некорректный выбор трека.", show_alert=True)
            return

        if not (0 <= index < len(entry.candidates)):
            await callback.answer("Трек не найден в списке.", show_alert=True)
            return

        search_cache.pop(token)
        selected = entry.candidates[index]
        await callback.answer("Скачиваю трек...")

        if callback.message is None:
            return

        await _download_and_send_single_audio(
            callback.message,
            callback.message,
            selected,
            music_downloader=music_downloader,
            config=config,
        )

    @router.callback_query(F.data.startswith("ytv:"))
    async def handle_youtube_choice_callback(callback: CallbackQuery) -> None:
        resolved = await _extract_owned_callback_action(
            callback,
            youtube_cache,
            expired_text="Кнопки устарели — отправьте ссылку YouTube ещё раз.",
        )
        if resolved is None:
            return
        token, entry, action = resolved

        if callback.message is None:
            return

        if action == "aud":
            youtube_cache.pop(token)
            await callback.answer("Скачиваю аудио...")
            await _download_and_send_single_audio(
                callback.message,
                callback.message,
                entry.media_info.audio_candidate,
                music_downloader=music_downloader,
                config=config,
            )
            return

        try:
            idx = int(action)
        except ValueError:
            await callback.answer("Некорректный выбор качества.", show_alert=True)
            return

        if not (0 <= idx < len(entry.media_info.video_options)):
            await callback.answer("Выбранный формат недоступен.", show_alert=True)
            return

        youtube_cache.pop(token)
        option = entry.media_info.video_options[idx]
        await callback.answer(f"Скачиваю {option.height}p...")
        await _download_and_send_video(
            callback.message,
            callback.message,
            entry.media_info,
            format_spec=option.format_spec,
            music_downloader=music_downloader,
            youtube_cache=youtube_cache,
            config=config,
            attach_audio_button=True,
        )

    @router.callback_query(F.data.startswith("ytva:"))
    async def handle_youtube_video_audio_callback(callback: CallbackQuery) -> None:
        if not callback.data or callback.message is None:
            return
        token = callback.data.split(":", 1)[1]
        entry = youtube_cache.get(token)
        if entry is None:
            await callback.answer("Кнопка устарела — отправьте ссылку заново.", show_alert=True)
            return

        youtube_cache.pop(token)
        await callback.answer("Скачиваю звук...")
        status_msg = await callback.message.answer(
            f"⏬ Скачиваю аудио: <b>{html.escape(entry.media_info.title)}</b>...",
            parse_mode=ParseMode.HTML,
        )
        await _download_and_send_single_audio(
            callback.message,
            status_msg,
            entry.media_info.audio_candidate,
            music_downloader=music_downloader,
            config=config,
        )

    return search_cache, youtube_cache
