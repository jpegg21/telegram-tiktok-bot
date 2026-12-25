from __future__ import annotations

import html
import logging
import shutil
import time
from typing import TYPE_CHECKING
import uuid

from aiogram import F, Router
from aiogram.enums import ChatAction, ChatType, ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)
from aiogram.utils.chat_action import ChatActionSender

from .anekdot import JewishAnecdoteGenerator, register_anekdot_handlers
from .cards import CardService, register_card_handlers
from .instagram import (
    InstagramDownloader,
    InstagramDownloadError,
    extract_instagram_urls,
)
from .music import MusicDownloader, has_any_url
from .music_handlers import (
    BoundedTTLCache,
    SearchSelectionCache,
    YouTubeSelectionEntry,
    handle_music_links,
    handle_music_search,
    register_music_handlers,
)
from .promo import append_ad_to_caption, build_ad_block
from .skazka import ZavetSkazkaGenerator, register_skazka_handlers
from .soviet_anekdot import SovietAnecdoteGenerator, register_soviet_handlers
from .suggestions import SuggestionService, register_suggest_handlers
from .tiktok import DownloadedTikTok, MediaKind, TikTokDownloadError, TikTokDownloader, extract_tiktok_urls
from .twister import TwisterService, format_interval_label, register_twister_handlers

if TYPE_CHECKING:
    from .config import BotConfig

logger = logging.getLogger(__name__)


class AudioLinkCache:
    """Bounded TTL cache mapping short callback tokens to TikTok/Instagram audio URLs."""

    def __init__(self, *, ttl_seconds: float = 3600.0, max_items: int = 500) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_items = max_items
        self._items: dict[str, tuple[str, str, float]] = {}
        self._sources: dict[str, str] = {}

    def put(self, audio_url: str, title: str, *, source: str = "tiktok") -> str:
        now = time.monotonic()
        self._prune(now)
        token = uuid.uuid4().hex[:12]
        self._items[token] = (audio_url, title, now + self.ttl_seconds)
        self._sources[token] = source
        return token

    def get(self, token: str) -> tuple[str, str] | None:
        now = time.monotonic()
        item = self._items.get(token)
        if item is None:
            return None
        audio_url, title, expires_at = item
        if now > expires_at:
            self._items.pop(token, None)
            self._sources.pop(token, None)
            return None
        return audio_url, title

    def get_source(self, token: str) -> str:
        return self._sources.get(token, "tiktok")

    def _prune(self, now: float) -> None:
        expired = [k for k, (_, _, exp) in self._items.items() if now > exp]
        for k in expired:
            self._items.pop(k, None)
            self._sources.pop(k, None)
        while len(self._items) >= self.max_items:
            oldest = next(iter(self._items))
            self._items.pop(oldest, None)
            self._sources.pop(oldest, None)


def build_caption(item: DownloadedTikTok, *, config: BotConfig | None = None) -> str | None:
    base: str | None = None
    if config is None or config.show_captions:
        parts: list[str] = []
        if item.author:
            parts.append(f"👤 <b>@{html.escape(item.author.lstrip('@'))}</b>")
        if item.title:
            short_title = item.title if len(item.title) <= 220 else item.title[:217] + "..."
            parts.append(html.escape(short_title))
        if parts:
            base = "\n".join(parts)[:1024]
    if config is not None:
        return append_ad_to_caption(base, config)
    return base


def create_router(
    *,
    downloader: TikTokDownloader,
    config: BotConfig,
    music_downloader: MusicDownloader | None = None,
    twister_service: TwisterService | None = None,
    card_service: CardService | None = None,
    suggestion_service: SuggestionService | None = None,
    anekdot_generator: JewishAnecdoteGenerator | None = None,
    skazka_generator: ZavetSkazkaGenerator | None = None,
    soviet_generator: SovietAnecdoteGenerator | None = None,
    instagram_downloader: InstagramDownloader | None = None,
) -> Router:
    router = Router(name="tiktok")
    audio_cache = AudioLinkCache()
    search_cache: SearchSelectionCache | None = None
    youtube_cache: BoundedTTLCache[YouTubeSelectionEntry] | None = None

    @router.message(CommandStart())
    async def cmd_start(message: Message) -> None:
        if twister_service is not None and config.twister_auto_subscribe:
            twister_service.subscribe(message.chat.id)
        interval_str = format_interval_label(config.twister_interval_hours)
        name = html.escape(message.from_user.full_name) if message.from_user else "друг"
        await message.answer(
            f"Привет, <b>{name}</b>! 👋\n\n"
            "Вот что я умею:\n"
            "• <b>TikTok и Instagram Reels</b> — отправь ссылку на ролик или слайд-шоу (<code>vm.tiktok.com</code>, "
            "<code>tiktok.com</code>, <code>instagram.com/reel/...</code>), и я скачаю <b>без водяного знака</b>.\n"
            "• <b>YouTube / Shorts</b> — отправь ссылку и выбери <b>видео</b> (MP4) или <b>аудио</b>, "
            "либо сразу используй <code>/video ссылка</code> и <code>/song ссылка</code>.\n"
            "• <b>Spotify и YouTube Music</b> — отправь ссылку на трек, альбом или плейлист.\n"
            "• <b>Поиск песен</b> — напиши название трека в чат или используй "
            "<code>/song Название трека</code>.\n"
            "• <b>Карточки HOI4 и Аниме (TNO / TFR / Ванила / Ютуберы / EaW / Red Flood / KX / Аниме)</b> — "
            "<code>/drop</code> (случайная карта или выбор пака кнопками), а также <code>/tno</code>, "
            "<code>/tfr</code>, <code>/hoi4</code>, <code>/youtubers</code>, <code>/eaw</code>, <code>/redflood</code>, "
            "<code>/kaiserredux</code>, <code>/anime</code>, <code>/community</code> и <code>/cards</code> (коллекция).\n"
            "• <b>Предложка</b> — <code>/suggest</code> (можно кинуть одну или сразу несколько картинок альбомом/подряд или идею; админам — <code>/review</code>).\n"
            f"• <b>Скороговорки (🇦🇲 армянские и 🇮🇱 еврейские)</b> — команда <code>/skoro</code> даёт выбрать язык "
            f"(или сразу <code>/arm</code>, <code>/heb</code>), а автоотправка каждые <b>{interval_str}</b> "
            "управляется через <code>/skoro_on</code> / <code>/skoro_off</code>.\n"
            "• <b>Еврейские анекдоты</b> — <code>/anekdot</code> (генератор классических и свежих одесских шуток по темам).\n"
            "• <b>Советские политанекдоты</b> — <code>/soviet</code> (<code>/ussr</code>, <code>/radio</code> — Армянское радио, генсеки, пятилетки, кухня).\n"
            "• <b>Русские заветные сказки</b> — <code>/skazka</code> (генератор народных баек про солдата, барина, попа и чёрта).\n\n"
            "Бота также можно добавить в группу — он реагирует на ссылки и команды "
            "<code>/video</code>, <code>/song</code>, <code>/drop</code>, <code>/suggest</code>, <code>/anekdot</code>, <code>/soviet</code>, <code>/skazka</code>, <code>/cards</code>, <code>/skoro</code>.",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("help"))
    async def cmd_help(message: Message) -> None:
        interval_str = format_interval_label(config.twister_interval_hours)
        await message.answer(
            "<b>Как пользоваться ботом:</b>\n"
            "• <b>TikTok и Instagram:</b> отправьте ссылку на TikTok, фото-карусель или Instagram Reels / пост — "
            "получите видео <b>без вотермарки</b> (+ кнопку для скачивания звука).\n"
            "• <b>YouTube видео:</b> отправьте ссылку на ролик (<code>youtube.com</code> / <code>youtu.be</code>) "
            "и выберите качество видео или аудио кнопкой; ссылки на <b>Shorts</b> и команду <code>/video ссылка</code> "
            "сразу скачивают видео.\n"
            "• <b>YouTube Music / Spotify:</b> отправьте ссылку на трек, альбом, плейлист или исполнителя "
            f"(до {config.max_playlist_songs} треков за раз).\n"
            "• <b>Поиск песни по названию:</b> отправьте название текстом или командой "
            "<code>/song Исполнитель - Название</code> и выберите нужный вариант кнопкой.\n"
            "• <b>Карточки HOI4 и Аниме:</b> <code>/drop</code> (все паки или <code>/drop anime</code>), "
            "<code>/tno</code>, <code>/tfr</code>, <code>/hoi4</code>, <code>/youtubers</code>, <code>/eaw</code>, "
            "<code>/redflood</code>, <code>/kaiserredux</code> (<code>/kx</code>), <code>/anime</code>, <code>/community</code> "
            "(⚪ 45% • 🔵 28% • 🟣 16% • 🟡 8% • 🔴 3%), <code>/cards</code> — посмотреть коллекцию.\n"
            "• <b>Предложка:</b> <code>/suggest</code> — отправить мем, несколько картинок (альбомом или по очереди) или идею "
            "(одобренные картинки попадают в пак <code>/community</code>), <code>/review</code> — модерация для админов.\n"
            f"• <b>Скороговорки:</b> <code>/skoro</code> (выбор между армянскими и еврейскими), "
            f"<code>/arm</code>, <code>/heb</code>, <code>/skoro_on</code> / <code>/skoro_off</code> (рассылка каждые {interval_str}).\n"
            "• <b>Еврейские анекдоты:</b> <code>/anekdot</code> (<code>/anek</code>) — случайный или по теме (Одесса, семья, ребе, быт).\n"
            "• <b>Советские анекдоты:</b> <code>/soviet</code> (<code>/ussr</code>, <code>/radio</code>) — Армянское радио, генсеки, пятилетки, кухня.\n"
            "• <b>Заветные сказки:</b> <code>/skazka</code> (<code>/zavet</code>) — русские народные сказки про солдата, барина, попа и чёрта.\n\n"
            f"<i>Ограничение Telegram на отправку ботом: до {config.max_upload_mb} МБ.</i>",
            parse_mode=ParseMode.HTML,
        )

    if music_downloader is not None:
        search_cache, youtube_cache = register_music_handlers(
            router,
            music_downloader=music_downloader,
            config=config,
        )

    if twister_service is not None:
        register_twister_handlers(router, service=twister_service)

    if anekdot_generator is not None:
        register_anekdot_handlers(router, generator=anekdot_generator, config=config)

    if skazka_generator is not None:
        register_skazka_handlers(router, generator=skazka_generator, config=config)

    if soviet_generator is not None:
        register_soviet_handlers(router, generator=soviet_generator, config=config)

    if card_service is not None:
        register_card_handlers(router, service=card_service)

    if suggestion_service is not None:
        register_suggest_handlers(router, service=suggestion_service, config=config)

    async def _download_and_send_short_video(
        message: Message,
        *,
        url: str,
        loader: TikTokDownloader | InstagramDownloader,
        source_name: str,
        error_cls: type[Exception],
    ) -> None:
        status_msg = await message.reply("⏳ Скачиваю без водяного знака...")
        downloaded: DownloadedTikTok | None = None
        try:
            async with ChatActionSender(
                bot=message.bot,  # type: ignore[arg-type]
                chat_id=message.chat.id,
                action=ChatAction.UPLOAD_VIDEO,
            ):
                downloaded = await loader.download(url)

            caption = build_caption(downloaded, config=config)
            reply_markup: InlineKeyboardMarkup | None = None
            if downloaded.audio_url:
                tok = audio_cache.put(downloaded.audio_url, downloaded.title, source=source_name)
                reply_markup = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(text="🎵 Скачать звук", callback_data=f"aud:{tok}")]
                    ]
                )

            if downloaded.kind == MediaKind.PHOTOS and downloaded.photo_paths:
                for idx in range(0, len(downloaded.photo_paths), 10):
                    chunk = downloaded.photo_paths[idx : idx + 10]
                    media_group = [
                        InputMediaPhoto(
                            media=FSInputFile(p),
                            caption=caption if idx == 0 and i == 0 else None,
                            parse_mode=ParseMode.HTML if idx == 0 and i == 0 and caption else None,
                        )
                        for i, p in enumerate(chunk)
                    ]
                    await message.answer_media_group(media=media_group)
                if reply_markup is not None:
                    await message.answer("🎵 Звук из слайд-шоу:", reply_markup=reply_markup)
            elif downloaded.video_path is not None:
                await message.answer_video(
                    video=FSInputFile(downloaded.video_path),
                    caption=caption,
                    parse_mode=ParseMode.HTML if caption else None,
                    duration=downloaded.duration,
                    width=downloaded.width,
                    height=downloaded.height,
                    supports_streaming=True,
                    reply_markup=reply_markup,
                )
            else:
                raise error_cls("Файл видео не был создан.")

            try:
                await status_msg.delete()
            except Exception:
                pass

        except error_cls as exc:
            await status_msg.edit_text(f"❌ {exc}")
        except Exception as exc:
            logger.exception("Unexpected error processing %s URL %s", source_name, url)
            await status_msg.edit_text(f"❌ Не удалось отправить видео: {exc}")
        finally:
            if downloaded is not None:
                downloaded.cleanup()

    @router.message(F.text | F.caption)
    async def handle_message_with_links(message: Message) -> None:
        raw_text = message.text or message.caption or ""
        tt_urls = extract_tiktok_urls(raw_text)
        ig_urls = extract_instagram_urls(raw_text) if instagram_downloader is not None else []

        handled_music = False
        if music_downloader is not None:
            handled_music = await handle_music_links(
                message,
                raw_text,
                music_downloader=music_downloader,
                config=config,
                youtube_cache=youtube_cache,
            )

        if not tt_urls and not ig_urls and not handled_music:
            if message.chat.type == ChatType.PRIVATE and not raw_text.strip().startswith("/"):
                if music_downloader is not None and search_cache is not None and not has_any_url(raw_text):
                    await handle_music_search(
                        message,
                        raw_text,
                        music_downloader=music_downloader,
                        search_cache=search_cache,
                    )
                else:
                    await message.answer(
                        "Отправь ссылку на <b>TikTok</b>, <b>Instagram</b>, <b>Spotify</b> или <b>YouTube</b>, "
                        "либо просто напиши название песни (или <code>/song название</code>).",
                        parse_mode=ParseMode.HTML,
                    )
            return

        for url in tt_urls[:3]:
            await _download_and_send_short_video(
                message,
                url=url,
                loader=downloader,
                source_name="tiktok",
                error_cls=TikTokDownloadError,
            )

        if instagram_downloader is not None:
            for url in ig_urls[:3]:
                await _download_and_send_short_video(
                    message,
                    url=url,
                    loader=instagram_downloader,
                    source_name="instagram",
                    error_cls=InstagramDownloadError,
                )

    @router.callback_query(F.data.startswith("aud:"))
    async def handle_audio_callback(callback: CallbackQuery) -> None:
        if not callback.data or callback.message is None:
            return
        token = callback.data.split(":", 1)[1]
        cached = audio_cache.get(token)
        if cached is None:
            await callback.answer("Срок ссылки истёк — отправьте видео ещё раз.", show_alert=True)
            return

        audio_url, title = cached
        source_name = audio_cache.get_source(token)
        await callback.answer("Загружаю звук...")
        temp_dir = None
        try:
            if source_name == "instagram" and instagram_downloader is not None:
                temp_dir, audio_path = await instagram_downloader.download_audio(audio_url)
            else:
                temp_dir, audio_path = await downloader.download_audio(audio_url)
            safe_title = title[:64] if title else f"{source_name.title()} Audio"
            aud_caption = build_ad_block(config)
            await callback.message.answer_audio(
                audio=FSInputFile(audio_path, filename=f"{source_name}_audio{audio_path.suffix}"),
                caption=aud_caption,
                parse_mode=ParseMode.HTML if aud_caption else None,
                title=safe_title,
            )
        except Exception as exc:
            await callback.message.answer(f"❌ Не удалось скачать звук: {exc}")
        finally:
            if temp_dir is not None:
                shutil.rmtree(temp_dir, ignore_errors=True)

    return router
