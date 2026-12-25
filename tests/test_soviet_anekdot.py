from __future__ import annotations

import random

from src.config import BotConfig
from src.soviet_anekdot import (
    VALID_SOVIET_CATEGORIES,
    SovietAnecdoteGenerator,
    build_soviet_keyboard,
    format_soviet_message,
    parse_soviet_category,
)


def _cfg(*, ad_enabled: bool = True) -> BotConfig:
    return BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=3,
        max_upload_mb=49,
        ad_enabled=ad_enabled,
    )


def test_parse_soviet_category_aliases() -> None:
    assert parse_soviet_category(None) is None
    assert parse_soviet_category("") is None
    assert parse_soviet_category("радио") == "radio"
    assert parse_soviet_category("Армянское") == "radio"
    assert parse_soviet_category("брежнев") == "leaders"
    assert parse_soviet_category("генсеки") == "leaders"
    assert parse_soviet_category("пятилетка") == "plan"
    assert parse_soviet_category("дефицит") == "plan"
    assert parse_soviet_category("кухня") == "kitchen"
    assert parse_soviet_category("случайный") == "mix"
    assert parse_soviet_category("unknown") is None


def test_soviet_generator_produces_classics_and_variations() -> None:
    gen = SovietAnecdoteGenerator(rng=random.Random(1984))

    mix_samples = [gen.generate("mix") for _ in range(30)]
    assert {a.category for a in mix_samples} == set(VALID_SOVIET_CATEGORIES)
    assert any(a.is_generated for a in mix_samples)
    assert any(not a.is_generated for a in mix_samples)

    for cat in VALID_SOVIET_CATEGORIES:
        per_cat = [gen.generate(cat) for _ in range(10)]
        assert all(a.category == cat for a in per_cat)
        assert all(a.title.strip() and a.text.strip() for a in per_cat)
        for prev, curr in zip(per_cat, per_cat[1:]):
            assert prev.text != curr.text


def test_format_soviet_message_and_keyboard() -> None:
    gen = SovietAnecdoteGenerator(rng=random.Random(42))
    anecdote = gen.generate("radio")

    with_ad = format_soviet_message(anecdote, config=_cfg(ad_enabled=True))
    assert "Советский политанекдот" in with_ad
    assert "Армянское радио" in with_ad
    assert anecdote.title in with_ad
    assert "Мусор Дроп" in with_ad

    without_ad = format_soviet_message(anecdote, config=_cfg(ad_enabled=False))
    assert "Мусор Дроп" not in without_ad
    assert anecdote.text in without_ad

    kb = build_soviet_keyboard("leaders")
    callbacks = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert callbacks == [
        "sov:gen:mix",
        "sov:gen:radio",
        "sov:gen:leaders",
        "sov:gen:plan",
        "sov:gen:kitchen",
    ]
    leaders_btn = next(
        btn for row in kb.inline_keyboard for btn in row if btn.callback_data == "sov:gen:leaders"
    )
    assert "•" in leaders_btn.text
