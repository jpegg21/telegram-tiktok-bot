from __future__ import annotations

import json
from pathlib import Path
import random

import pytest

from src.cards import (
    CardError,
    CardService,
    build_collection_keyboard,
    build_roll_keyboard,
    format_collection_caption,
    format_roll_caption,
    infer_card_attributes,
    infer_rarity_and_title,
    parse_pack_arg,
)
from src.config import BASE_DIR, BotConfig, load_config


def test_infer_rarity_and_title_variants() -> None:
    assert infer_rarity_and_title(Path("common/pavel_batov.jpg")) == ("common", "Pavel Batov")
    assert infer_rarity_and_title(Path("легендарная/valery_sablin.png")) == ("legendary", "Valery Sablin")
    assert infer_rarity_and_title(Path("[mythic] Tabby_Clock.webp")) == ("mythic", "Tabby Clock")
    assert infer_rarity_and_title(Path("epic-Georgy_Zhukov.jpg")) == ("epic", "Georgy Zhukov")
    assert infer_rarity_and_title(Path("Custom_Card.png")) == ("common", "Custom Card")
    assert infer_card_attributes(Path("tfr/mythic/loji_ai.jpg")) == ("tfr", "mythic", "Loji Ai")
    assert infer_card_attributes(Path("vanilla/rare/winston_churchill.jpg")) == ("vanilla", "rare", "Winston Churchill")
    assert parse_pack_arg("tfr") == "tfr"
    assert parse_pack_arg("ванила") == "vanilla"
    assert parse_pack_arg("хойка") == "vanilla"
    assert parse_pack_arg("tno") == "tno"
    assert parse_pack_arg("все") == "all"
    assert parse_pack_arg("ютуберы") == "youtubers"
    assert parse_pack_arg("memes") == "youtubers"
    assert parse_pack_arg("eaw") == "eaw"
    assert parse_pack_arg("rf") == "redflood"
    assert parse_pack_arg("kx") == "kaiserredux"
    assert parse_pack_arg("кайзеррейх") == "kaiserredux"
    assert infer_card_attributes(Path("youtubers/mythic/katarhont.jpg")) == ("youtubers", "mythic", "Katarhont")
    assert infer_card_attributes(Path("eaw/mythic/daybreaker.jpg")) == ("eaw", "mythic", "Daybreaker")
    assert infer_card_attributes(Path("redflood/mythic/aleksei_gastev.jpg")) == ("redflood", "mythic", "Aleksei Gastev")
    assert infer_card_attributes(Path("kaiserredux/mythic/boris_savinkov.jpg")) == ("kaiserredux", "mythic", "Boris Savinkov")
    assert infer_card_attributes(Path("anime/mythic/kasane_teto.jpg")) == ("anime", "mythic", "Kasane Teto")
    assert parse_pack_arg("аниме") == "anime"
    assert parse_pack_arg("тето") == "anime"


def test_builtin_tno_tfr_vanilla_decks_present(tmp_path: Path) -> None:
    builtin_dir = BASE_DIR / "cards"
    cfg = BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=4,
        max_upload_mb=49,
        tno_cards_dir=str(builtin_dir),
        tno_state_file=str(tmp_path / "cards_state.json"),
    )
    service = CardService(config=cfg)
    cards = service.scan_cards()
    builtin_cards = [c for c in cards if c.pack not in ("community", "custom")]
    assert len(builtin_cards) == 117
    assert len(cards) >= 117
    assert len(service.scan_cards(pack="tno")) == 18
    assert len(service.scan_cards(pack="tfr")) == 20
    assert len(service.scan_cards(pack="vanilla")) == 15
    assert len(service.scan_cards(pack="youtubers")) == 34
    assert len(service.scan_cards(pack="eaw")) == 6
    assert len(service.scan_cards(pack="redflood")) == 6
    assert len(service.scan_cards(pack="kaiserredux")) == 6
    assert len(service.scan_cards(pack="anime")) == 12
    rarities = {c.rarity for c in cards}
    assert rarities == {"common", "rare", "epic", "legendary", "mythic"}
    by_id = {c.card_id: c for c in cards}
    assert by_id["tno/mythic/sergey_taboritsky.jpg"].title == "Сергей Таборицкий"
    assert by_id["tfr/mythic/gunther_fehlinger.jpg"].pack == "tfr"
    assert by_id["tfr/mythic/umamusume.jpg"].pack == "tfr"
    assert by_id["tfr/legendary/volodymyr_zelenskyy.jpg"].pack == "tfr"
    assert by_id["tfr/epic/james_mason.jpg"].pack == "tfr"
    assert by_id["tfr/rare/thomas_rousseau.jpg"].pack == "tfr"
    assert by_id["youtubers/legendary/shtefanov.jpg"].title == "Александр Штефанов"
    assert by_id["youtubers/mythic/meme_aidim_gorynych.jpg"].pack == "youtubers"
    assert by_id["youtubers/legendary/meme_stroybat_shovel.jpg"].pack == "youtubers"
    assert by_id["youtubers/mythic/putin_clone_original.jpg"].pack == "youtubers"
    assert by_id["youtubers/legendary/meme_yanukovych_stop.jpg"].pack == "youtubers"
    assert by_id["eaw/mythic/daybreaker.jpg"].pack == "eaw"
    assert by_id["redflood/legendary/antonin_artaud.jpg"].pack == "redflood"
    assert by_id["kaiserredux/mythic/boris_savinkov.jpg"].pack == "kaiserredux"
    assert by_id["anime/mythic/rem_rezero.jpg"].pack == "anime"
    assert by_id["anime/mythic/kasane_teto.jpg"].title == "Касанэ Тето"
    assert by_id["anime/legendary/tanya_degurechaff.jpg"].pack == "anime"

    for pack_key in ("tno", "tfr", "vanilla", "youtubers", "eaw", "redflood", "kaiserredux", "anime"):
        rolled = service.roll(77, pack=pack_key)
        assert rolled.card.pack == pack_key
        assert service.get_active_pack(77) == pack_key


def test_custom_folder_drops_rolling_pity_and_persistence(tmp_path: Path) -> None:
    cards_dir = tmp_path / "cards"
    (cards_dir / "common").mkdir(parents=True)
    (cards_dir / "mythic").mkdir(parents=True)
    (cards_dir / "common" / "bormann.jpg").write_bytes(b"img1")
    (cards_dir / "mythic" / "taboritsky.png").write_bytes(b"img2")
    (cards_dir / "readme.txt").write_text("ignore me", encoding="utf-8")

    # Also drop a user card directly into root with filename tag
    (cards_dir / "[legendary] Custom_Hero.webp").write_bytes(b"img3")
    (cards_dir / "cards_meta.json").write_text(
        json.dumps({"common/bormann.jpg": {"title": "Мартин Борман", "faction": "Рейх"}}),
        encoding="utf-8",
    )

    state_file = tmp_path / "state.json"
    cfg = BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=4,
        max_upload_mb=49,
        tno_cards_dir=str(cards_dir),
        tno_state_file=str(state_file),
    )
    service = CardService(config=cfg, rng=random.Random(123))
    scanned = service.scan_cards()
    assert len(scanned) == 3

    # Trigger 10 rolls; force pity if first 9 didn't hit epic+
    st = service._get_user_state(42)
    st.pity_counter = 9
    result = service.roll(42)
    assert result.pity_triggered is True
    assert result.card.rarity in {"legendary", "mythic"}
    assert result.is_new is True
    assert "НОВАЯ КАРТА" in format_roll_caption(result)

    # Drop one more plain image dynamically with zero restart
    (cards_dir / "plain_card.jpg").write_bytes(b"img4")
    assert len(service.scan_cards()) == 4

    # Reload from persisted state
    reloaded = CardService(config=cfg)
    owned_all, stats = reloaded.get_collection(42, filter_key="all")
    assert stats["total_rolls"] == 1
    assert stats["total_unique"] == 1
    owned_top, _ = reloaded.get_collection(42, filter_key="top")
    assert len(owned_top) == 1
    card, count = owned_top[0]
    cap = format_collection_caption(card, count, index=0, total_filtered=1, stats=stats, filter_key="top")
    assert "Коллекция HOI4" in cap

    roll_kb = build_roll_keyboard("tfr")
    assert roll_kb.inline_keyboard[0][0].callback_data == "tno:roll:tfr"
    pack_callbacks = [b.callback_data for row in roll_kb.inline_keyboard[1:] for b in row]
    assert pack_callbacks == [
        "tno:roll:all",
        "tno:roll:tno",
        "tno:roll:tfr",
        "tno:roll:vanilla",
        "tno:roll:youtubers",
        "tno:roll:eaw",
        "tno:roll:redflood",
        "tno:roll:kaiserredux",
        "tno:roll:anime",
    ]
    col_kb = build_collection_keyboard(42, filter_key="all", index=0, total=2)
    assert col_kb.inline_keyboard[0][2].callback_data == "tno:col:42:all:1"


def test_empty_cards_dir_and_cooldown_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty_dir = tmp_path / "empty_cards"
    empty_dir.mkdir()
    cfg_empty = BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=4,
        max_upload_mb=49,
        tno_cards_dir=str(empty_dir),
        tno_state_file=str(tmp_path / "s.json"),
    )
    service_empty = CardService(config=cfg_empty)
    with pytest.raises(CardError):
        service_empty.roll(1)

    (empty_dir / "one.jpg").write_bytes(b"img")
    cfg_cd = BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=4,
        max_upload_mb=49,
        tno_cards_dir=str(empty_dir),
        tno_state_file=str(tmp_path / "s2.json"),
        tno_roll_cooldown_sec=30,
    )
    service_cd = CardService(config=cfg_cd)
    res = service_cd.roll(99)
    assert res.card.title == "One"
    with pytest.raises(CardError):
        service_cd.roll(99)

    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:test")
    monkeypatch.setenv("TNO_CARDS_DIR", str(empty_dir))
    monkeypatch.setenv("TNO_STATE_FILE", str(tmp_path / "s3.json"))
    monkeypatch.setenv("TNO_ROLL_COOLDOWN_SEC", "15")
    loaded = load_config(env_path=env_file, require_token=True)
    assert loaded.tno_cards_dir == str(empty_dir)
    assert loaded.tno_state_file == str(tmp_path / "s3.json")
    assert loaded.tno_roll_cooldown_sec == 15
