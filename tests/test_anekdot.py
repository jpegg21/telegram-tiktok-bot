from __future__ import annotations

import random

from src.anekdot import (
    VALID_ANEKDOT_CATEGORIES,
    JewishAnecdoteGenerator,
    build_anekdot_keyboard,
    format_anekdot_message,
    parse_anekdot_category,
)
from src.config import BotConfig


def _cfg(*, ad_enabled: bool = True) -> BotConfig:
    return BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=3,
        max_upload_mb=49,
        ad_enabled=ad_enabled,
    )


def test_parse_anekdot_category_aliases() -> None:
    assert parse_anekdot_category(None) is None
    assert parse_anekdot_category("") is None
    assert parse_anekdot_category("одесса") == "rabinovich"
    assert parse_anekdot_category("Рабинович") == "rabinovich"
    assert parse_anekdot_category("сара") == "family"
    assert parse_anekdot_category("ребе") == "wisdom"
    assert parse_anekdot_category("быт") == "everyday"
    assert parse_anekdot_category("случайный") == "mix"
    assert parse_anekdot_category("unknown") is None


def test_anekdot_generator_produces_classics_and_variations() -> None:
    gen = JewishAnecdoteGenerator(rng=random.Random(2026))

    mix_samples = [gen.generate("mix") for _ in range(30)]
    categories_seen = {a.category for a in mix_samples}
    assert categories_seen == set(VALID_ANEKDOT_CATEGORIES)
    assert any(a.is_generated for a in mix_samples)
    assert any(not a.is_generated for a in mix_samples)

    for cat in VALID_ANEKDOT_CATEGORIES:
        per_cat = [gen.generate(cat) for _ in range(12)]
        assert all(a.category == cat for a in per_cat)
        assert all(a.title.strip() and a.text.strip() for a in per_cat)
        # No immediate back-to-back repeats
        for prev, curr in zip(per_cat, per_cat[1:]):
            assert prev.text != curr.text


def test_format_anekdot_message_and_keyboard() -> None:
    gen = JewishAnecdoteGenerator(rng=random.Random(7))
    anecdote = gen.generate("wisdom")

    with_ad = format_anekdot_message(anecdote, config=_cfg(ad_enabled=True))
    assert "Еврейский анекдот" in with_ad
    assert "Ребе и мудрость" in with_ad
    assert anecdote.title in with_ad
    assert "Мусор Дроп" in with_ad

    without_ad = format_anekdot_message(anecdote, config=_cfg(ad_enabled=False))
    assert "Мусор Дроп" not in without_ad
    assert anecdote.text in without_ad

    kb = build_anekdot_keyboard("wisdom")
    callbacks = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert callbacks == [
        "anek:gen:mix",
        "anek:gen:rabinovich",
        "anek:gen:family",
        "anek:gen:wisdom",
        "anek:gen:everyday",
    ]
    wisdom_btn = next(
        btn for row in kb.inline_keyboard for btn in row if btn.callback_data == "anek:gen:wisdom"
    )
    assert "•" in wisdom_btn.text
