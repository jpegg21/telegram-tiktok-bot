from __future__ import annotations

import asyncio
import importlib
import logging
from pathlib import Path
import site
import subprocess
import sys


def _bootstrap_container_packages() -> None:
    """Ensure dependencies are importable even if hosting panel pip/python paths differ."""
    try:
        import aiogram  # noqa: F401
        import yt_dlp  # noqa: F401
        return
    except ModuleNotFoundError:
        pass

    base = Path(__file__).resolve().parent
    candidates: list[Path] = [base / ".packages"]
    user_site = site.getusersitepackages()
    if user_site:
        candidates.append(Path(user_site))
    for root in (base, base.parent, Path("/home/container")):
        for rel in (".local/lib", ".venv/lib", "venv/lib"):
            lib_dir = root / rel
            if lib_dir.is_dir():
                candidates.extend(lib_dir.glob("python*/site-packages"))

    for path in candidates:
        if path.is_dir() and str(path) not in sys.path:
            site.addsitedir(str(path))

    importlib.invalidate_caches()
    try:
        import aiogram  # noqa: F401
        import yt_dlp  # noqa: F401
        return
    except ModuleNotFoundError:
        pass

    req_file = base / "requirements.txt"
    if not req_file.is_file():
        return

    print(f"[Bootstrap] Пакеты не найдены для {sys.executable}. Устанавливаю из {req_file}...")
    install_attempts = [
        [sys.executable, "-m", "pip", "install", "--no-cache-dir", "-r", str(req_file)],
        [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--user", "-r", str(req_file)],
        [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--target", str(base / ".packages"), "-r", str(req_file)],
    ]
    for cmd in install_attempts:
        try:
            subprocess.check_call(cmd)
            if "--user" in cmd and user_site:
                site.addsitedir(user_site)
            if "--target" in cmd:
                site.addsitedir(str(base / ".packages"))
            importlib.invalidate_caches()
            import aiogram  # noqa: F401
            import yt_dlp  # noqa: F401
            return
        except Exception:
            continue


_bootstrap_container_packages()

from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramUnauthorizedError
from aiogram.types import BotCommand

from src.anekdot import JewishAnecdoteGenerator
from src.cards import CardService
from src.config import load_config
from src.handlers import create_router
from src.instagram import InstagramDownloader
from src.suggestions import SuggestionService
from src.music import MusicDownloader
from src.skazka import ZavetSkazkaGenerator
from src.soviet_anekdot import SovietAnecdoteGenerator
from src.tiktok import TikTokDownloader
from src.twister import TwisterService


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%H:%M:%S",
    )


async def main() -> None:
    setup_logging()
    log = logging.getLogger("bot")
    try:
        config = load_config(require_token=True)
    except Exception as exc:
        log.error("%s", exc)
        sys.exit(1)

    bot = Bot(token=config.telegram_token)
    dp = Dispatcher()
    downloader = TikTokDownloader(
        max_upload_mb=config.max_upload_mb,
        max_concurrent_downloads=config.max_concurrent_downloads,
        cookies_file=config.cookies_file,
    )
    instagram_downloader = InstagramDownloader(
        max_upload_mb=config.max_upload_mb,
        max_concurrent_downloads=config.max_concurrent_downloads,
        cookies_file=config.instagram_cookies_file,
        ffmpeg_path=config.ffmpeg_path,
    )
    music_downloader = MusicDownloader(
        max_upload_mb=config.max_upload_mb,
        max_concurrent_downloads=config.max_concurrent_downloads,
        max_playlist_songs=config.max_playlist_songs,
        ffmpeg_path=config.ffmpeg_path,
        youtube_cookies_file=config.youtube_cookies_file,
        spotify_client_id=config.spotify_client_id,
        spotify_client_secret=config.spotify_client_secret,
    )
    twister_service = TwisterService(config=config)
    card_service = CardService(config=config)
    suggestion_service = SuggestionService(config=config, card_service=card_service)
    anekdot_generator = JewishAnecdoteGenerator()
    skazka_generator = ZavetSkazkaGenerator()
    soviet_generator = SovietAnecdoteGenerator()
    dp.include_router(
        create_router(
            downloader=downloader,
            instagram_downloader=instagram_downloader,
            music_downloader=music_downloader,
            twister_service=twister_service,
            card_service=card_service,
            suggestion_service=suggestion_service,
            anekdot_generator=anekdot_generator,
            skazka_generator=skazka_generator,
            soviet_generator=soviet_generator,
            config=config,
        )
    )

    stop_event = asyncio.Event()
    scheduler_task: asyncio.Task[None] | None = None
    try:
        await bot.set_my_commands(
            [
                BotCommand(command="start", description="Запустить бота"),
                BotCommand(command="video", description="Скачать видео с YouTube по ссылке"),
                BotCommand(command="song", description="Найти или скачать песню"),
                BotCommand(command="drop", description="Крутить карточку HOI4 / Аниме (все 8 паков)"),
                BotCommand(command="tfr", description="Карточка The Fire Rises"),
                BotCommand(command="eaw", description="Карточка Equestria at War"),
                BotCommand(command="redflood", description="Карточка Red Flood"),
                BotCommand(command="kaiserredux", description="Карточка Kaiserredux"),
                BotCommand(command="anime", description="Карточка Аниме-девочек и Ларпа"),
                BotCommand(command="youtubers", description="Карточка RU Хой-ютуберов и мемов"),
                BotCommand(command="cards", description="Моя коллекция карточек"),
                BotCommand(command="suggest", description="Предложка: кинуть мем или идею"),
                BotCommand(command="community", description="Карточки игроков из предложки"),
                BotCommand(command="skoro", description="Скороговорки (армянские / еврейские)"),
                BotCommand(command="anekdot", description="Генератор еврейских анекдотов"),
                BotCommand(command="soviet", description="Советские политические анекдоты"),
                BotCommand(command="skazka", description="Генератор русских заветных сказок"),
                BotCommand(command="help", description="Как пользоваться ботом"),
            ]
        )
        me = await bot.get_me()
        log.info(
            "Telegram-бот запущен: @%s (ID: %s) | FFmpeg: %s | Скороговорки: каждые %gч | Карт HOI4: %d",
            me.username,
            me.id,
            config.ffmpeg_path or "none",
            config.twister_interval_hours,
            len(card_service.scan_cards()),
        )
        scheduler_task = asyncio.create_task(twister_service.run_scheduler(bot, stop_event))
        await dp.start_polling(bot)
    except TelegramUnauthorizedError:
        log.error("Неверный TELEGRAM_BOT_TOKEN! Проверьте токен от @BotFather в файле .env.")
        sys.exit(1)
    finally:
        stop_event.set()
        if scheduler_task is not None:
            try:
                await scheduler_task
            except Exception:
                log.exception("Twister scheduler stopped with an error")
        await downloader.close()
        await instagram_downloader.close()
        await music_downloader.close()
        await bot.session.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
