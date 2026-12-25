from __future__ import annotations

import random

from src.config import BotConfig
from src.skazka import (
    VALID_SKAZKA_CATEGORIES,
    ZavetSkazkaGenerator,
    build_skazka_keyboard,
    format_skazka_message,
    parse_skazka_category,
)


def _cfg(*, ad_enabled: bool = True) -> BotConfig:
    return BotConfig(
        telegram_token="123:test",
        show_captions=True,
        max_concurrent_downloads=3,
        max_upload_mb=49,
        ad_enabled=ad_enabled,
    )


def test_parse_skazka_category_aliases() -> None:
    assert parse_skazka_category(None) is None
    assert parse_skazka_category("") is None
    assert parse_skazka_category("солдат") == "soldier"
    assert parse_skazka_category("Барин") == "barin"
    assert parse_skazka_category("поп") == "pop"
    assert parse_skazka_category("чёрт") == "devil"
    assert parse_skazka_category("черт") == "devil"
    assert parse_skazka_category("случайная") == "mix"
    assert parse_skazka_category("unknown") is None


def test_skazka_generator_produces_classics_and_variations() -> None:
    gen = ZavetSkazkaGenerator(rng=random.Random(19))

    mix_samples = [gen.generate("mix") for _ in range(30)]
    assert {s.category for s in mix_samples} == set(VALID_SKAZKA_CATEGORIES)
    assert any(s.is_generated for s in mix_samples)
    assert any(not s.is_generated for s in mix_samples)

    for cat in VALID_SKAZKA_CATEGORIES:
        per_cat = [gen.generate(cat) for _ in range(10)]
        assert all(s.category == cat for s in per_cat)
        assert all(s.title.strip() and s.text.strip() and s.moral.strip() for s in per_cat)
        for prev, curr in zip(per_cat, per_cat[1:]):
            assert prev.text != curr.text


def test_format_skazka_message_and_keyboard() -> None:
    gen = ZavetSkazkaGenerator(rng=random.Random(5))
    skazka = gen.generate("barin")

    with_ad = format_skazka_message(skazka, config=_cfg(ad_enabled=True))
    assert "Русская заветная сказка" in with_ad
    assert "Барин и мужик" in with_ad
    assert skazka.title in with_ad
    assert skazka.moral in with_ad
    assert "Мусор Дроп" in with_ad

    without_ad = format_skazka_message(skazka, config=_cfg(ad_enabled=False))
    assert "Мусор Дроп" not in without_ad
    assert skazka.text in without_ad

    kb = build_skazka_keyboard("pop")
    callbacks = [btn.callback_data for row in kb.inline_keyboard for btn in row]
    assert callbacks == [
        "skaz:gen:mix",
        "skaz:gen:soldier",
        "skaz:gen:barin",
        "skaz:gen:pop",
        "skaz:gen:devil",
    ]
    pop_btn = next(
        btn for row in kb.inline_keyboard for btn in row if btn.callback_data == "skaz:gen:pop"
    )
    assert "•" in pop_btn.text
