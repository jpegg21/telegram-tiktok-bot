from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import html
import json
import logging
from pathlib import Path
import random
import time

from aiogram import Bot, F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .config import BotConfig
from .promo import append_ad_to_caption

logger = logging.getLogger(__name__)

VALID_TWISTER_MODES = ("arm", "heb", "mix")
_MODE_LABELS = {
    "arm": "🇦🇲 Арм",
    "heb": "🇮🇱 Евр",
    "mix": "🎲 Оба",
}
_ARM_ALIASES = {"arm", "am", "armenian", "арм", "армянская", "армянский"}
_HEB_ALIASES = {"heb", "he", "il", "hebrew", "jew", "jewish", "евр", "еврейская", "иврит"}
_MIX_ALIASES = {"mix", "all", "both", "random", "оба", "случайная", "микс"}


@dataclass(frozen=True, slots=True)
class TongueTwister:
    language: str  # "arm" | "heb"
    text: str
    pronunciation: str
    translation: str
    focus_sound: str
    is_generated: bool = False

    @property
    def armenian(self) -> str:
        return self.text


ArmenianTwister = TongueTwister


_ARMENIAN_CLASSICS: tuple[TongueTwister, ...] = (
    TongueTwister(
        language="arm",
        text="Կար–չկար մի գաճաճ արջ կար, այդ գաճաճ արջի աջ աչքը չկար։",
        pronunciation="Кар-чкар ми гатчатч арч кар, айт гатчатч арчи ач ачкэ чкар.",
        translation="Жил-был один карликовый медведь, у этого карликового медведя не было правого глаза.",
        focus_sound="Ճ / Չ",
    ),
    TongueTwister(
        language="arm",
        text="Ծիտը ծովից ջուր բերեց իր ճուտին ծարավ, ծառի ճյուղից ճուտը տեսավ, ճիկ-ճիկ արավ։",
        pronunciation="Цитэ цовиц джур берец ир тчутин царав, цари тчюхиц тчутэ тесав, тчик-тчик арав.",
        translation="Птичка принесла из моря воды жаждущему птенцу, птенец увидел её с ветки и зачирикал.",
        focus_sound="Ծ / Ճ",
    ),
    TongueTwister(
        language="arm",
        text="Ցոլակը ցատկեց ցից ցանկապատից, ցանկապատը ցնցվեց Ցոլակի ցատկից։",
        pronunciation="Цолакэ цаткец циц цанкапатиц, цанкапатэ цнцвец Цолаки цаткиц.",
        translation="Цолак перепрыгнул через острый забор, забор затрясся от прыжка Цолака.",
        focus_sound="Ց",
    ),
    TongueTwister(
        language="arm",
        text="Փայտփորիկը փորեց փայտի փտած փորը։",
        pronunciation="Пайтпорикэ порец пайти птац порэ.",
        translation="Дятел долбил гнилое дупло дерева.",
        focus_sound="Փ",
    ),
    TongueTwister(
        language="arm",
        text="Մուկ թողեմ ձուկ ուտեմ, ձուկ թողեմ մուկ ուտեմ։",
        pronunciation="Мук тохэм дзук утэм, дзук тохэм мук утэм.",
        translation="Оставлю мышку — поем рыбу, оставлю рыбу — поем мышку.",
        focus_sound="Մ / Ձ / Կ",
    ),
    TongueTwister(
        language="arm",
        text="Մկրատը տու՛ր Մկրտիչին, թող մտրակը մկրատով կտրի։",
        pronunciation="Мкратэ тур Мкртичин, тох мтракэ мкратов ктри.",
        translation="Дай ножницы Мкртичу, пусть он разрежет кнут ножницами.",
        focus_sound="Մ / Կ / Տ",
    ),
    TongueTwister(
        language="arm",
        text="Արտին մոտիկ՝ մոռ ու մորի, մռռան կատուն կտրորի։",
        pronunciation="Артин мотик мор у мори, мрран катун ктрори.",
        translation="Возле пашни ежевика и малина, мурлыкающий кот всё истопчет.",
        focus_sound="Մ / Ռ",
    ),
    TongueTwister(
        language="arm",
        text="Փամբակում փափուկ բամբակ կա։",
        pronunciation="Памбакум папук бамбак ка.",
        translation="В Памбаке есть мягкий хлопок.",
        focus_sound="Փ / Բ",
    ),
    TongueTwister(
        language="arm",
        text="Շուշանիկը սուս անի, նստի մոտը Սուսանի։",
        pronunciation="Шушаникэ сус ани, нсти мотэ Сусани.",
        translation="Шушаник помолчит и сядет рядом с Сусанной.",
        focus_sound="Շ / Ս",
    ),
    TongueTwister(
        language="arm",
        text="Շահը շահին ասաց՝ շահ, կլինի՞ շահը անշահ։",
        pronunciation="Шахэ шахин асац: шах, клини шахэ аншах?",
        translation="Шах сказал шаху: шах, бывает ли выгода без выгоды?",
        focus_sound="Շ",
    ),
    TongueTwister(
        language="arm",
        text="Սանասա՛ր, սա լուսին է, իսկ սա՝ սար։",
        pronunciation="Санасар, са лусин э, иск са — сар.",
        translation="Санасар, это луна, а вот это — гора.",
        focus_sound="Ս",
    ),
    TongueTwister(
        language="arm",
        text="Ծեր Ծատուրի տանձի ծառին տասը ծանր տանձ կար ծերին։",
        pronunciation="Цер Цатури тандзи царин тасэ цанр тандз кар церин.",
        translation="На грушевом дереве старого Цатура на верхушке было десять тяжёлых груш.",
        focus_sound="Ծ / Տ",
    ),
)

_HEBREW_CLASSICS: tuple[TongueTwister, ...] = (
    TongueTwister(
        language="heb",
        text="שָׂרָה שָׁרָה שִׁיר שָׂמֵחַ, שִׁיר שָׂמֵחַ שָׁרָה שָׂרָה.",
        pronunciation="Сара шара шир самеах, шир самеах шара Сара.",
        translation="Сара поёт весёлую песню, весёлую песню поёт Сара.",
        focus_sound="שׂ / שׁ (С / Ш)",
    ),
    TongueTwister(
        language="heb",
        text="גַּנָּן גִּדֵּל דָּגָן בַּגַּן, דָּגָן גָּדוֹל גָּדַל בַּגַּן.",
        pronunciation="Ганан гидель даган баган, даган гадоль гадаль баган.",
        translation="Садовник вырастил зерно в саду, большое зерно выросло в саду.",
        focus_sound="ג / ד (Г / Д)",
    ),
    TongueTwister(
        language="heb",
        text="נָחָשׁ נָשַׁךְ נָחָשׁ.",
        pronunciation="Нахаш нашах нахаш.",
        translation="Змея укусила змею.",
        focus_sound="נ / ח / שׁ",
    ),
    TongueTwister(
        language="heb",
        text="סַשָּׁה שָׂמָה שׁוּם בַּסּוּשִׁי, שׁוּם בַּסּוּשִׁי שָׂמָה סַשָּׁה.",
        pronunciation="Саша сама шум басуши, шум басуши сама Саша.",
        translation="Саша положила чеснок в суши, чеснок в суши положила Саша.",
        focus_sound="ס / שׁ / שׂ",
    ),
    TongueTwister(
        language="heb",
        text="בַּקְבּוּק בְּלִי פְּקָק.",
        pronunciation="Бакбук бли пкак.",
        translation="Бутылка без пробки.",
        focus_sound="ב / פ / ק",
    ),
    TongueTwister(
        language="heb",
        text="פִּיל מְפוּלְפָּל הִתְנַפֵּל עַל פִּלְפֵּל.",
        pronunciation="Пил мефульпаль хитнапель аль пильпель.",
        translation="Перчёный слон набросился на перец.",
        focus_sound="פ / ל",
    ),
    TongueTwister(
        language="heb",
        text="אִשָּׁה נְעֻלָּה נָעֲלָה נַעֲלָהּ, נָעֲלָה אֶת הַדֶּלֶת בִּפְנֵי בַּעְלָהּ.",
        pronunciation="Иша нэула наала наала, наала эт ха-делет бифней баала.",
        translation="Обутая женщина надела туфлю и заперла дверь перед своим мужем.",
        focus_sound="נ / ע / ל",
    ),
    TongueTwister(
        language="heb",
        text="כַּמָּה חוֹל יָכוֹל אָדָם לֶאֱכֹל בְּכָל יְמֵי הַחוֹל, אִם בְּכָל יוֹם חוֹל יָכוֹל אָדָם לֶאֱכֹל חֲצִי קִילוֹ חוֹל?",
        pronunciation="Кама холь яхоль адам леэхоль бэхоль емей ха-холь, им бэхоль йом холь яхоль адам леэхоль хаци кило холь?",
        translation="Сколько песка может съесть человек за все будние дни, если каждый будний день может съесть полкило песка?",
        focus_sound="כ / ח / ל",
    ),
)


@dataclass(frozen=True, slots=True)
class _WordSlot:
    text: str
    pron: str
    ru: str


@dataclass(frozen=True, slots=True)
class _SoundCluster:
    language: str
    focus_sound: str
    subjects: tuple[_WordSlot, ...]
    locations: tuple[_WordSlot, ...]
    actions: tuple[_WordSlot, ...]


_CLUSTERS: tuple[_SoundCluster, ...] = (
    _SoundCluster(
        language="arm",
        focus_sound="Փ / Բ",
        subjects=(
            _WordSlot("Փոքրիկ Փեփին", "Покрик Пепин", "Маленькая Пепи"),
            _WordSlot("Փափուկ փիսոն", "Папук писон", "Пушистый котик"),
            _WordSlot("Փայտփորիկը", "Пайтпорикэ", "Дятел"),
        ),
        locations=(
            _WordSlot("Փամբակում", "Памбакум", "в Памбаке"),
            _WordSlot("փայտի տակ", "пайти так", "под деревом"),
            _WordSlot("բակի փոշում", "баки пошум", "в пыли двора"),
        ),
        actions=(
            _WordSlot("փափուկ բամբակ փնտրեց։", "папук бамбак пнтрец.", "искал(а) мягкий хлопок."),
            _WordSlot("փոքրիկ փուչիկ փչեց։", "покрик пучик пчец.", "надул(а) маленький шарик."),
            _WordSlot("փայլուն փող փչեց։", "пайлун пох пчец.", "дунул(а) в блестящую дудочку."),
        ),
    ),
    _SoundCluster(
        language="arm",
        focus_sound="Ս / Շ",
        subjects=(
            _WordSlot("Սիրուն Սոնան", "Сирун Сонан", "Красавица Сона"),
            _WordSlot("Շուշանիկը", "Шушаникэ", "Шушаник"),
            _WordSlot("Սանասարը", "Санасарэ", "Санасар"),
        ),
        locations=(
            _WordSlot("սարի մոտ", "сари мот", "у горы"),
            _WordSlot("սեղանի շուրջ", "сехани шурдж", "вокруг стола"),
            _WordSlot("շուկայի շեմին", "шукаи шемин", "на пороге рынка"),
        ),
        actions=(
            _WordSlot("սուս-փուս շշնջաց։", "сус-пус шшнджац.", "тихонько прошептал(а)."),
            _WordSlot("սպիտակ շապիկ շտկեց։", "спитак шапик шткец.", "поправил(а) белую рубашку."),
            _WordSlot("սառը սալոր սեղանին շարեց։", "сарэ салор сеханин шарец.", "разложил(а) холодные сливы в ряд на стол."),
        ),
    ),
    _SoundCluster(
        language="arm",
        focus_sound="Ծ / Ց / Ճ",
        subjects=(
            _WordSlot("Ծեր Ծատուրը", "Цер Цатурэ", "Старый Цатур"),
            _WordSlot("Ցոլակը", "Цолакэ", "Цолак"),
            _WordSlot("Ծիտիկը", "Цитикэ", "Птичка"),
        ),
        locations=(
            _WordSlot("տանձի ծառի տակ", "тандзи цари так", "под грушевым деревом"),
            _WordSlot("ցից ցանկապատի մոտ", "циц цанкапати мот", "у острого забора"),
            _WordSlot("ծառի ճյուղի տակ", "цари тчюхи так", "под веткой дерева"),
        ),
        actions=(
            _WordSlot("ծիծաղելով տասը տանձ ծամեց։", "цицахелов тасэ тандз цамец.", "смеясь, сжевал(а) десять груш."),
            _WordSlot("ցատկեց ու ծափ տվեց։", "цаткец у цап твец.", "подпрыгнул(а) и похлопал(а) в ладоши."),
            _WordSlot("ծանր ծառից տանձ քաղեց։", "цанр цариц тандз кахец.", "сорвал(а) грушу с большого дерева."),
        ),
    ),
    _SoundCluster(
        language="heb",
        focus_sound="שׁ / שׂ / ס (Ш / С)",
        subjects=(
            _WordSlot("שָׂרָה", "Сара", "Сара"),
            _WordSlot("סַשָּׁה", "Саша", "Саша"),
            _WordSlot("שׁוּשַׁנָּה", "Шушанна", "Шушанна"),
        ),
        locations=(
            _WordSlot("בַּשּׁוּק", "башук", "на рынке"),
            _WordSlot("בַּסּוּכָּה", "басука", "в сукке"),
            _WordSlot("עַל הַסַּפְסָל", "аль ха-сафсаль", "на скамейке"),
        ),
        actions=(
            _WordSlot("שָׁרָה שִׁיר שָׂמֵחַ.", "шара шир самеах.", "пела весёлую песню."),
            _WordSlot("שָׂמָה שׁוּם בַּסּוּשִׁי.", "сама шум басуши.", "положила чеснок в суши."),
            _WordSlot("שָׁפְכָה שֶׁמֶן שׁוּמְשׁוּם.", "шафха шемен шумшум.", "пролила кунжутное масло."),
        ),
    ),
    _SoundCluster(
        language="heb",
        focus_sound="ג / ד / ב (Г / Д / Б)",
        subjects=(
            _WordSlot("גַּנָּן גָּדוֹל", "Ганан гадоль", "Большой садовник"),
            _WordSlot("דּוֹד גָּדוֹל", "Дод гадоль", "Большой дядя"),
            _WordSlot("גָּמָל גָּבוֹהַּ", "Гамаль гавоах", "Высокий верблюд"),
        ),
        locations=(
            _WordSlot("בַּגַּן", "баган", "в саду"),
            _WordSlot("בַּבַּיִת", "бабаит", "в доме"),
            _WordSlot("לְיַד הַגָּדֵר", "ле-яд ха-гадер", "у забора"),
        ),
        actions=(
            _WordSlot("גִּדֵּל דָּגָן גָּדוֹל.", "гидель даган гадоль.", "вырастил большое зерно."),
            _WordSlot("גִּלָּה גֶּשֶׁר גָּבוֹהַּ.", "гила гешер гавоах.", "нашёл высокий мост."),
            _WordSlot("בָּנָה גָּדֵר גְּדוֹלָה.", "бана гадер гдола.", "построил большой забор."),
        ),
    ),
)

_CLASSICS_BY_LANG = {
    "arm": _ARMENIAN_CLASSICS,
    "heb": _HEBREW_CLASSICS,
}
_CLUSTERS_BY_LANG = {
    "arm": tuple(c for c in _CLUSTERS if c.language == "arm"),
    "heb": tuple(c for c in _CLUSTERS if c.language == "heb"),
}


def parse_twister_mode(raw: str | None) -> str | None:
    """Normalize a user-provided language/mode token to 'arm', 'heb', or 'mix'."""
    if not raw:
        return None
    token = raw.strip().lower()
    if token in _ARM_ALIASES:
        return "arm"
    if token in _HEB_ALIASES:
        return "heb"
    if token in _MIX_ALIASES:
        return "mix"
    return None


class TwisterGenerator:
    """Generates Armenian and Hebrew tongue-twisters from classics and sound templates."""

    def __init__(self, *, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._recent: deque[str] = deque(maxlen=20)

    def _build_combinatorial(self, lang: str) -> TongueTwister:
        clusters = _CLUSTERS_BY_LANG.get(lang, _CLUSTERS_BY_LANG["arm"])
        cluster = self._rng.choice(clusters)
        subj = self._rng.choice(cluster.subjects)
        loc = self._rng.choice(cluster.locations)
        act = self._rng.choice(cluster.actions)
        return TongueTwister(
            language=lang,
            text=f"{subj.text} {loc.text} {act.text}",
            pronunciation=f"{subj.pron} {loc.pron} {act.pron}",
            translation=f"{subj.ru} {loc.ru} {act.ru}",
            focus_sound=cluster.focus_sound,
            is_generated=True,
        )

    def generate(self, language: str = "mix") -> TongueTwister:
        """Return a fresh Armenian or Hebrew tongue-twister avoiding recent repeats."""
        mode = language if language in VALID_TWISTER_MODES else "mix"
        for _ in range(14):
            target_lang = self._rng.choice(("arm", "heb")) if mode == "mix" else mode
            use_classic = self._rng.random() < 0.45
            if use_classic:
                candidate = self._rng.choice(_CLASSICS_BY_LANG[target_lang])
            else:
                candidate = self._build_combinatorial(target_lang)
            if candidate.text not in self._recent:
                self._recent.append(candidate.text)
                return candidate

        target_lang = self._rng.choice(("arm", "heb")) if mode == "mix" else mode
        fallback = self._build_combinatorial(target_lang)
        self._recent.append(fallback.text)
        return fallback


ArmenianTwisterGenerator = TwisterGenerator


def format_interval_label(hours: float) -> str:
    if hours >= 1 and float(hours).is_integer():
        return f"{int(hours)}ч"
    if hours < 1:
        mins = max(1, int(round(hours * 60)))
        return f"{mins}м"
    return f"{hours:g}ч"


class TwisterService:
    """Manages Armenian & Hebrew tongue-twisters, per-chat language choice, and 4-hour broadcasts."""

    def __init__(
        self,
        *,
        config: BotConfig,
        generator: TwisterGenerator | None = None,
    ) -> None:
        self.config = config
        self.state_path = Path(config.twister_state_file)
        self.generator = generator or TwisterGenerator()
        self._subscribed_chats: set[int] = set()
        self._chat_modes: dict[int, str] = {}
        self._last_sent_ts: float = 0.0
        self._load_state()

    def _load_state(self) -> None:
        if not self.state_path.is_file():
            return
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.warning("Failed to read twister state from %s: %s", self.state_path, exc)
            return

        if isinstance(payload, dict):
            for raw_id in payload.get("subscribed_chats") or []:
                try:
                    self._subscribed_chats.add(int(raw_id))
                except (TypeError, ValueError):
                    continue
            raw_modes = payload.get("chat_modes") or {}
            if isinstance(raw_modes, dict):
                for raw_id, mode in raw_modes.items():
                    if mode in VALID_TWISTER_MODES:
                        try:
                            self._chat_modes[int(raw_id)] = mode
                        except (TypeError, ValueError):
                            continue
            raw_ts = payload.get("last_sent_ts")
            if isinstance(raw_ts, (int, float)) and raw_ts > 0:
                self._last_sent_ts = float(raw_ts)

    def _save_state(self) -> None:
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.state_path.with_suffix(".tmp")
            payload = {
                "subscribed_chats": sorted(self._subscribed_chats),
                "chat_modes": {str(k): v for k, v in sorted(self._chat_modes.items())},
                "last_sent_ts": self._last_sent_ts,
            }
            tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
            tmp_path.replace(self.state_path)
        except Exception as exc:
            logger.warning("Failed to persist twister state to %s: %s", self.state_path, exc)

    def subscribe(self, chat_id: int) -> bool:
        """Subscribe a chat to scheduled tongue-twisters. Return True if newly added."""
        if chat_id in self._subscribed_chats:
            return False
        self._subscribed_chats.add(chat_id)
        if self._last_sent_ts == 0.0:
            self._last_sent_ts = time.time()
        self._save_state()
        return True

    def unsubscribe(self, chat_id: int) -> bool:
        """Unsubscribe a chat from scheduled tongue-twisters. Return True if removed."""
        if chat_id not in self._subscribed_chats:
            return False
        self._subscribed_chats.remove(chat_id)
        self._save_state()
        return True

    def is_subscribed(self, chat_id: int) -> bool:
        return chat_id in self._subscribed_chats or chat_id in self.config.twister_chat_ids

    def get_chat_mode(self, chat_id: int) -> str:
        return self._chat_modes.get(chat_id, "mix")

    def set_chat_mode(self, chat_id: int, mode: str) -> str:
        clean = mode if mode in VALID_TWISTER_MODES else "mix"
        self._chat_modes[chat_id] = clean
        self._save_state()
        return clean

    def cycle_chat_mode(self, chat_id: int) -> str:
        current = self.get_chat_mode(chat_id)
        idx = VALID_TWISTER_MODES.index(current)
        next_mode = VALID_TWISTER_MODES[(idx + 1) % len(VALID_TWISTER_MODES)]
        return self.set_chat_mode(chat_id, next_mode)

    def target_chats(self) -> list[int]:
        combined = set(self._subscribed_chats) | set(self.config.twister_chat_ids)
        return sorted(combined)

    def build_choice_text(self, chat_id: int) -> str:
        interval_str = format_interval_label(self.config.twister_interval_hours)
        mode_label = _MODE_LABELS[self.get_chat_mode(chat_id)]
        status = "включена" if self.is_subscribed(chat_id) else "выключена"
        body = (
            "🗣 <b>Выберите язык скороговорки:</b>\n\n"
            "• 🇦🇲 <b>Армянские</b> (հայերեն շուտասելուկներ)\n"
            "• 🇮🇱 <b>Еврейские</b> (иврит — שוברי שיניים)\n"
            "• 🎲 <b>Случайная</b> (оба языка)\n\n"
            f"<i>Авторассылка каждые {interval_str}: <b>{status}</b> ({mode_label})</i>"
        )
        return append_ad_to_caption(body, self.config, max_length=4096) or body

    def build_twister_text(self, twister: TongueTwister, *, scheduled: bool = False) -> str:
        if twister.language == "heb":
            header = (
                "⏰ <b>Еврейская скороговорка по расписанию!</b>"
                if scheduled
                else "🇮🇱 <b>Еврейская скороговорка (иврит):</b>"
            )
        else:
            header = (
                "⏰ <b>Армянская скороговорка по расписанию!</b>"
                if scheduled
                else "🇦🇲 <b>Армянская скороговорка:</b>"
            )
        mode_tag = "✨ <i>Сгенерировано</i>" if twister.is_generated else "🏛 <i>Классика</i>"
        body = (
            f"{header}  ({mode_tag} • звук <b>{html.escape(twister.focus_sound)}</b>)\n\n"
            f"<blockquote>{html.escape(twister.text)}</blockquote>\n"
            f"🗣 <b>Произношение:</b> <i>{html.escape(twister.pronunciation)}</i>\n"
            f"📖 <b>Перевод:</b> {html.escape(twister.translation)}"
        )
        return append_ad_to_caption(body, self.config, max_length=4096) or body

    def build_keyboard(self, chat_id: int) -> InlineKeyboardMarkup:
        interval_str = format_interval_label(self.config.twister_interval_hours)
        is_sub = self.is_subscribed(chat_id)
        mode_label = _MODE_LABELS[self.get_chat_mode(chat_id)]
        toggle_label = f"🔕 Выкл ({interval_str})" if is_sub else f"🔔 Вкл ({interval_str})"
        return InlineKeyboardMarkup(
            inline_keyboard=[
                [
                    InlineKeyboardButton(text="🇦🇲 Армянская", callback_data="skoro:gen:arm"),
                    InlineKeyboardButton(text="🇮🇱 Еврейская", callback_data="skoro:gen:heb"),
                ],
                [InlineKeyboardButton(text="🎲 Случайная (оба языка)", callback_data="skoro:gen:mix")],
                [
                    InlineKeyboardButton(text=f"⚙️ Авто: {mode_label}", callback_data="skoro:lang"),
                    InlineKeyboardButton(text=toggle_label, callback_data="skoro:toggle"),
                ],
            ]
        )

    async def broadcast_once(self, bot: Bot, *, scheduled: bool = True) -> int:
        """Send a generated tongue-twister (matching each chat's language choice) to all subscribed chats."""
        chats = self.target_chats()
        self._last_sent_ts = time.time()
        if not chats:
            self._save_state()
            return 0

        cached_by_lang: dict[str, str] = {}
        sent_count = 0

        for chat_id in chats:
            mode = self.get_chat_mode(chat_id)
            lang = random.choice(("arm", "heb")) if mode == "mix" else mode
            if lang not in cached_by_lang:
                twister = self.generator.generate(lang)
                cached_by_lang[lang] = self.build_twister_text(twister, scheduled=scheduled)
            text = cached_by_lang[lang]
            kb = self.build_keyboard(chat_id)

            try:
                await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=kb)
                sent_count += 1
            except TelegramRetryAfter as exc:
                await asyncio.sleep(exc.retry_after)
                try:
                    await bot.send_message(chat_id, text, parse_mode=ParseMode.HTML, reply_markup=kb)
                    sent_count += 1
                except Exception as retry_exc:
                    logger.warning("Failed sending scheduled twister to %s after retry: %s", chat_id, retry_exc)
            except TelegramForbiddenError:
                logger.info("Removing blocked/kicked chat %s from twister subscriptions.", chat_id)
                self._subscribed_chats.discard(chat_id)
            except TelegramBadRequest as exc:
                if "chat not found" in str(exc).lower():
                    self._subscribed_chats.discard(chat_id)
                else:
                    logger.warning("Telegram error sending scheduled twister to %s: %s", chat_id, exc)
            except Exception as exc:
                logger.warning("Unexpected error sending scheduled twister to %s: %s", chat_id, exc)

        self._save_state()
        return sent_count

    async def run_scheduler(self, bot: Bot, stop_event: asyncio.Event) -> None:
        """Background task sending a tongue-twister every configured interval."""
        interval_sec = max(1.0, self.config.twister_interval_hours * 3600.0)
        if self._last_sent_ts == 0.0 and self.target_chats():
            self._last_sent_ts = time.time()
            self._save_state()

        while not stop_event.is_set():
            now = time.time()
            if self._last_sent_ts == 0.0:
                remaining = interval_sec
            else:
                remaining = max(0.0, (self._last_sent_ts + interval_sec) - now)

            if remaining <= 0.0:
                if self.target_chats():
                    sent = await self.broadcast_once(bot, scheduled=True)
                    logger.info("Отправлена плановая скороговорка (чатов: %d).", sent)
                else:
                    self._last_sent_ts = time.time()
                    self._save_state()
                continue

            sleep_chunk = min(remaining, 30.0)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=sleep_chunk)
            except asyncio.TimeoutError:
                continue


def register_twister_handlers(router: Router, *, service: TwisterService) -> None:
    """Attach /skoro, /arm, /jew, /skoro_on, /skoro_off and choice callbacks onto router."""
    interval_label = format_interval_label(service.config.twister_interval_hours)

    @router.message(Command("skoro", "twister"))
    async def cmd_skoro(message: Message, command: CommandObject) -> None:
        arg_mode = parse_twister_mode(command.args)
        kb = service.build_keyboard(message.chat.id)
        if arg_mode is not None:
            twister = service.generator.generate(arg_mode)
            text = service.build_twister_text(twister, scheduled=False)
        else:
            text = service.build_choice_text(message.chat.id)
        await message.answer(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    @router.message(Command("arm", "armenian"))
    async def cmd_arm(message: Message) -> None:
        twister = service.generator.generate("arm")
        await message.answer(
            service.build_twister_text(twister, scheduled=False),
            parse_mode=ParseMode.HTML,
            reply_markup=service.build_keyboard(message.chat.id),
        )

    @router.message(Command("heb", "hebrew", "jew"))
    async def cmd_heb(message: Message) -> None:
        twister = service.generator.generate("heb")
        await message.answer(
            service.build_twister_text(twister, scheduled=False),
            parse_mode=ParseMode.HTML,
            reply_markup=service.build_keyboard(message.chat.id),
        )

    @router.message(Command("skoro_on", "twister_on"))
    async def cmd_skoro_on(message: Message, command: CommandObject) -> None:
        added = service.subscribe(message.chat.id)
        arg_mode = parse_twister_mode(command.args)
        if arg_mode is not None:
            service.set_chat_mode(message.chat.id, arg_mode)
        mode_label = _MODE_LABELS[service.get_chat_mode(message.chat.id)]
        note = "включена" if added else "уже включена"
        await message.answer(
            f"🔔 Рассылка скороговорок каждые <b>{interval_label}</b> {note} ({mode_label}).\n"
            "Сменить язык: <code>/skoro</code> • Отключить: <code>/skoro_off</code>.",
            parse_mode=ParseMode.HTML,
        )

    @router.message(Command("skoro_off", "twister_off"))
    async def cmd_skoro_off(message: Message) -> None:
        removed = service.unsubscribe(message.chat.id)
        if removed:
            await message.answer(
                "🔕 Авторассылка скороговорок для этого чата отключена.\n"
                "Включить обратно: <code>/skoro_on</code>.",
                parse_mode=ParseMode.HTML,
            )
        else:
            await message.answer(
                "Авторассылка для этого чата уже отключена. Включить: <code>/skoro_on</code>.",
                parse_mode=ParseMode.HTML,
            )

    @router.callback_query(F.data.startswith("skoro:gen:"))
    async def handle_skoro_generate(callback: CallbackQuery) -> None:
        if callback.message is None:
            return
        mode = (callback.data or "").split(":")[-1]
        if mode not in VALID_TWISTER_MODES:
            mode = "mix"
        twister = service.generator.generate(mode)
        text = service.build_twister_text(twister, scheduled=False)
        kb = service.build_keyboard(callback.message.chat.id)
        await callback.answer("Готово!")
        try:
            await callback.message.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
        except TelegramBadRequest:
            await callback.message.answer(text, parse_mode=ParseMode.HTML, reply_markup=kb)

    @router.callback_query(F.data == "skoro:lang")
    async def handle_skoro_lang(callback: CallbackQuery) -> None:
        if callback.message is None:
            return
        chat_id = callback.message.chat.id
        new_mode = service.cycle_chat_mode(chat_id)
        await callback.answer(f"Язык рассылки (4ч): {_MODE_LABELS[new_mode]}")
        kb = service.build_keyboard(chat_id)
        try:
            if callback.message.text and "Выберите язык скороговорки" in callback.message.text:
                await callback.message.edit_text(
                    service.build_choice_text(chat_id),
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
            else:
                await callback.message.edit_reply_markup(reply_markup=kb)
        except TelegramBadRequest:
            pass

    @router.callback_query(F.data == "skoro:toggle")
    async def handle_skoro_toggle(callback: CallbackQuery) -> None:
        if callback.message is None:
            return
        chat_id = callback.message.chat.id
        if service.is_subscribed(chat_id) and chat_id not in service.config.twister_chat_ids:
            service.unsubscribe(chat_id)
            await callback.answer("🔕 Авторассылка выключена")
        elif chat_id in service.config.twister_chat_ids and service.unsubscribe(chat_id) is False:
            await callback.answer("Чат закреплён в TWISTER_CHAT_IDS (.env)", show_alert=True)
            return
        else:
            service.subscribe(chat_id)
            await callback.answer(f"🔔 Буду присылать каждые {interval_label}")

        kb = service.build_keyboard(chat_id)
        try:
            if callback.message.text and "Выберите язык скороговорки" in callback.message.text:
                await callback.message.edit_text(
                    service.build_choice_text(chat_id),
                    parse_mode=ParseMode.HTML,
                    reply_markup=kb,
                )
            else:
                await callback.message.edit_reply_markup(reply_markup=kb)
        except TelegramBadRequest:
            pass
