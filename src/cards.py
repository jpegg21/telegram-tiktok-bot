from __future__ import annotations

from dataclasses import dataclass, field
import html
import json
import logging
from pathlib import Path
import random
import re
import shutil
import time
from typing import Any

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from .config import BotConfig

logger = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
_HIGH_RARITIES = {"epic", "legendary", "mythic"}
_TOP_RARITIES = {"legendary", "mythic"}
_PITY_THRESHOLD = 10


@dataclass(frozen=True, slots=True)
class RarityInfo:
    key: str
    title: str
    emoji: str
    weight: float
    rank: int


@dataclass(frozen=True, slots=True)
class PackInfo:
    key: str
    title: str
    short: str
    emoji: str


RARITIES: tuple[RarityInfo, ...] = (
    RarityInfo("common", "Обычная", "⚪", 45.0, 1),
    RarityInfo("rare", "Редкая", "🔵", 28.0, 2),
    RarityInfo("epic", "Эпическая", "🟣", 16.0, 3),
    RarityInfo("legendary", "Легендарная", "🟡", 8.0, 4),
    RarityInfo("mythic", "Мифическая", "🔴", 3.0, 5),
)

PACKS: tuple[PackInfo, ...] = (
    PackInfo("all", "Все паки HOI4", "Все", "🌐"),
    PackInfo("tno", "The New Order (TNO)", "TNO", "🕰"),
    PackInfo("tfr", "The Fire Rises (TFR)", "TFR", "🔥"),
    PackInfo("vanilla", "Ванильная HOI4", "Ванила", "⚔️"),
    PackInfo("youtubers", "Хой-Ютуберы и Мемы", "Ютуб", "📺"),
    PackInfo("eaw", "Equestria at War", "EaW", "🦄"),
    PackInfo("redflood", "Red Flood", "RedFlood", "⚡"),
    PackInfo("kaiserredux", "Kaiserredux", "KX", "👑"),
    PackInfo("anime", "Аниме-девочки и Ларп", "Аниме", "🌸"),
    PackInfo("community", "Предложка (От игроков)", "Предложка", "💡"),
)

_KNOWN_PACKS = frozenset(p.key for p in PACKS if p.key != "all")

RARITY_BY_KEY: dict[str, RarityInfo] = {r.key: r for r in RARITIES}
PACK_BY_KEY: dict[str, PackInfo] = {p.key: p for p in PACKS}
_CUSTOM_PACK = PackInfo("custom", "Пользовательские карты", "Свои", "📁")

_RARITY_ALIASES: dict[str, str] = {
    "common": "common",
    "обычная": "common",
    "обычные": "common",
    "rare": "rare",
    "редкая": "rare",
    "редкие": "rare",
    "epic": "epic",
    "эпическая": "epic",
    "эпические": "epic",
    "legendary": "legendary",
    "легендарная": "legendary",
    "легендарные": "legendary",
    "mythic": "mythic",
    "мифическая": "mythic",
    "мифические": "mythic",
    "burgundy": "mythic",
}

_PACK_ALIASES: dict[str, str] = {
    "all": "all",
    "все": "all",
    "mix": "all",
    "tno": "tno",
    "the_new_order": "tno",
    "neworder": "tno",
    "тнo": "tno",
    "тно": "tno",
    "tfr": "tfr",
    "the_fire_rises": "tfr",
    "firerises": "tfr",
    "тфр": "tfr",
    "vanilla": "vanilla",
    "hoi4": "vanilla",
    "ваниль": "vanilla",
    "ванила": "vanilla",
    "хойка": "vanilla",
    "youtubers": "youtubers",
    "youtube": "youtubers",
    "yt": "youtubers",
    "memes": "youtubers",
    "ютуберы": "youtubers",
    "мемы": "youtubers",
    "рухой": "youtubers",
    "eaw": "eaw",
    "equestria": "eaw",
    "equestria_at_war": "eaw",
    "пони": "eaw",
    "эквестрия": "eaw",
    "redflood": "redflood",
    "red_flood": "redflood",
    "rf": "redflood",
    "редфлад": "redflood",
    "kaiserredux": "kaiserredux",
    "kaiserreich": "kaiserredux",
    "kaiserreich_redux": "kaiserredux",
    "kx": "kaiserredux",
    "kr": "kaiserredux",
    "кайзер": "kaiserredux",
    "кайзеррейх": "kaiserredux",
    "кайзерредакс": "kaiserredux",
    "anime": "anime",
    "аниме": "anime",
    "waifu": "anime",
    "вайфу": "anime",
    "larp": "anime",
    "ларп": "anime",
    "teto": "anime",
    "тето": "anime",
    "rem": "anime",
    "рем": "anime",
    "community": "community",
    "предложка": "community",
    "игроки": "community",
    "user": "community",
}

_COLLECTION_FILTERS = ("all", "top", "tno", "tfr", "vanilla", "youtubers", "eaw", "redflood", "kaiserredux", "anime", "community")
_FILTER_LABELS = {
    "all": "Все карты",
    "top": "Легендарные+",
    "tno": "🕰 TNO",
    "tfr": "🔥 TFR",
    "vanilla": "⚔️ Ванила",
    "youtubers": "📺 Ютуберы",
    "eaw": "🦄 EaW",
    "redflood": "⚡ Red Flood",
    "kaiserredux": "👑 Kaiserredux",
    "anime": "🌸 Аниме",
    "community": "💡 Предложка",
}

_FILENAME_RARITY_PREFIX_RE = re.compile(
    r"^(?:\[(?P<bracket>[A-Za-zА-Яа-яЁё]+)\]|(?P<prefix>[A-Za-zА-Яа-яЁё]+)(?:_|-|\s+-\s+))(?P<rest>.+)$"
)


class CardError(Exception):
    """User-facing error raised on card roll cooldown or missing deck."""


@dataclass(frozen=True, slots=True)
class TNOCard:
    card_id: str
    title: str
    rarity: str
    image_path: Path
    pack: str = "tno"
    faction: str | None = None
    quote: str | None = None

    @property
    def rarity_info(self) -> RarityInfo:
        return RARITY_BY_KEY.get(self.rarity, RARITY_BY_KEY["common"])

    @property
    def pack_info(self) -> PackInfo:
        return PACK_BY_KEY.get(self.pack, _CUSTOM_PACK)


CollectibleCard = TNOCard


@dataclass(frozen=True, slots=True)
class RollResult:
    card: TNOCard
    is_new: bool
    count: int
    total_unique: int
    catalog_size: int
    active_pack: str = "all"
    pity_triggered: bool = False


@dataclass(slots=True)
class _UserCardState:
    cards: dict[str, int] = field(default_factory=dict)
    total_rolls: int = 0
    pity_counter: int = 0
    last_roll_ts: float = 0.0
    active_pack: str = "all"


def _humanize_filename(stem: str) -> str:
    cleaned = re.sub(r"[_-]+", " ", stem).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned.title() if cleaned.islower() else (cleaned or "Неизвестная карта")


def parse_pack_arg(raw: str | None) -> str | None:
    if not raw:
        return None
    token = raw.strip().lower().replace("-", "_")
    return _PACK_ALIASES.get(token)


def infer_card_attributes(rel_path: Path) -> tuple[str, str, str]:
    """Infer (pack, rarity, title) from folder structure and filename prefix."""
    folder_parts = [p.lower() for p in rel_path.parts[:-1]]
    pack = "custom"
    folder_rarity: str | None = None
    for part in folder_parts:
        if part in _KNOWN_PACKS:
            pack = part
        elif part in _RARITY_ALIASES and folder_rarity is None:
            folder_rarity = _RARITY_ALIASES[part]

    stem = rel_path.stem
    match = _FILENAME_RARITY_PREFIX_RE.match(stem)
    if match:
        token = (match.group("bracket") or match.group("prefix") or "").strip().lower()
        if token in _RARITY_ALIASES:
            return pack, folder_rarity or _RARITY_ALIASES[token], _humanize_filename(match.group("rest"))

    return pack, folder_rarity or "common", _humanize_filename(stem)


def infer_rarity_and_title(rel_path: Path) -> tuple[str, str]:
    """Infer (rarity, title) from subfolder name or filename prefix."""
    _, rarity, title = infer_card_attributes(rel_path)
    return rarity, title


class CardService:
    """Dynamic multi-pack HOI4 collectible card gacha & user inventory service."""

    def __init__(
        self,
        *,
        config: BotConfig,
        rng: random.Random | None = None,
    ) -> None:
        self.config = config
        self.cards_dir = Path(config.tno_cards_dir)
        self.state_path = Path(config.tno_state_file)
        self._rng = rng or random.Random()
        self._users: dict[int, _UserCardState] = {}
        self._load_state()

    def _load_meta(self) -> dict[str, dict[str, Any]]:
        meta_file = self.cards_dir / "cards_meta.json"
        if not meta_file.is_file():
            return {}
        try:
            payload = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Failed to parse %s: %s", meta_file, exc)
            return {}
        return payload if isinstance(payload, dict) else {}

    def scan_cards(self, *, pack: str = "all") -> list[TNOCard]:
        """Scan cards directory (including custom user images) and optionally filter by pack."""
        if not self.cards_dir.is_dir():
            return []

        meta = self._load_meta()
        cards: list[TNOCard] = []
        for path in sorted(self.cards_dir.rglob("*")):
            if not path.is_file() or path.suffix.lower() not in _IMAGE_EXTENSIONS:
                continue
            rel_path = path.relative_to(self.cards_dir)
            card_id = rel_path.as_posix()
            inferred_pack, inferred_rarity, inferred_title = infer_card_attributes(rel_path)

            entry_meta = meta.get(card_id) or meta.get(path.name) or {}
            if not isinstance(entry_meta, dict):
                entry_meta = {}

            raw_rarity = str(entry_meta.get("rarity") or "").strip().lower()
            raw_pack = str(entry_meta.get("pack") or "").strip().lower()
            rarity = _RARITY_ALIASES.get(raw_rarity, inferred_rarity)
            resolved_pack = raw_pack if raw_pack in _KNOWN_PACKS else inferred_pack
            if pack != "all" and resolved_pack != pack:
                continue

            title = str(entry_meta.get("title") or "").strip() or inferred_title
            faction = str(entry_meta.get("faction") or "").strip() or None
            quote = str(entry_meta.get("quote") or "").strip() or None

            cards.append(
                TNOCard(
                    card_id=card_id,
                    title=title,
                    rarity=rarity,
                    image_path=path,
                    pack=resolved_pack,
                    faction=faction,
                    quote=quote,
                )
            )
        return cards

    def _load_state(self) -> None:
        if not self.state_path.is_file():
            return
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Failed to load card state from %s: %s", self.state_path, exc)
            return
        if not isinstance(payload, dict):
            return

        users_raw = payload.get("users") or {}
        if not isinstance(users_raw, dict):
            return

        for raw_uid, udata in users_raw.items():
            if not isinstance(udata, dict):
                continue
            try:
                uid = int(raw_uid)
            except (TypeError, ValueError):
                continue
            cards_map: dict[str, int] = {}
            for cid, cnt in (udata.get("cards") or {}).items():
                try:
                    c_int = int(cnt)
                except (TypeError, ValueError):
                    continue
                if c_int > 0:
                    cards_map[str(cid)] = c_int
            raw_pack = str(udata.get("active_pack") or "all")
            active_pack = raw_pack if raw_pack in PACK_BY_KEY else "all"
            self._users[uid] = _UserCardState(
                cards=cards_map,
                total_rolls=max(0, int(udata.get("total_rolls") or 0)),
                pity_counter=max(0, int(udata.get("pity_counter") or 0)),
                last_roll_ts=float(udata.get("last_roll_ts") or 0.0),
                active_pack=active_pack,
            )

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.state_path.with_suffix(".tmp")
            data = {
                "users": {
                    str(uid): {
                        "cards": st.cards,
                        "total_rolls": st.total_rolls,
                        "pity_counter": st.pity_counter,
                        "last_roll_ts": st.last_roll_ts,
                        "active_pack": st.active_pack,
                    }
                    for uid, st in sorted(self._users.items())
                }
            }
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp_path.replace(self.state_path)
        except Exception as exc:
            logger.warning("Failed to save card state to %s: %s", self.state_path, exc)

    def _get_user_state(self, user_id: int) -> _UserCardState:
        state = self._users.get(user_id)
        if state is None:
            state = _UserCardState()
            self._users[user_id] = state
        return state

    def get_active_pack(self, user_id: int) -> str:
        return self._get_user_state(user_id).active_pack

    def roll(self, user_id: int, *, pack: str | None = None) -> RollResult:
        """Roll a collectible HOI4 card weighted by rarity and record it for user_id."""
        state = self._get_user_state(user_id)
        target_pack = pack if (pack and pack in PACK_BY_KEY) else state.active_pack
        all_cards = self.scan_cards(pack="all")
        if not all_cards:
            raise CardError(
                "В папке карточек пока пусто! Положите изображения (.jpg/.png/.webp) в "
                f"<code>{html.escape(self.cards_dir.name)}/</code> и попробуйте снова."
            )

        pool = [c for c in all_cards if c.pack == target_pack] if target_pack != "all" else all_cards
        if not pool:
            pack_title = PACK_BY_KEY[target_pack].title
            raise CardError(
                f"В паке <b>{html.escape(pack_title)}</b> пока нет картинок! "
                f"Закиньте их в <code>{html.escape(self.cards_dir.name)}/{target_pack}/</code>."
            )

        cooldown = self.config.tno_roll_cooldown_sec
        now = time.time()
        if cooldown > 0 and state.last_roll_ts > 0:
            left = int(round((state.last_roll_ts + cooldown) - now))
            if left > 0:
                raise CardError(f"Подождите ещё <b>{left} сек.</b> до следующей прокрутки.")

        by_rarity: dict[str, list[TNOCard]] = {}
        for card in pool:
            by_rarity.setdefault(card.rarity, []).append(card)

        pity_triggered = False
        candidate_rarities = [r for r in RARITIES if r.key in by_rarity]
        if state.pity_counter + 1 >= _PITY_THRESHOLD:
            high_pool = [r for r in candidate_rarities if r.key in _HIGH_RARITIES]
            if high_pool:
                candidate_rarities = high_pool
                pity_triggered = True

        chosen_rarity = self._rng.choices(
            candidate_rarities,
            weights=[r.weight for r in candidate_rarities],
            k=1,
        )[0]
        picked_card = self._rng.choice(by_rarity[chosen_rarity.key])

        prev_count = state.cards.get(picked_card.card_id, 0)
        state.cards[picked_card.card_id] = prev_count + 1
        state.total_rolls += 1
        state.last_roll_ts = now
        state.active_pack = target_pack
        state.pity_counter = 0 if picked_card.rarity in _HIGH_RARITIES else state.pity_counter + 1
        self._save_state()

        catalog_ids = {c.card_id for c in all_cards}
        owned_unique = sum(1 for cid in state.cards if cid in catalog_ids)
        return RollResult(
            card=picked_card,
            is_new=(prev_count == 0),
            count=prev_count + 1,
            total_unique=owned_unique,
            catalog_size=len(all_cards),
            active_pack=target_pack,
            pity_triggered=pity_triggered,
        )

    def add_community_card(
        self,
        source_image: Path,
        *,
        rarity: str,
        title: str,
        author_name: str,
        card_id_hint: str = "card",
    ) -> TNOCard:
        """Promote a user-submitted image into cards/community/<rarity>/ and register its metadata."""
        clean_rarity = rarity if rarity in RARITY_BY_KEY else "common"
        ext = source_image.suffix.lower()
        if ext not in _IMAGE_EXTENSIONS:
            ext = ".jpg"

        safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", card_id_hint).strip("_") or "card"
        target_dir = self.cards_dir / "community" / clean_rarity
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = target_dir / f"{safe_stem}{ext}"
        counter = 1
        while target_path.exists():
            counter += 1
            target_path = target_dir / f"{safe_stem}_{counter}{ext}"

        shutil.copy2(source_image, target_path)
        rel_id = target_path.relative_to(self.cards_dir).as_posix()

        meta = self._load_meta()
        meta[rel_id] = {
            "title": title.strip()[:80] or "Карта от игрока",
            "faction": "Предложка • От игроков",
            "quote": f"Предложил(а): {author_name.strip()[:60]}",
            "rarity": clean_rarity,
            "pack": "community",
        }
        meta_path = self.cards_dir / "cards_meta.json"
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_meta = meta_path.with_suffix(".tmp")
        tmp_meta.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp_meta.replace(meta_path)

        return TNOCard(
            card_id=rel_id,
            title=meta[rel_id]["title"],
            rarity=clean_rarity,
            image_path=target_path,
            pack="community",
            faction=meta[rel_id]["faction"],
            quote=meta[rel_id]["quote"],
        )

    def get_collection(self, user_id: int, *, filter_key: str = "all") -> tuple[list[tuple[TNOCard, int]], dict[str, Any]]:
        """Return user's owned cards matching filter_key plus summary stats."""
        cards = self.scan_cards(pack="all")
        by_id = {c.card_id: c for c in cards}
        state = self._get_user_state(user_id)

        owned: list[tuple[TNOCard, int]] = []
        rarity_counts: dict[str, int] = {r.key: 0 for r in RARITIES}
        for cid, cnt in state.cards.items():
            card = by_id.get(cid)
            if card is None or cnt <= 0:
                continue
            rarity_counts[card.rarity] = rarity_counts.get(card.rarity, 0) + 1
            if filter_key == "top" and card.rarity not in _TOP_RARITIES:
                continue
            if filter_key in _KNOWN_PACKS and card.pack != filter_key:
                continue
            owned.append((card, cnt))

        owned.sort(key=lambda item: (-item[0].rarity_info.rank, item[0].pack, item[0].title.lower()))
        total_unique = sum(rarity_counts.values())
        stats = {
            "total_unique": total_unique,
            "catalog_size": len(cards),
            "total_rolls": state.total_rolls,
            "rarity_counts": rarity_counts,
        }
        return owned, stats


def format_roll_caption(result: RollResult) -> str:
    card = result.card
    r = card.rarity_info
    p = card.pack_info
    status_line = "✨ <b>НОВАЯ КАРТА В КОЛЛЕКЦИИ!</b>" if result.is_new else f"♻️ <b>Повтор</b> (всего: <b>x{result.count}</b>)"
    pity_note = " 🎯 <i>Гарант!</i>" if result.pity_triggered else ""
    lines = [
        f"{p.emoji} <b>{html.escape(p.title)}</b>  •  {r.emoji} <b>[{r.title.upper()}]</b>{pity_note}",
        f"🃏 <b>{html.escape(card.title)}</b>",
    ]
    if card.faction:
        lines.append(f"🏴 <i>{html.escape(card.faction)}</i>")
    if card.quote:
        lines.append(f"<blockquote>«{html.escape(card.quote)}»</blockquote>")
    lines.append(f"\n{status_line}")
    lines.append(f"🎒 Общая коллекция: <b>{result.total_unique}/{result.catalog_size}</b>")
    return "\n".join(lines)[:1024]


def format_collection_caption(
    card: TNOCard,
    count: int,
    *,
    index: int,
    total_filtered: int,
    stats: dict[str, Any],
    filter_key: str,
) -> str:
    r = card.rarity_info
    p = card.pack_info
    rc = stats["rarity_counts"]
    counts_bar = "  ".join(f"{info.emoji}{rc[info.key]}" for info in RARITIES)
    filter_label = _FILTER_LABELS.get(filter_key, "Все карты")
    lines = [
        f"🎒 <b>Коллекция HOI4</b> ({filter_label}: {index + 1}/{total_filtered})",
        f"Открыто: <b>{stats['total_unique']}/{stats['catalog_size']}</b> • Прокруток: <b>{stats['total_rolls']}</b>",
        counts_bar,
        "",
        f"{p.emoji} {p.short}  •  {r.emoji} <b>[{r.title}]</b> — <b>{html.escape(card.title)}</b> (<b>x{count}</b>)",
    ]
    if card.faction:
        lines.append(f"🏴 <i>{html.escape(card.faction)}</i>")
    if card.quote:
        lines.append(f"«{html.escape(card.quote)}»")
    return "\n".join(lines)[:1024]


def build_roll_keyboard(active_pack: str = "all", *, include_community: bool = False) -> InlineKeyboardMarkup:
    pack_buttons: list[InlineKeyboardButton] = []
    for p in PACKS:
        if p.key == "community" and not include_community:
            continue
        label = f"• {p.emoji} {p.short} •" if p.key == active_pack else f"{p.emoji} {p.short}"
        pack_buttons.append(InlineKeyboardButton(text=label, callback_data=f"tno:roll:{p.key}"))

    rows = [
        [
            InlineKeyboardButton(text="🎲 Прокрутить ещё", callback_data=f"tno:roll:{active_pack}"),
            InlineKeyboardButton(text="🎒 Коллекция", callback_data="tno:col:me:all:0"),
        ],
        pack_buttons[:4],
        pack_buttons[4:8],
    ]
    if len(pack_buttons) > 8:
        rows.append(pack_buttons[8:])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def build_collection_keyboard(
    owner_id: int,
    *,
    filter_key: str,
    index: int,
    total: int,
) -> InlineKeyboardMarkup:
    prev_idx = (index - 1) % total
    next_idx = (index + 1) % total
    rows: list[list[InlineKeyboardButton]] = []
    if total > 1:
        rows.append(
            [
                InlineKeyboardButton(text="◀️", callback_data=f"tno:col:{owner_id}:{filter_key}:{prev_idx}"),
                InlineKeyboardButton(text=f"{index + 1} / {total}", callback_data="tno:noop"),
                InlineKeyboardButton(text="▶️", callback_data=f"tno:col:{owner_id}:{filter_key}:{next_idx}"),
            ]
        )
    cur_idx = _COLLECTION_FILTERS.index(filter_key) if filter_key in _COLLECTION_FILTERS else 0
    next_filter = _COLLECTION_FILTERS[(cur_idx + 1) % len(_COLLECTION_FILTERS)]
    next_label = f"Фильтр: {_FILTER_LABELS[next_filter]}"
    rows.append(
        [
            InlineKeyboardButton(text=next_label, callback_data=f"tno:col:{owner_id}:{next_filter}:0"),
            InlineKeyboardButton(text="🎲 Крутить!", callback_data="tno:roll"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def register_card_handlers(router: Router, *, service: CardService) -> None:
    """Attach /drop, /tno, /tfr, /hoi4, /cards commands and callbacks onto router."""

    async def _send_roll(target: Message, *, user_id: int, pack: str | None = None) -> None:
        try:
            result = service.roll(user_id, pack=pack)
        except CardError as exc:
            await target.answer(str(exc), parse_mode=ParseMode.HTML)
            return

        has_comm = bool(service.scan_cards(pack="community"))
        await target.answer_photo(
            photo=FSInputFile(result.card.image_path),
            caption=format_roll_caption(result),
            parse_mode=ParseMode.HTML,
            reply_markup=build_roll_keyboard(result.active_pack, include_community=has_comm),
        )

    async def _send_or_edit_collection(
        message: Message,
        *,
        owner_id: int,
        filter_key: str,
        index: int,
        edit_in_place: bool,
    ) -> None:
        owned, stats = service.get_collection(owner_id, filter_key=filter_key)
        if not owned:
            cur_idx = _COLLECTION_FILTERS.index(filter_key) if filter_key in _COLLECTION_FILTERS else 0
            next_filter = _COLLECTION_FILTERS[(cur_idx + 1) % len(_COLLECTION_FILTERS)]
            if stats["total_unique"] > 0:
                empty_msg = f"В категории «{_FILTER_LABELS.get(filter_key, filter_key)}» пока нет открытых карт."
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(
                                text=f"Фильтр: {_FILTER_LABELS[next_filter]}",
                                callback_data=f"tno:col:{owner_id}:{next_filter}:0",
                            ),
                            InlineKeyboardButton(text="🎲 Крутить!", callback_data="tno:roll"),
                        ]
                    ]
                )
            else:
                empty_msg = "У вас пока нет ни одной карточки HOI4! Нажмите кнопку ниже или введите /drop."
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[[InlineKeyboardButton(text="🎲 Прокрутить карточку", callback_data="tno:roll")]]
                )
            await message.answer(empty_msg, reply_markup=kb)
            return

        safe_idx = index % len(owned)
        card, cnt = owned[safe_idx]
        caption = format_collection_caption(
            card,
            cnt,
            index=safe_idx,
            total_filtered=len(owned),
            stats=stats,
            filter_key=filter_key,
        )
        kb = build_collection_keyboard(owner_id, filter_key=filter_key, index=safe_idx, total=len(owned))

        if edit_in_place:
            try:
                await message.edit_media(
                    media=InputMediaPhoto(
                        media=FSInputFile(card.image_path),
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                    ),
                    reply_markup=kb,
                )
                return
            except TelegramBadRequest:
                pass

        await message.answer_photo(
            photo=FSInputFile(card.image_path),
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=kb,
        )

    @router.message(Command("drop", "roll", "gacha"))
    async def cmd_drop(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        pack = parse_pack_arg(command.args)
        await _send_roll(message, user_id=uid, pack=pack)

    @router.message(Command("tno"))
    async def cmd_tno(message: Message) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        await _send_roll(message, user_id=uid, pack="tno")

    @router.message(Command("tfr"))
    async def cmd_tfr(message: Message) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        await _send_roll(message, user_id=uid, pack="tfr")

    @router.message(Command("hoi4", "vanilla"))
    async def cmd_vanilla(message: Message) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        await _send_roll(message, user_id=uid, pack="vanilla")

    @router.message(Command("youtubers", "ythoi4", "memes"))
    async def cmd_youtubers(message: Message) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        await _send_roll(message, user_id=uid, pack="youtubers")

    @router.message(Command("eaw", "equestria"))
    async def cmd_eaw(message: Message) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        await _send_roll(message, user_id=uid, pack="eaw")

    @router.message(Command("redflood", "rf"))
    async def cmd_redflood(message: Message) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        await _send_roll(message, user_id=uid, pack="redflood")

    @router.message(Command("kaiserredux", "kx", "kaiserreich"))
    async def cmd_kaiserredux(message: Message) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        await _send_roll(message, user_id=uid, pack="kaiserredux")

    @router.message(Command("anime", "waifu", "larp"))
    async def cmd_anime(message: Message) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        await _send_roll(message, user_id=uid, pack="anime")

    @router.message(Command("community"))
    async def cmd_community(message: Message) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        await _send_roll(message, user_id=uid, pack="community")

    @router.message(Command("cards", "collection", "deck", "inv"))
    async def cmd_cards(message: Message, command: CommandObject) -> None:
        uid = message.from_user.id if message.from_user else message.chat.id
        arg_pack = parse_pack_arg(command.args)
        filter_key = arg_pack if arg_pack in _KNOWN_PACKS else "all"
        await _send_or_edit_collection(
            message,
            owner_id=uid,
            filter_key=filter_key,
            index=0,
            edit_in_place=False,
        )

    @router.callback_query(F.data.startswith("tno:roll"))
    async def handle_card_roll_callback(callback: CallbackQuery) -> None:
        if callback.message is None:
            return
        uid = callback.from_user.id if callback.from_user else callback.message.chat.id
        parts = (callback.data or "").split(":")
        req_pack = parts[2] if len(parts) >= 3 and parts[2] in PACK_BY_KEY else None
        try:
            result = service.roll(uid, pack=req_pack)
        except CardError as exc:
            await callback.answer(re.sub(r"<[^>]+>", "", str(exc)), show_alert=True)
            return

        has_comm = bool(service.scan_cards(pack="community"))
        await callback.answer(f"{result.card.rarity_info.emoji} {result.card.title}")
        await callback.message.answer_photo(
            photo=FSInputFile(result.card.image_path),
            caption=format_roll_caption(result),
            parse_mode=ParseMode.HTML,
            reply_markup=build_roll_keyboard(result.active_pack, include_community=has_comm),
        )

    @router.callback_query(F.data == "tno:noop")
    async def handle_card_noop(callback: CallbackQuery) -> None:
        await callback.answer()

    @router.callback_query(F.data.startswith("tno:col:"))
    async def handle_collection_callback(callback: CallbackQuery) -> None:
        if callback.message is None or not callback.data:
            return
        parts = callback.data.split(":")
        if len(parts) != 5:
            await callback.answer("Некорректные данные.", show_alert=True)
            return

        _, _, scope, filter_key, raw_idx = parts
        caller_id = callback.from_user.id if callback.from_user else callback.message.chat.id

        if scope == "me":
            owner_id = caller_id
            edit_in_place = False
        else:
            try:
                owner_id = int(scope)
            except ValueError:
                await callback.answer("Некорректный владелец.", show_alert=True)
                return
            if caller_id != owner_id:
                await callback.answer("Это чужой альбом — откройте свой кнопкой /cards.", show_alert=True)
                return
            edit_in_place = True

        try:
            idx = int(raw_idx)
        except ValueError:
            idx = 0

        safe_filter = filter_key if filter_key in _COLLECTION_FILTERS else "all"
        await callback.answer()
        await _send_or_edit_collection(
            callback.message,
            owner_id=owner_id,
            filter_key=safe_filter,
            index=idx,
            edit_in_place=edit_in_place,
        )
