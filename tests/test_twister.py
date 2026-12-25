from __future__ import annotations

import asyncio
from pathlib import Path
import random
import time

from aiogram.exceptions import TelegramForbiddenError
import pytest

from src.config import BotConfig, load_config
from src.handlers import build_caption
from src.music import DownloadedAudio, DownloadedVideo
from src.music_handlers import build_audio_caption, build_video_caption
from src.promo import append_ad_to_caption, build_ad_block
from src.tiktok import DownloadedTikTok, MediaKind
from src.twister import (
    ArmenianTwisterGenerator,
    TwisterGenerator,
    TwisterService,
    format_interval_label,
    parse_twister_mode,
)


def test_twister_generator_armenian_hebrew_and_mix() -> None:
    gen = TwisterGenerator(rng=random.Random(42))

    arm_samples = [gen.generate("arm") for _ in range(20)]
    assert any(t.is_generated for t in arm_samples)
    assert any(not t.is_generated for t in arm_samples)
    for twister in arm_samples:
        assert twister.language == "arm"
        assert any("\u0530" <= ch <= "\u058f" for ch in twister.armenian)
        assert twister.pronunciation.strip()
        assert twister.translation.strip()
        assert twister.focus_sound.strip()

    heb_samples = [gen.generate("heb") for _ in range(20)]
    assert any(t.is_generated for t in heb_samples)
    assert any(not t.is_generated for t in heb_samples)
    for twister in heb_samples:
        assert twister.language == "heb"
        assert any("\u0590" <= ch <= "\u05ff" for ch in twister.text)
        assert twister.pronunciation.strip()
        assert twister.translation.strip()

    mix_samples = [gen.generate("mix") for _ in range(20)]
    langs = {t.language for t in mix_samples}
    assert langs == {"arm", "heb"}

    assert parse_twister_mode("arm") == "arm"
    assert parse_twister_mode("иврит") == "heb"
    assert parse_twister_mode("jew") == "heb"
    assert parse_twister_mode("оба") == "mix"
    assert parse_twister_mode("unknown") is None


def test_musor_drop_ad_appears_in_all_captions_and_respects_config(tmp_path: Path) -> None:
    cfg = BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=4,
        max_upload_mb=49,
        twister_state_file=str(tmp_path / "state.json"),
    )
    ad = build_ad_block(cfg)
    assert ad is not None and "Мусор Дроп" in ad

    tt = DownloadedTikTok(kind=MediaKind.VIDEO, url="https://tiktok.com/x", title="A" * 500, author="@user")
    tt_cap = build_caption(tt, config=cfg)
    assert tt_cap is not None and "Мусор Дроп" in tt_cap and len(tt_cap) <= 1024

    aud = DownloadedAudio(audio_path=tmp_path / "a.m4a", title="Song", artist="Band", source_url="https://open.spotify.com/track/1")
    aud_cap = build_audio_caption(aud, source="spotify", show_captions=True, config=cfg)
    assert aud_cap is not None and "Spotify" in aud_cap and "Мусор Дроп" in aud_cap

    vid = DownloadedVideo(video_path=tmp_path / "v.mp4", title="Clip", artist="Creator", source_url="https://youtu.be/1")
    vid_cap = build_video_caption(vid, show_captions=True, config=cfg)
    assert vid_cap is not None and "Creator" in vid_cap and "Мусор Дроп" in vid_cap

    cfg_no_meta = BotConfig(
        telegram_token="123:test",
        show_captions=False,
        max_concurrent_downloads=4,
        max_upload_mb=49,
        twister_state_file=str(tmp_path / "state2.json"),
    )
    assert "Мусор Дроп" in (build_caption(tt, config=cfg_no_meta) or "")
    assert "Мусор Дроп" in (build_audio_caption(aud, source="youtube", show_captions=False, config=cfg_no_meta) or "")
    assert "Мусор Дроп" in (build_video_caption(vid, show_captions=False, config=cfg_no_meta) or "")

    cfg_disabled = BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=4,
        max_upload_mb=49,
        twister_state_file=str(tmp_path / "state3.json"),
        ad_enabled=False,
    )
    assert build_ad_block(cfg_disabled) is None
    assert append_ad_to_caption("Hello", cfg_disabled) == "Hello"


class _FakeBot:
    def __init__(self, *, forbidden_ids: set[int] | None = None) -> None:
        self.sent: list[tuple[int, str]] = []
        self.forbidden_ids = forbidden_ids or set()

    async def send_message(self, chat_id: int, text: str, **kwargs: object) -> None:
        if chat_id in self.forbidden_ids:
            raise TelegramForbiddenError(method="sendMessage", message="Forbidden: bot was blocked by the user")  # type: ignore[arg-type]
        self.sent.append((chat_id, text))


@pytest.mark.asyncio
async def test_twister_service_persistence_broadcast_and_scheduler(tmp_path: Path) -> None:
    state_file = tmp_path / "twister_state.json"
    cfg = BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=4,
        max_upload_mb=49,
        twister_interval_hours=4.0,
        twister_chat_ids=(-100999,),
        twister_state_file=str(state_file),
    )

    service = TwisterService(config=cfg, generator=ArmenianTwisterGenerator(rng=random.Random(7)))
    assert service.subscribe(111) is True
    assert service.subscribe(111) is False
    assert service.subscribe(222) is True
    service.set_chat_mode(111, "arm")
    service.set_chat_mode(-100999, "heb")
    assert service.target_chats() == [-100999, 111, 222]

    # Choice menu & keyboard contain both Armenian and Hebrew options
    choice_text = service.build_choice_text(111)
    assert "Армянские" in choice_text and "Еврейские" in choice_text and "Мусор Дроп" in choice_text
    kb = service.build_keyboard(111)
    callbacks = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert callbacks == ["skoro:gen:arm", "skoro:gen:heb", "skoro:gen:mix", "skoro:lang", "skoro:toggle"]

    # Reload from persisted JSON file
    reloaded = TwisterService(config=cfg, generator=ArmenianTwisterGenerator(rng=random.Random(7)))
    assert reloaded.target_chats() == [-100999, 111, 222]
    assert reloaded.get_chat_mode(111) == "arm"
    assert reloaded.get_chat_mode(-100999) == "heb"
    assert reloaded.cycle_chat_mode(111) == "heb"
    assert reloaded.set_chat_mode(111, "arm") == "arm"

    bot = _FakeBot(forbidden_ids={222})
    sent_count = await reloaded.broadcast_once(bot, scheduled=True)  # type: ignore[arg-type]
    assert sent_count == 2  # -100999 and 111; 222 auto-unsubscribed
    assert reloaded.target_chats() == [-100999, 111]
    sent_map = dict(bot.sent)
    assert "Еврейская скороговорка" in sent_map[-100999]
    assert "Армянская скороговорка" in sent_map[111]
    assert all("Мусор Дроп" in body for _, body in bot.sent)

    # Simulate overdue 4-hour interval so scheduler triggers once and stops cleanly
    reloaded._last_sent_ts = time.time() - (4.1 * 3600)
    reloaded._save_state()

    stop_event = asyncio.Event()
    bot2 = _FakeBot()

    async def stop_soon() -> None:
        await asyncio.sleep(0.05)
        stop_event.set()

    await asyncio.gather(
        reloaded.run_scheduler(bot2, stop_event),  # type: ignore[arg-type]
        stop_soon(),
    )
    assert len(bot2.sent) == 2


def test_load_config_twister_and_ad_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("TWISTER_INTERVAL_HOURS", "4")
    monkeypatch.setenv("TWISTER_AUTO_SUBSCRIBE", "false")
    monkeypatch.setenv("TWISTER_CHAT_IDS", "1001, -100200300")
    monkeypatch.setenv("TWISTER_STATE_FILE", str(tmp_path / "custom_state.json"))
    monkeypatch.setenv("AD_ENABLED", "true")
    monkeypatch.setenv("AD_TEXT", "Мусор Дроп топ!")
    monkeypatch.setenv("AD_URL", "https://example.com")

    cfg = load_config(env_path=env_file, require_token=True)
    assert cfg.twister_interval_hours == 4.0
    assert cfg.twister_auto_subscribe is False
    assert cfg.twister_chat_ids == (1001, -100200300)
    assert cfg.twister_state_file == str(tmp_path / "custom_state.json")
    assert "перейти" in (build_ad_block(cfg) or "")
    assert format_interval_label(4.0) == "4ч"
    assert format_interval_label(0.5) == "30м"
