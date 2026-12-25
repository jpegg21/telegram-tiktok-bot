from __future__ import annotations

import html
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .config import BotConfig


def build_ad_block(config: BotConfig) -> str | None:
    """Build the HTML promo block (Musor Drop) when enabled in configuration."""
    if not getattr(config, "ad_enabled", True):
        return None
    raw_text = (getattr(config, "ad_text", "") or "").strip()
    if not raw_text:
        return None
    ad_url = (getattr(config, "ad_url", None) or "").strip()
    if ad_url and ad_url.startswith(("http://", "https://")) and ad_url not in raw_text:
        safe_url = html.escape(ad_url, quote=True)
        return f'📢 <b>Реклама:</b> {raw_text} (<a href="{safe_url}">перейти</a>)'
    return f"📢 <b>Реклама:</b> {raw_text}"


def append_ad_to_caption(
    caption: str | None,
    config: BotConfig,
    *,
    max_length: int = 1024,
) -> str | None:
    """Append the configured promo line onto a Telegram caption without exceeding max_length."""
    ad_block = build_ad_block(config)
    if not ad_block:
        return caption[:max_length] if caption else None
    if not caption:
        return ad_block[:max_length]
    combined = f"{caption}\n\n{ad_block}"
    if len(combined) <= max_length:
        return combined
    if len(ad_block) <= max_length:
        return ad_block
    return ad_block[:max_length]
