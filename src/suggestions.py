from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
import html
import json
import logging
from pathlib import Path, PureWindowsPath
import re
import secrets
import time
from typing import Any

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    Message,
)

from .cards import CardService, RARITY_BY_KEY, TNOCard
from .config import BotConfig

logger = logging.getLogger(__name__)

_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}
_MAX_IMAGE_BYTES = 15 * 1024 * 1024
_MAX_TEXT_LEN = 700
_MAX_TITLE_LEN = 64
_MAX_ALBUM_IMAGES = 10
_ALBUM_DEBOUNCE_SEC = 0.7


class SuggestStates(StatesGroup):
    waiting_submission = State()


@dataclass(slots=True)
class SuggestionItem:
    suggestion_id: str
    author_id: int
    author_name: str
    text: str = ""
    image_path: str | None = None
    image_paths: list[str] = field(default_factory=list)
    status: str = "pending"
    created_at: float = 0.0
    reviewed_by: int | None = None
    reviewed_at: float | None = None
    rarity: str | None = None
    card_id: str | None = None
    card_ids: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        normalized_imgs: list[str] = []
        for raw in self.image_paths:
            s = str(raw).strip()
            if s and s not in normalized_imgs:
                normalized_imgs.append(s)
        if not normalized_imgs and self.image_path:
            normalized_imgs.append(str(self.image_path).strip())
        self.image_paths = normalized_imgs
        self.image_path = normalized_imgs[0] if normalized_imgs else None

        normalized_cards: list[str] = []
        for raw in self.card_ids:
            s = str(raw).strip()
            if s and s not in normalized_cards:
                normalized_cards.append(s)
        if not normalized_cards and self.card_id:
            normalized_cards.append(str(self.card_id).strip())
        self.card_ids = normalized_cards
        self.card_id = normalized_cards[0] if normalized_cards else None

    @property
    def has_image(self) -> bool:
        return bool(self.image_paths)

    @property
    def image_count(self) -> int:
        return len(self.image_paths)


@dataclass(slots=True)
class _PendingAlbum:
    first_message: Message
    messages: list[Message] = field(default_factory=list)
    explicit_text: str | None = None
    keep_waiting: bool = False
    state: FSMContext | None = None
    timer_task: asyncio.Task[None] | None = None


def _extract_card_title(text: str, *, fallback: str) -> str:
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned:
        return fallback[:_MAX_TITLE_LEN]
    first_line = (text or "").strip().splitlines()[0].strip()
    candidate = re.sub(r"\s+", " ", first_line) or cleaned
    if len(candidate) <= _MAX_TITLE_LEN:
        return candidate
    return candidate[: _MAX_TITLE_LEN - 1].rstrip() + "…"


class SuggestionService:
    """Persistent store and moderation workflow for user-submitted memes and ideas."""

    def __init__(
        self,
        *,
        config: BotConfig,
        card_service: CardService | None = None,
    ) -> None:
        self._config = config
        self._card_service = card_service
        self._dir = Path(config.suggestions_dir)
        self._state_file = self._dir / "suggestions_state.json"

    @property
    def suggestions_dir(self) -> Path:
        return self._dir

    @property
    def card_service(self) -> CardService | None:
        return self._card_service

    def _load_items(self) -> dict[str, SuggestionItem]:
        if not self._state_file.exists():
            return {}
        try:
            raw = json.loads(self._state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to load suggestions state: %s", exc)
            return {}

        items_raw = raw.get("items") if isinstance(raw, dict) else None
        if not isinstance(items_raw, dict):
            return {}

        items: dict[str, SuggestionItem] = {}
        for sug_id, entry in items_raw.items():
            if not isinstance(entry, dict):
                continue
            try:
                raw_paths = entry.get("image_paths")
                image_paths = (
                    [str(p) for p in raw_paths if p]
                    if isinstance(raw_paths, list)
                    else []
                )
                raw_card_ids = entry.get("card_ids")
                card_ids = (
                    [str(c) for c in raw_card_ids if c]
                    if isinstance(raw_card_ids, list)
                    else []
                )
                items[str(sug_id)] = SuggestionItem(
                    suggestion_id=str(entry.get("suggestion_id") or sug_id),
                    author_id=int(entry.get("author_id") or 0),
                    author_name=str(entry.get("author_name") or "Игрок"),
                    text=str(entry.get("text") or ""),
                    image_path=(
                        str(entry["image_path"])
                        if entry.get("image_path")
                        else None
                    ),
                    image_paths=image_paths,
                    status=str(entry.get("status") or "pending"),
                    created_at=float(entry.get("created_at") or 0.0),
                    reviewed_by=(
                        int(entry["reviewed_by"])
                        if entry.get("reviewed_by") is not None
                        else None
                    ),
                    reviewed_at=(
                        float(entry["reviewed_at"])
                        if entry.get("reviewed_at") is not None
                        else None
                    ),
                    rarity=(str(entry["rarity"]) if entry.get("rarity") else None),
                    card_id=(str(entry["card_id"]) if entry.get("card_id") else None),
                    card_ids=card_ids,
                )
            except (TypeError, ValueError):
                continue
        return items

    def _save_items(self, items: dict[str, SuggestionItem]) -> None:
        self._dir.mkdir(parents=True, exist_ok=True)
        payload: dict[str, Any] = {
            "items": {sug_id: asdict(item) for sug_id, item in items.items()},
        }
        tmp_path = self._state_file.with_suffix(".tmp")
        tmp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(self._state_file)

    def _new_unique_id(self, existing: dict[str, SuggestionItem]) -> str:
        for _ in range(16):
            sug_id = secrets.token_hex(4)
            if sug_id not in existing:
                return sug_id
        return f"{int(time.time())}_{secrets.token_hex(2)}"

    def reserve_image_path(self, suffix: str = ".jpg") -> tuple[str, Path]:
        """Generate a unique suggestion ID and destination image path."""
        self._dir.mkdir(parents=True, exist_ok=True)
        ext = suffix.lower() if suffix.lower() in _IMAGE_EXTENSIONS else ".jpg"
        sug_id = self._new_unique_id(self._load_items())
        return sug_id, self._dir / f"{sug_id}{ext}"

    def reserve_image_paths(self, suffixes: Sequence[str]) -> tuple[str, list[Path]]:
        """Generate one suggestion ID and destination paths for a multi-image batch."""
        self._dir.mkdir(parents=True, exist_ok=True)
        sug_id = self._new_unique_id(self._load_items())
        paths: list[Path] = []
        for idx, suffix in enumerate(suffixes, start=1):
            ext = suffix.lower() if suffix.lower() in _IMAGE_EXTENSIONS else ".jpg"
            name = f"{sug_id}{ext}" if len(suffixes) == 1 else f"{sug_id}_{idx}{ext}"
            paths.append(self._dir / name)
        return sug_id, paths

    def _normalize_stored_image_path(self, raw: Path | str) -> str:
        raw_str = str(raw).strip()
        if not raw_str:
            return ""
        candidate = Path(raw_str)
        if not candidate.is_absolute():
            return raw_str
        try:
            rel = candidate.resolve().relative_to(self._dir.resolve())
            return rel.as_posix()
        except ValueError:
            return raw_str

    def add_submission(
        self,
        *,
        author_id: int,
        author_name: str,
        text: str = "",
        image_path: Path | str | None = None,
        image_paths: Sequence[Path | str] | None = None,
        suggestion_id: str | None = None,
    ) -> SuggestionItem:
        clean_text = (text or "").strip()[:_MAX_TEXT_LEN]
        normalized_paths: list[str] = []
        if image_paths is not None:
            normalized_paths = [
                norm
                for p in image_paths
                if p and (norm := self._normalize_stored_image_path(p))
            ]
        elif image_path:
            norm = self._normalize_stored_image_path(image_path)
            if norm:
                normalized_paths = [norm]

        if not clean_text and not normalized_paths:
            raise ValueError("Предложение не может быть пустым.")

        items = self._load_items()
        sug_id = suggestion_id or self._new_unique_id(items)
        while sug_id in items:
            sug_id = secrets.token_hex(4)

        item = SuggestionItem(
            suggestion_id=sug_id,
            author_id=int(author_id),
            author_name=(author_name or "Игрок").strip() or "Игрок",
            text=clean_text,
            image_path=normalized_paths[0] if normalized_paths else None,
            image_paths=normalized_paths,
            status="pending",
            created_at=time.time(),
        )
        items[sug_id] = item
        self._save_items(items)
        return item

    def get(self, sug_id: str) -> SuggestionItem | None:
        return self._load_items().get(sug_id)

    def resolve_image_paths(self, item: SuggestionItem) -> list[Path]:
        paths: list[Path] = []
        for raw in item.image_paths:
            raw_str = str(raw).strip()
            if not raw_str:
                continue
            path = Path(raw_str)
            if not path.is_absolute():
                candidate = self._dir / path
                if candidate.is_file():
                    paths.append(candidate)
                continue
            if path.is_file():
                paths.append(path)
                continue
            # Fallback for stale absolute paths after moving/syncing the project folder
            fallback_name = PureWindowsPath(raw_str).name
            if fallback_name:
                fallback = self._dir / fallback_name
                if fallback.is_file():
                    paths.append(fallback)
        return paths

    def resolve_image_path(self, item: SuggestionItem) -> Path | None:
        paths = self.resolve_image_paths(item)
        return paths[0] if paths else None

    def list_pending(self) -> list[SuggestionItem]:
        items = [
            item
            for item in self._load_items().values()
            if item.status == "pending"
        ]
        items.sort(key=lambda item: item.created_at)
        return items

    def count_pending(self) -> int:
        return len(self.list_pending())

    def approve_many(
        self,
        sug_id: str,
        *,
        rarity: str = "common",
        reviewer_id: int | None = None,
    ) -> tuple[SuggestionItem, list[TNOCard]]:
        items = self._load_items()
        item = items.get(sug_id)
        if item is None:
            raise KeyError(f"Предложение #{sug_id} не найдено.")
        if item.status != "pending":
            raise ValueError(f"Предложение #{sug_id} уже обработано ({item.status}).")

        promoted_cards: list[TNOCard] = []
        img_paths = self.resolve_image_paths(item)
        normalized_rarity = rarity if rarity in RARITY_BY_KEY else "common"

        if img_paths and self._card_service is not None:
            base_title = _extract_card_title(
                item.text,
                fallback=f"Мем от {item.author_name}",
            )
            total = len(img_paths)
            for idx, img_path in enumerate(img_paths, start=1):
                if total == 1:
                    card_title = base_title
                    card_hint = f"sug_{item.suggestion_id}"
                else:
                    suffix_tag = f" ({idx}/{total})"
                    prefix = base_title[: max(1, _MAX_TITLE_LEN - len(suffix_tag))].rstrip()
                    card_title = f"{prefix}{suffix_tag}"
                    card_hint = f"sug_{item.suggestion_id}_{idx}"
                promoted_cards.append(
                    self._card_service.add_community_card(
                        img_path,
                        rarity=normalized_rarity,
                        title=card_title,
                        author_name=item.author_name,
                        card_id_hint=card_hint,
                    )
                )
            item.card_ids = [c.card_id for c in promoted_cards]
            item.card_id = promoted_cards[0].card_id if promoted_cards else None
            item.rarity = normalized_rarity
        elif img_paths:
            item.rarity = normalized_rarity

        item.status = "approved"
        item.reviewed_by = reviewer_id
        item.reviewed_at = time.time()
        items[sug_id] = item
        self._save_items(items)
        return item, promoted_cards

    def approve(
        self,
        sug_id: str,
        *,
        rarity: str = "common",
        reviewer_id: int | None = None,
    ) -> tuple[SuggestionItem, TNOCard | None]:
        item, cards = self.approve_many(sug_id, rarity=rarity, reviewer_id=reviewer_id)
        return item, (cards[0] if cards else None)

    def reject(
        self,
        sug_id: str,
        *,
        reviewer_id: int | None = None,
    ) -> SuggestionItem:
        items = self._load_items()
        item = items.get(sug_id)
        if item is None:
            raise KeyError(f"Предложение #{sug_id} не найдено.")
        if item.status != "pending":
            raise ValueError(f"Предложение #{sug_id} уже обработано ({item.status}).")

        item.status = "rejected"
        item.reviewed_by = reviewer_id
        item.reviewed_at = time.time()
        items[sug_id] = item
        self._save_items(items)
        return item


def build_cancel_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Отмена", callback_data="sug:cancel")]
        ]
    )


def build_session_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Готово", callback_data="sug:done"),
                InlineKeyboardButton(text="❌ Закрыть", callback_data="sug:cancel"),
            ]
        ]
    )


def build_moderation_keyboard(
    sug_id: str,
    *,
    has_image: bool,
) -> InlineKeyboardMarkup:
    if has_image:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(
                        text="⚪ Обычная",
                        callback_data=f"sug:ok:{sug_id}:common",
                    ),
                    InlineKeyboardButton(
                        text="🔵 Редкая",
                        callback_data=f"sug:ok:{sug_id}:rare",
                    ),
                    InlineKeyboardButton(
                        text="🟣 Эпик",
                        callback_data=f"sug:ok:{sug_id}:epic",
                    ),
                ],
                [
                    InlineKeyboardButton(
                        text="🟡 Лег.",
                        callback_data=f"sug:ok:{sug_id}:legendary",
                    ),
                    InlineKeyboardButton(
                        text="🔴 Миф.",
                        callback_data=f"sug:ok:{sug_id}:mythic",
                    ),
                    InlineKeyboardButton(
                        text="❌ Отклонить",
                        callback_data=f"sug:no:{sug_id}",
                    ),
                ],
            ]
        )

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="✅ Принять идею",
                    callback_data=f"sug:ok:{sug_id}:idea",
                ),
                InlineKeyboardButton(
                    text="❌ Отклонить",
                    callback_data=f"sug:no:{sug_id}",
                ),
            ]
        ]
    )


def build_next_pending_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="⏭ Следующая заявка", callback_data="sug:next")]
        ]
    )


def format_suggestion_text(
    item: SuggestionItem,
    *,
    pending_total: int | None = None,
) -> str:
    safe_id = html.escape(item.suggestion_id)
    safe_author = html.escape(item.author_name)
    if item.image_count > 1:
        kind_label = f"Альбом ({item.image_count} картинок) для пака «💡 Предложка»"
    elif item.has_image and item.text:
        kind_label = "Картинка + текст"
    elif item.has_image:
        kind_label = "Картинка для пака «💡 Предложка»"
    else:
        kind_label = "Текстовая идея"

    lines = [
        f"💡 <b>Предложка #{safe_id}</b>",
        f"👤 Автор: {safe_author} (<code>{item.author_id}</code>)",
        f"📦 Тип: {kind_label}",
    ]
    if item.text:
        lines.append(f"💬 Текст: <i>{html.escape(item.text)}</i>")
    if pending_total is not None:
        lines.append(f"📬 В очереди на проверку: <b>{pending_total}</b>")
    if item.image_count > 1:
        lines.append(
            f"\nВыбери редкость, чтобы добавить все {item.image_count} картинок в пак игроков, или отклони:"
        )
    elif item.has_image:
        lines.append("\nВыбери редкость, чтобы добавить картинку в пак игроков, или отклони:")
    else:
        lines.append("\nПринять текстовую идею или отклонить:")
    return "\n".join(lines)


def _format_author_name(message: Message) -> str:
    user = message.from_user
    if user is None:
        return "Аноним"
    if user.username:
        return f"@{user.username}"
    parts = [p for p in (user.first_name, user.last_name) if p]
    return " ".join(parts) if parts else f"User {user.id}"


def _is_admin(user_id: int | None, config: BotConfig) -> bool:
    return user_id is not None and user_id in config.admin_user_ids


def _pick_image_source(message: Message) -> tuple[Any, str] | None:
    """Return (telegram_file_obj, extension) if the message has a valid image."""
    if message.photo:
        return message.photo[-1], ".jpg"
    doc = message.document
    if doc is not None:
        mime = (doc.mime_type or "").lower()
        name_suffix = Path(doc.file_name or "").suffix.lower()
        if mime.startswith("image/") or name_suffix in _IMAGE_EXTENSIONS:
            if doc.file_size and doc.file_size > _MAX_IMAGE_BYTES:
                raise ValueError("Картинка слишком большая (максимум 15 МБ).")
            ext = name_suffix if name_suffix in _IMAGE_EXTENSIONS else ".jpg"
            return doc, ext
        raise ValueError("Можно отправлять только картинки (JPG, PNG, WEBP) или текст.")
    return None


def _pick_non_command_text(candidates: Sequence[str]) -> str:
    for candidate in candidates:
        stripped = candidate.strip()
        if stripped and not stripped.startswith("/"):
            return stripped
    return ""


async def _extract_submission_payload(
    message: Message,
    *,
    service: SuggestionService,
    explicit_text: str | None = None,
) -> tuple[str, list[Path], str | None]:
    """Extract (text, saved_image_paths, sug_id) from a single message or its reply target."""
    img_source = _pick_image_source(message)
    reply = message.reply_to_message
    if img_source is None and reply is not None:
        try:
            img_source = _pick_image_source(reply)
        except ValueError:
            img_source = None

    text_candidates = [
        explicit_text or "",
        message.caption or "",
        message.text or "",
    ]
    if reply is not None:
        text_candidates.extend([reply.caption or "", reply.text or ""])

    chosen_text = _pick_non_command_text(text_candidates)
    if img_source is None and not chosen_text:
        return "", [], None

    sug_id: str | None = None
    saved_paths: list[Path] = []
    if img_source is not None:
        file_obj, ext = img_source
        sug_id, dest_path = service.reserve_image_path(ext)
        if message.bot is not None:
            await message.bot.download(file_obj, destination=dest_path)
            if dest_path.exists() and dest_path.stat().st_size > _MAX_IMAGE_BYTES:
                dest_path.unlink(missing_ok=True)
                raise ValueError("Картинка слишком большая (максимум 15 МБ).")
            saved_paths.append(dest_path)

    return chosen_text, saved_paths, sug_id


async def _extract_album_payload(
    messages: Sequence[Message],
    *,
    service: SuggestionService,
    explicit_text: str | None = None,
) -> tuple[str, list[Path], str | None]:
    """Download all valid images in a Telegram media group as one batch."""
    sources: list[tuple[Message, Any, str]] = []
    text_candidates: list[str] = [explicit_text or ""]

    for msg in messages:
        if msg.caption:
            text_candidates.append(msg.caption)
        if msg.text:
            text_candidates.append(msg.text)
        try:
            picked = _pick_image_source(msg)
        except ValueError:
            picked = None
        if picked is not None and len(sources) < _MAX_ALBUM_IMAGES:
            sources.append((msg, picked[0], picked[1]))

    chosen_text = _pick_non_command_text(text_candidates)
    if not sources:
        return chosen_text, [], None

    sug_id, dest_paths = service.reserve_image_paths([ext for _, _, ext in sources])
    saved_paths: list[Path] = []
    for (msg, file_obj, _), dest_path in zip(sources, dest_paths):
        if msg.bot is None:
            continue
        await msg.bot.download(file_obj, destination=dest_path)
        if dest_path.exists() and dest_path.stat().st_size > _MAX_IMAGE_BYTES:
            dest_path.unlink(missing_ok=True)
            continue
        if dest_path.exists():
            saved_paths.append(dest_path)

    return chosen_text, saved_paths, sug_id


async def _send_suggestion_for_review(
    *,
    bot: Any,
    chat_id: int,
    item: SuggestionItem,
    service: SuggestionService,
    pending_total: int | None = None,
) -> None:
    caption = format_suggestion_text(item, pending_total=pending_total)
    keyboard = build_moderation_keyboard(item.suggestion_id, has_image=item.has_image)
    img_paths = service.resolve_image_paths(item)
    if len(img_paths) == 1:
        await bot.send_photo(
            chat_id=chat_id,
            photo=FSInputFile(img_paths[0]),
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    elif len(img_paths) > 1:
        for idx in range(0, len(img_paths), 10):
            chunk = img_paths[idx : idx + 10]
            media = [InputMediaPhoto(media=FSInputFile(p)) for p in chunk]
            await bot.send_media_group(chat_id=chat_id, media=media)
        await bot.send_message(
            chat_id=chat_id,
            text=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )
    else:
        await bot.send_message(
            chat_id=chat_id,
            text=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=keyboard,
        )


async def _finalize_submission(
    message: Message,
    *,
    service: SuggestionService,
    config: BotConfig,
    text: str,
    image_paths: Sequence[Path],
    suggestion_id: str | None,
    keep_waiting: bool = False,
    state: FSMContext | None = None,
) -> None:
    author_id = message.from_user.id if message.from_user else 0
    author_name = _format_author_name(message)
    item = service.add_submission(
        author_id=author_id,
        author_name=author_name,
        text=text,
        image_paths=image_paths,
        suggestion_id=suggestion_id,
    )

    session_markup: InlineKeyboardMarkup | None = None
    session_note = ""
    if keep_waiting and item.has_image and state is not None:
        data = await state.get_data()
        batch_submissions = int(data.get("batch_submissions", 0)) + 1
        batch_images = int(data.get("batch_images", 0)) + item.image_count
        await state.update_data(
            batch_submissions=batch_submissions,
            batch_images=batch_images,
        )
        session_markup = build_session_keyboard()
        session_note = (
            f"\n\n📥 <i>Всего за этот заход: {batch_images} карт.</i> "
            "Можешь отправить ещё картинки (по одной или альбомом), либо нажми <b>«✅ Готово»</b> (/done)."
        )

    if config.suggest_auto_approve:
        approved_item, promoted_cards = service.approve_many(
            item.suggestion_id,
            rarity="common",
            reviewer_id=0,
        )
        if promoted_cards:
            r_info = promoted_cards[0].rarity_info
            if len(promoted_cards) == 1:
                card = promoted_cards[0]
                await message.answer(
                    f"✅ Мем <b>#{html.escape(approved_item.suggestion_id)}</b> сразу добавлен в пак "
                    f"<b>💡 Предложка</b>!\n"
                    f"Название: <b>{html.escape(card.title)}</b>\n"
                    f"Редкость: {r_info.emoji} {r_info.title}\n"
                    f"Крутить карточки игроков: /community{session_note}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=session_markup,
                )
            else:
                await message.answer(
                    f"✅ Альбом <b>#{html.escape(approved_item.suggestion_id)}</b> ({len(promoted_cards)} карт.) "
                    f"сразу добавлен в пак <b>💡 Предложка</b>!\n"
                    f"Редкость: {r_info.emoji} {r_info.title}\n"
                    f"Крутить карточки игроков: /community{session_note}",
                    parse_mode=ParseMode.HTML,
                    reply_markup=session_markup,
                )
            return
        await message.answer(
            f"✅ Идея <b>#{html.escape(approved_item.suggestion_id)}</b> сохранена!",
            parse_mode=ParseMode.HTML,
        )
        return

    notified = 0
    if message.bot is not None:
        for admin_id in config.admin_user_ids:
            try:
                await _send_suggestion_for_review(
                    bot=message.bot,
                    chat_id=admin_id,
                    item=item,
                    service=service,
                )
                notified += 1
            except Exception as exc:
                logger.warning("Failed to notify admin %s about suggestion %s: %s", admin_id, item.suggestion_id, exc)

    if item.image_count > 1:
        kind_hint = (
            f"Получено картинок: <b>{item.image_count}</b>. "
            "После одобрения они попадут в пак карточек <b>💡 Предложка</b> (/community)."
        )
    elif item.has_image:
        kind_hint = "После одобрения она попадёт в пак карточек <b>💡 Предложка</b> (/community)."
    else:
        kind_hint = "Админ рассмотрит её через /review."

    extra = "" if notified > 0 else "\n<i>Заявка сохранена в очередь модерации (/review).</i>"
    await message.answer(
        f"✅ Отправлено в предложку (<b>#{html.escape(item.suggestion_id)}</b>)!\n"
        f"{kind_hint}{extra}{session_note}",
        parse_mode=ParseMode.HTML,
        reply_markup=session_markup,
    )


def register_suggest_handlers(
    router: Router,
    *,
    service: SuggestionService,
    config: BotConfig,
) -> None:
    """Register user suggestion submission (single/multi-image) and admin moderation handlers."""
    pending_albums: dict[tuple[int, int, str], _PendingAlbum] = {}

    def _album_key(message: Message) -> tuple[int, int, str] | None:
        if not message.media_group_id:
            return None
        uid = message.from_user.id if message.from_user else 0
        return (message.chat.id, uid, str(message.media_group_id))

    def _schedule_album_flush(key: tuple[int, int, str], album: _PendingAlbum) -> None:
        if album.timer_task is not None and not album.timer_task.done():
            album.timer_task.cancel()

        async def _flush() -> None:
            try:
                await asyncio.sleep(_ALBUM_DEBOUNCE_SEC)
            except asyncio.CancelledError:
                return

            active = pending_albums.pop(key, None)
            if active is None:
                return

            try:
                text, saved_paths, sug_id = await _extract_album_payload(
                    active.messages,
                    service=service,
                    explicit_text=active.explicit_text,
                )
            except ValueError as exc:
                await active.first_message.answer(
                    f"⚠️ {html.escape(str(exc))}",
                    parse_mode=ParseMode.HTML,
                )
                return

            if not saved_paths and not text:
                await active.first_message.answer(
                    "Не удалось получить картинки из альбома. Попробуй JPG/PNG/WEBP до 15 МБ.",
                )
                return

            if not active.keep_waiting and active.state is not None:
                await active.state.clear()

            await _finalize_submission(
                active.first_message,
                service=service,
                config=config,
                text=text,
                image_paths=saved_paths,
                suggestion_id=sug_id,
                keep_waiting=active.keep_waiting,
                state=active.state,
            )

        album.timer_task = asyncio.create_task(_flush())

    def _enqueue_album_message(
        message: Message,
        *,
        explicit_text: str | None = None,
        keep_waiting: bool = False,
        state: FSMContext | None = None,
    ) -> None:
        key = _album_key(message)
        if key is None:
            return
        album = pending_albums.get(key)
        if album is None:
            album = _PendingAlbum(
                first_message=message,
                messages=[message],
                explicit_text=explicit_text,
                keep_waiting=keep_waiting,
                state=state,
            )
            pending_albums[key] = album
        else:
            album.messages.append(message)
            if explicit_text and not album.explicit_text:
                album.explicit_text = explicit_text
        _schedule_album_flush(key, album)

    @router.message(Command("suggest", "predlozhka", "idea"))
    async def handle_suggest_command(
        message: Message,
        command: CommandObject,
        state: FSMContext,
    ) -> None:
        explicit_text = (command.args or "").strip() if command.args else None

        if message.media_group_id:
            # Register synchronously before any await so sibling album updates attach cleanly.
            _enqueue_album_message(
                message,
                explicit_text=explicit_text,
                keep_waiting=False,
                state=state,
            )
            return

        try:
            text, img_paths, sug_id = await _extract_submission_payload(
                message,
                service=service,
                explicit_text=explicit_text,
            )
        except ValueError as exc:
            await message.answer(f"⚠️ {html.escape(str(exc))}", parse_mode=ParseMode.HTML)
            return

        if img_paths or text:
            await state.clear()
            await _finalize_submission(
                message,
                service=service,
                config=config,
                text=text,
                image_paths=img_paths,
                suggestion_id=sug_id,
            )
            return

        await state.set_state(SuggestStates.waiting_submission)
        await state.update_data(batch_submissions=0, batch_images=0)
        await message.answer(
            "💡 <b>Раздел «Предложка»</b>\n\n"
            "Пришли следующим сообщением:\n"
            "• <b>Одну или сразу несколько картинок / мемов</b> — можно альбомом (до 10 фото сразу) "
            "или кидать по одной подряд (подпись станет названием карточки)\n"
            "• или <b>текстовую идею</b> для нового мема, скороговорки или карточки.\n\n"
            "Когда закончишь отправлять картинки, нажми <b>«✅ Готово»</b> или отправь /done.\n"
            "<i>Для отмены нажми «❌ Отмена» или отправь /cancel.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=build_cancel_keyboard(),
        )

    @router.message(Command("done", "finish"))
    async def handle_done_command(message: Message, state: FSMContext) -> None:
        current = await state.get_state()
        if current != SuggestStates.waiting_submission.state:
            return
        data = await state.get_data()
        total_images = int(data.get("batch_images", 0))
        await state.clear()
        if total_images > 0:
            await message.answer(
                f"🎉 Предложка закрыта! Отправлено картинок: <b>{total_images}</b>.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await message.answer("Режим предложки закрыт.")

    @router.message(Command("cancel"))
    async def handle_cancel_command(message: Message, state: FSMContext) -> None:
        current = await state.get_state()
        if current is None:
            return
        data = await state.get_data()
        total_images = int(data.get("batch_images", 0))
        await state.clear()
        if total_images > 0:
            await message.answer(
                f"Режим предложки закрыт (уже принятые {total_images} карт. сохранены)."
            )
        else:
            await message.answer("Отправка в предложку отменена.")

    @router.message(
        F.media_group_id,
        lambda msg: _album_key(msg) in pending_albums,
    )
    async def handle_album_continuation(message: Message) -> None:
        _enqueue_album_message(message)

    @router.message(SuggestStates.waiting_submission, ~F.text.startswith("/"))
    async def handle_waiting_submission(message: Message, state: FSMContext) -> None:
        if message.media_group_id:
            _enqueue_album_message(
                message,
                keep_waiting=True,
                state=state,
            )
            return

        try:
            text, img_paths, sug_id = await _extract_submission_payload(
                message,
                service=service,
            )
        except ValueError as exc:
            await message.answer(
                f"⚠️ {html.escape(str(exc))}\nПопробуй ещё раз или нажми «Отмена».",
                parse_mode=ParseMode.HTML,
                reply_markup=build_cancel_keyboard(),
            )
            return

        if not img_paths and not text:
            await message.answer(
                "Отправь картинку (JPG/PNG/WEBP), альбом или текст идеи, либо нажми «Отмена».",
                reply_markup=build_cancel_keyboard(),
            )
            return

        if img_paths:
            await _finalize_submission(
                message,
                service=service,
                config=config,
                text=text,
                image_paths=img_paths,
                suggestion_id=sug_id,
                keep_waiting=True,
                state=state,
            )
            return

        await state.clear()
        await _finalize_submission(
            message,
            service=service,
            config=config,
            text=text,
            image_paths=[],
            suggestion_id=sug_id,
        )

    @router.message(Command("review", "suggestions", "mod"))
    async def handle_review_command(message: Message) -> None:
        uid = message.from_user.id if message.from_user else None
        if not config.admin_user_ids:
            await message.answer(
                "🔐 <b>Админы предложки ещё не настроены.</b>\n\n"
                f"Твой Telegram ID: <code>{uid}</code>\n"
                f"Добавь в <code>.env</code> строку:\n"
                f"<code>ADMIN_USER_IDS={uid}</code>\n"
                "и перезапусти бота — после этого заработает модерация /review и уведомления.",
                parse_mode=ParseMode.HTML,
            )
            return

        if not _is_admin(uid, config):
            await message.answer("⛔ Команда /review доступна только администраторам предложки.")
            return

        pending = service.list_pending()
        if not pending:
            await message.answer("📭 Очередь предложки пуста — новых заявок нет.")
            return

        if message.bot is not None:
            await _send_suggestion_for_review(
                bot=message.bot,
                chat_id=message.chat.id,
                item=pending[0],
                service=service,
                pending_total=len(pending),
            )

    @router.callback_query(F.data.startswith("sug:"))
    async def handle_suggest_callback(
        callback: CallbackQuery,
        state: FSMContext,
    ) -> None:
        data = callback.data or ""
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""

        if action == "done":
            fsm_data = await state.get_data()
            total_images = int(fsm_data.get("batch_images", 0))
            await state.clear()
            await callback.answer("Готово!")
            if callback.message is not None:
                msg_text = (
                    f"🎉 Предложка закрыта! Отправлено картинок: <b>{total_images}</b>."
                    if total_images > 0
                    else "Режим предложки закрыт."
                )
                try:
                    await callback.message.edit_reply_markup(reply_markup=None)
                except TelegramBadRequest:
                    pass
                await callback.message.answer(msg_text, parse_mode=ParseMode.HTML)
            return

        if action == "cancel":
            fsm_data = await state.get_data()
            total_images = int(fsm_data.get("batch_images", 0))
            await state.clear()
            await callback.answer("Закрыто")
            if callback.message is not None:
                close_text = (
                    f"Режим предложки закрыт (уже принятые {total_images} карт. сохранены)."
                    if total_images > 0
                    else "Отправка в предложку отменена."
                )
                try:
                    await callback.message.edit_text(close_text)
                except TelegramBadRequest:
                    pass
            return

        uid = callback.from_user.id if callback.from_user else None
        if not _is_admin(uid, config):
            await callback.answer("Только админ может модерировать предложку.", show_alert=True)
            return

        if action == "next":
            pending = service.list_pending()
            if not pending:
                await callback.answer("Очередь пуста!")
                if callback.message is not None:
                    await callback.message.answer("📭 Очередь предложки пуста.")
                return
            await callback.answer()
            if callback.message is not None and callback.bot is not None:
                await _send_suggestion_for_review(
                    bot=callback.bot,
                    chat_id=callback.message.chat.id,
                    item=pending[0],
                    service=service,
                    pending_total=len(pending),
                )
            return

        if action == "ok" and len(parts) >= 4:
            sug_id = parts[2]
            rarity = parts[3]
            try:
                item, promoted_cards = service.approve_many(
                    sug_id,
                    rarity=rarity,
                    reviewer_id=uid,
                )
            except (KeyError, ValueError) as exc:
                await callback.answer(str(exc), show_alert=True)
                return

            remaining = service.count_pending()
            next_markup = build_next_pending_keyboard() if remaining > 0 else None

            if len(promoted_cards) == 1:
                promoted = promoted_cards[0]
                r_info = promoted.rarity_info
                verdict_html = (
                    f"✅ <b>Предложка #{html.escape(item.suggestion_id)} одобрена!</b>\n"
                    f"🃏 Карточка: <b>{html.escape(promoted.title)}</b>\n"
                    f"✨ Редкость: {r_info.emoji} {r_info.title}\n"
                    f"📦 Пак: 💡 Предложка (/community)"
                )
                author_msg = (
                    f"🎉 Твой мем <b>#{html.escape(item.suggestion_id)}</b> одобрен и добавлен "
                    f"в пак карточек <b>💡 Предложка</b>!\n"
                    f"🃏 <b>{html.escape(promoted.title)}</b> ({r_info.emoji} {r_info.title})\n"
                    f"Выбить её можно командой /community"
                )
            elif len(promoted_cards) > 1:
                r_info = promoted_cards[0].rarity_info
                verdict_html = (
                    f"✅ <b>Предложка #{html.escape(item.suggestion_id)} одобрена!</b>\n"
                    f"🃏 Добавлено карточек: <b>{len(promoted_cards)}</b>\n"
                    f"✨ Редкость: {r_info.emoji} {r_info.title}\n"
                    f"📦 Пак: 💡 Предложка (/community)"
                )
                author_msg = (
                    f"🎉 Твои мемы из заявки <b>#{html.escape(item.suggestion_id)}</b> "
                    f"(<b>{len(promoted_cards)} шт.</b>) одобрены и добавлены в пак <b>💡 Предложка</b> "
                    f"({r_info.emoji} {r_info.title})!\n"
                    f"Крутить их можно командой /community"
                )
            else:
                verdict_html = (
                    f"✅ <b>Идея #{html.escape(item.suggestion_id)} одобрена!</b>\n"
                    f"👤 Автор: {html.escape(item.author_name)}\n"
                    f"💬 <i>{html.escape(item.text or 'без текста')}</i>"
                )
                author_msg = (
                    f"✅ Твоя идея <b>#{html.escape(item.suggestion_id)}</b> понравилась админу и принята!"
                )

            await callback.answer("Одобрено!")
            await _update_moderation_message(
                callback.message,
                verdict_html=verdict_html,
                reply_markup=next_markup,
            )
            if callback.bot is not None and item.author_id:
                try:
                    await callback.bot.send_message(
                        chat_id=item.author_id,
                        text=author_msg,
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass
            return

        if action == "no" and len(parts) >= 3:
            sug_id = parts[2]
            try:
                item = service.reject(sug_id, reviewer_id=uid)
            except (KeyError, ValueError) as exc:
                await callback.answer(str(exc), show_alert=True)
                return

            remaining = service.count_pending()
            next_markup = build_next_pending_keyboard() if remaining > 0 else None
            verdict_html = (
                f"❌ <b>Предложка #{html.escape(item.suggestion_id)} отклонена.</b>\n"
                f"👤 Автор: {html.escape(item.author_name)}"
            )
            await callback.answer("Отклонено")
            await _update_moderation_message(
                callback.message,
                verdict_html=verdict_html,
                reply_markup=next_markup,
            )
            if callback.bot is not None and item.author_id:
                try:
                    await callback.bot.send_message(
                        chat_id=item.author_id,
                        text=f"❌ Заявка <b>#{html.escape(item.suggestion_id)}</b> в предложку была отклонена модератором.",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass
            return

        await callback.answer("Неизвестное действие", show_alert=True)


async def _update_moderation_message(
    message: Any,
    *,
    verdict_html: str,
    reply_markup: InlineKeyboardMarkup | None,
) -> None:
    if message is None:
        return
    try:
        if message.photo:
            await message.edit_caption(
                caption=verdict_html,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
        else:
            await message.edit_text(
                text=verdict_html,
                parse_mode=ParseMode.HTML,
                reply_markup=reply_markup,
            )
    except TelegramBadRequest:
        pass
