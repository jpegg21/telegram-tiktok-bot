from __future__ import annotations

import asyncio
import json
from pathlib import Path
import random
from types import SimpleNamespace

import pytest

from src.cards import CardService, build_roll_keyboard, parse_pack_arg
from src.config import BotConfig, load_config
from src.suggestions import (
    SuggestionService,
    _extract_album_payload,
    build_moderation_keyboard,
    format_suggestion_text,
)


def _make_config(tmp_path: Path, *, auto_approve: bool = False) -> BotConfig:
    return BotConfig(
        telegram_token="123456:TESTTOKEN",
        show_captions=True,
        max_concurrent_downloads=3,
        max_upload_mb=49,
        tno_cards_dir=str(tmp_path / "cards"),
        tno_state_file=str(tmp_path / "tno_state.json"),
        tno_roll_cooldown_sec=0,
        admin_user_ids=(101, 202),
        suggestions_dir=str(tmp_path / "suggestions"),
        suggest_auto_approve=auto_approve,
    )


def test_load_config_parses_suggestion_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:TESTTOKEN")
    monkeypatch.setenv("ADMIN_USER_IDS", "111, 222; not_a_num 333")
    monkeypatch.setenv("SUGGESTIONS_DIR", str(tmp_path / "sug"))
    monkeypatch.setenv("SUGGEST_AUTO_APPROVE", "true")

    cfg = load_config()
    assert cfg.admin_user_ids == (111, 222, 333)
    assert cfg.suggestions_dir == str(tmp_path / "sug")
    assert cfg.suggest_auto_approve is True


def test_suggestion_text_approve_and_reject(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    cards = CardService(config=cfg, rng=random.Random(7))
    service = SuggestionService(config=cfg, card_service=cards)

    idea_ok = service.add_submission(
        author_id=555,
        author_name="@tester",
        text="Добавьте мем про баронa Унгерна",
    )
    idea_no = service.add_submission(
        author_id=777,
        author_name="Player",
        text="Спам идея",
    )

    assert service.count_pending() == 2
    assert [i.suggestion_id for i in service.list_pending()] == [
        idea_ok.suggestion_id,
        idea_no.suggestion_id,
    ]

    approved, promoted = service.approve(idea_ok.suggestion_id, reviewer_id=101)
    assert approved.status == "approved"
    assert approved.reviewed_by == 101
    assert promoted is None

    rejected = service.reject(idea_no.suggestion_id, reviewer_id=202)
    assert rejected.status == "rejected"
    assert service.count_pending() == 0

    with pytest.raises(ValueError):
        service.reject(idea_no.suggestion_id, reviewer_id=101)

    with pytest.raises(KeyError):
        service.approve("missing_id")

    # Reload from disk to confirm persistence
    reloaded = SuggestionService(config=cfg, card_service=cards)
    saved_ok = reloaded.get(idea_ok.suggestion_id)
    assert saved_ok is not None
    assert saved_ok.status == "approved"
    assert saved_ok.reviewed_by == 101


def test_suggestion_image_promotes_to_community_card_pack(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    cards = CardService(config=cfg, rng=random.Random(123))
    service = SuggestionService(config=cfg, card_service=cards)

    sug_id, img_path = service.reserve_image_path(".png")
    img_path.write_bytes(b"\x89PNG\r\n\x1a\nfake-image-bytes")

    item = service.add_submission(
        author_id=888,
        author_name="@memelord",
        text="Кот-генералиссимус в котле\nВторая строка описания",
        image_path=img_path,
        suggestion_id=sug_id,
    )
    assert item.has_image is True
    assert service.resolve_image_path(item) == img_path

    kb_img = build_moderation_keyboard(item.suggestion_id, has_image=True)
    callbacks = [btn.callback_data for row in kb_img.inline_keyboard for btn in row]
    assert f"sug:ok:{sug_id}:legendary" in callbacks
    assert f"sug:no:{sug_id}" in callbacks

    kb_text = build_moderation_keyboard("abc", has_image=False)
    callbacks_text = [btn.callback_data for row in kb_text.inline_keyboard for btn in row]
    assert callbacks_text == ["sug:ok:abc:idea", "sug:no:abc"]

    formatted = format_suggestion_text(item, pending_total=1)
    assert f"#{sug_id}" in formatted
    assert "@memelord" in formatted

    approved, promoted = service.approve(
        sug_id,
        rarity="legendary",
        reviewer_id=101,
    )
    assert promoted is not None
    assert promoted.pack == "community"
    assert promoted.rarity == "legendary"
    assert promoted.title == "Кот-генералиссимус в котле"
    assert promoted.image_path.is_file()
    assert approved.card_id == promoted.card_id

    meta_file = tmp_path / "cards" / "cards_meta.json"
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    assert any(
        entry.get("pack") == "community" and entry.get("rarity") == "legendary"
        for entry in meta.values()
    )

    community_cards = cards.scan_cards(pack="community")
    assert len(community_cards) == 1
    assert parse_pack_arg("предложка") == "community"
    assert parse_pack_arg("community") == "community"

    rolled = cards.roll(user_id=999, pack="community")
    assert rolled.card.card_id == promoted.card_id
    assert rolled.total_unique == 1

    kb_with_comm = build_roll_keyboard("community", include_community=True)
    kb_without_comm = build_roll_keyboard("tno", include_community=False)
    assert any("Предложка" in btn.text for row in kb_with_comm.inline_keyboard for btn in row)
    assert not any("Предложка" in btn.text for row in kb_without_comm.inline_keyboard for btn in row)


def test_suggestion_multi_image_album_and_legacy_state(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    cards = CardService(config=cfg, rng=random.Random(9))
    service = SuggestionService(config=cfg, card_service=cards)

    sug_id, img_paths = service.reserve_image_paths([".jpg", ".png", ".webp"])
    assert len(img_paths) == 3
    for idx, p in enumerate(img_paths, start=1):
        p.write_bytes(f"fake-img-{idx}".encode())

    item = service.add_submission(
        author_id=999,
        author_name="@albumer",
        text="Пак мемов про ТНО",
        image_paths=img_paths,
        suggestion_id=sug_id,
    )
    assert item.image_count == 3
    assert item.has_image is True
    assert len(service.resolve_image_paths(item)) == 3

    formatted = format_suggestion_text(item, pending_total=1)
    assert "Альбом (3 картинок)" in formatted

    approved_item, promoted_cards = service.approve_many(
        sug_id,
        rarity="epic",
        reviewer_id=101,
    )
    assert len(promoted_cards) == 3
    assert [c.title for c in promoted_cards] == [
        "Пак мемов про ТНО (1/3)",
        "Пак мемов про ТНО (2/3)",
        "Пак мемов про ТНО (3/3)",
    ]
    assert all(c.pack == "community" and c.rarity == "epic" for c in promoted_cards)
    assert len(approved_item.card_ids) == 3
    assert len(cards.scan_cards(pack="community")) == 3

    # Verify backward compatibility with legacy single-image JSON entries without image_paths
    legacy_path = tmp_path / "suggestions" / "legacy.jpg"
    legacy_path.write_bytes(b"legacy-bytes")
    state_file = tmp_path / "suggestions" / "suggestions_state.json"
    state_data = json.loads(state_file.read_text(encoding="utf-8"))
    state_data["items"]["legacy1"] = {
        "suggestion_id": "legacy1",
        "author_id": 123,
        "author_name": "@old",
        "text": "Старая заявка",
        "image_path": str(legacy_path),
        "status": "pending",
        "created_at": 1000.0,
    }
    state_file.write_text(json.dumps(state_data, ensure_ascii=False), encoding="utf-8")

    reloaded = SuggestionService(config=cfg, card_service=cards)
    legacy_item = reloaded.get("legacy1")
    assert legacy_item is not None
    assert legacy_item.image_count == 1
    assert reloaded.resolve_image_paths(legacy_item) == [legacy_path]


def test_extract_album_payload_downloads_multiple_images(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    cards = CardService(config=cfg)
    service = SuggestionService(config=cfg, card_service=cards)

    class _FakeBot:
        async def download(self, file_obj, destination: Path) -> None:
            destination.write_bytes(f"downloaded:{file_obj.file_id}".encode())

    bot = _FakeBot()
    msg1 = SimpleNamespace(
        photo=[SimpleNamespace(file_id="f1")],
        document=None,
        caption="/suggest Топовый пак",
        text=None,
        bot=bot,
    )
    msg2 = SimpleNamespace(
        photo=[SimpleNamespace(file_id="f2")],
        document=None,
        caption=None,
        text=None,
        bot=bot,
    )
    msg3 = SimpleNamespace(
        photo=None,
        document=SimpleNamespace(
            file_id="f3",
            mime_type="image/png",
            file_name="pic.png",
            file_size=100,
        ),
        caption=None,
        text=None,
        bot=bot,
    )

    text, saved_paths, sug_id = asyncio.run(
        _extract_album_payload([msg1, msg2, msg3], service=service, explicit_text="Топовый пак")
    )
    assert sug_id is not None
    assert text == "Топовый пак"
    assert len(saved_paths) == 3
    assert [p.suffix for p in saved_paths] == [".jpg", ".jpg", ".png"]
    assert saved_paths[0].read_bytes() == b"downloaded:f1"
    assert saved_paths[2].read_bytes() == b"downloaded:f3"


def test_suggestion_stores_relative_paths_and_resolves_stale_absolute_paths(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    cards = CardService(config=cfg)
    service = SuggestionService(config=cfg, card_service=cards)

    sug_id, img_path = service.reserve_image_path(".jpg")
    img_path.write_bytes(b"img-bytes")
    item = service.add_submission(
        author_id=42,
        author_name="@mover",
        text="Moved bot test",
        image_path=img_path,
        suggestion_id=sug_id,
    )
    assert item.image_path == img_path.name
    assert service.resolve_image_paths(item) == [img_path]

    # Simulate state written on another PC/directory with a stale Windows absolute path
    moved_file = tmp_path / "suggestions" / "moved_meme.jpg"
    moved_file.write_bytes(b"moved-bytes")
    state_file = tmp_path / "suggestions" / "suggestions_state.json"
    state_data = json.loads(state_file.read_text(encoding="utf-8"))
    state_data["items"]["moved1"] = {
        "suggestion_id": "moved1",
        "author_id": 42,
        "author_name": "@mover",
        "text": "Stale path",
        "image_path": r"C:\old\location\data\suggestions\moved_meme.jpg",
        "image_paths": [r"C:\old\location\data\suggestions\moved_meme.jpg"],
        "status": "pending",
        "created_at": 1001.0,
    }
    state_file.write_text(json.dumps(state_data, ensure_ascii=False), encoding="utf-8")

    reloaded = SuggestionService(config=cfg, card_service=cards)
    moved_item = reloaded.get("moved1")
    assert moved_item is not None
    assert reloaded.resolve_image_paths(moved_item) == [moved_file]


