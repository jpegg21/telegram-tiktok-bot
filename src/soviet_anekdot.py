from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import html
import random
from typing import Callable

from aiogram import F, Router
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .config import BotConfig
from .promo import append_ad_to_caption

VALID_SOVIET_CATEGORIES = ("radio", "leaders", "plan", "kitchen")

SOVIET_CATEGORY_META: dict[str, tuple[str, str]] = {
    "radio": ("📻", "Армянское радио"),
    "leaders": ("🎖", "Генсеки и съезды"),
    "plan": ("🏭", "Пятилетка и дефицит"),
    "kitchen": ("🕵️", "Кухня и агитпроп"),
}

_SOVIET_ALIASES: dict[str, str] = {
    "mix": "mix",
    "all": "mix",
    "random": "mix",
    "микс": "mix",
    "случайный": "mix",
    "любой": "mix",
    "radio": "radio",
    "радио": "radio",
    "армянское": "radio",
    "ереван": "radio",
    "leaders": "leaders",
    "gensek": "leaders",
    "brezhnev": "leaders",
    "генсек": "leaders",
    "генсеки": "leaders",
    "брежнев": "leaders",
    "хрущев": "leaders",
    "хрущёв": "leaders",
    "горбачев": "leaders",
    "горбачёв": "leaders",
    "plan": "plan",
    "gosplan": "plan",
    "deficit": "plan",
    "план": "plan",
    "госплан": "plan",
    "пятилетка": "plan",
    "дефицит": "plan",
    "очередь": "plan",
    "колбаса": "plan",
    "kitchen": "kitchen",
    "kgb": "kitchen",
    "pravda": "kitchen",
    "кухня": "kitchen",
    "партком": "kitchen",
    "кгб": "kitchen",
    "правда": "kitchen",
    "агитпроп": "kitchen",
}


@dataclass(frozen=True, slots=True)
class SovietAnecdote:
    category: str
    title: str
    text: str
    is_generated: bool = False


def parse_soviet_category(arg: str | None) -> str | None:
    if not arg:
        return None
    token = arg.strip().lower().split()[0]
    return _SOVIET_ALIASES.get(token)


_CLASSIC_SOVIET_ANEKDOTES: tuple[SovietAnecdote, ...] = (
    SovietAnecdote(
        category="radio",
        title="Семимильные шаги",
        text=(
            "Спрашивают Армянское радио:\n"
            "— Почему в магазинах нет мяса?\n"
            "Армянское радио отвечает:\n"
            "— Мы идём к светлому будущему семимильными шагами — скотина за нами не поспевает!"
        ),
    ),
    SovietAnecdote(
        category="radio",
        title="Коммунизм в Швейцарии",
        text=(
            "Спрашивают Армянское радио:\n"
            "— Можно ли построить коммунизм в отдельно взятой Швейцарии?\n"
            "Армянское радио подумало и отвечает:\n"
            "— Построить-то можно... Но Швейцарию жалко!"
        ),
    ),
    SovietAnecdote(
        category="radio",
        title="Обмен мнениями",
        text=(
            "Спрашивают Армянское радио:\n"
            "— Что такое «обмен мнениями» с начальником парткома?\n"
            "— Это когда ты заходишь в кабинет со своим мнением, а выходишь с его."
        ),
    ),
    SovietAnecdote(
        category="radio",
        title="Модный фасон",
        text=(
            "Спрашивают Армянское радио:\n"
            "— Правда ли, что в Советском Союзе все люди живут одинаково хорошо?\n"
            "— Правда! Но некоторые живут одинаково хорошо два раза в месяц, а остальные — в основном в газетах."
        ),
    ),
    SovietAnecdote(
        category="leaders",
        title="Три конверта",
        text=(
            "Уходит старый директор завода на пенсию и передаёт преемнику три запечатанных конверта:\n"
            "— Будет совсем туго — вскрывай по одному.\n"
            "Через год план горит. Преемник открывает первый конверт: «Вали всё на меня». Свалил — помогло.\n"
            "Ещё через год снова кризис. Открывает второй: «Обещай и реорганизуй». Реорганизовал — пронесло.\n"
            "На третий год совсем беда. Открывает третий конверт, а там написано:\n"
            "— «Готовь три конверта»."
        ),
    ),
    SovietAnecdote(
        category="leaders",
        title="Речь по бумажке",
        text=(
            "Выступает Леонид Ильич с высокой трибуны на Олимпиаде-80.\n"
            "Надевает очки, смотрит на первый лист речи и торжественно читает:\n"
            "— О! ... О! ... О! ... О! ... О!\n"
            "Помощник шёпотом сзади:\n"
            "— Леонид Ильич, это не текст! Это олимпийские кольца на бланке!"
        ),
    ),
    SovietAnecdote(
        category="leaders",
        title="Полёты на Луну и на Солнце",
        text=(
            "Вызывает Хрущёв советских учёных:\n"
            "— Американцы на Луну собрались! Мы должны ответить ещё мощнее — полетим прямо на Солнце!\n"
            "— Никита Сергеевич, так сгорим же на подлёте!\n"
            "— В Политбюро не дураки сидят! Полетите ночью!"
        ),
    ),
    SovietAnecdote(
        category="leaders",
        title="Очередь за сухим законом",
        text=(
            "1985 год, километровая очередь за водкой. Мужик стоял три часа, озверел:\n"
            "— Всё, не могу больше! Пойду в Кремль и дам Горбачёву по шее!\n"
            "Уходит. Через час возвращается, встаёт обратно в хвост очереди.\n"
            "— Ну что, дал?\n"
            "— Да куда там... Там очередь ещё длиннее!"
        ),
    ),
    SovietAnecdote(
        category="plan",
        title="Повестка колхозного собрания",
        text=(
            "Выступает председатель колхоза:\n"
            "— Товарищи! На повестке дня два вопроса: ремонт коровника и построение коммунизма в отдельно взятом районе.\n"
            "Глядя в зал, вздыхает:\n"
            "— Поскольку гвоздей и досок нет, переходим сразу ко второму вопросу!"
        ),
    ),
    SovietAnecdote(
        category="plan",
        title="Принцип работы телеги и ГАЗ-24",
        text=(
            "Осматривают иностранцы ВДНХ. Гид гордо показывает телевизор:\n"
            "— Вот отечественный экран с переключением каналов плоскогубцами!\n"
            "— Зато у вас, наверное, сервис быстрый?\n"
            "— Ещё бы! Заказал «Волгу» в понедельник — через десять лет в пятницу к обеду точно выдадут!"
        ),
    ),
    SovietAnecdote(
        category="plan",
        title="Магазин «Принцип»",
        text=(
            "Заходит покупатель в гастроном:\n"
            "— Скажите, у вас колбаса есть?\n"
            "— Нет.\n"
            "— А сыра? А масла?\n"
            "— Тоже нет.\n"
            "— А что же у вас есть?!\n"
            "— Вывеска «Мясо — Молоко» и перевыполнение плана по отчётности!"
        ),
    ),
    SovietAnecdote(
        category="plan",
        title="Социалистическое обязательство",
        text=(
            "— Иван Петрович, зачем вы два раза перекопали одну и ту же траншею?\n"
            "— Так ведь трубы забыли подвезти, а квартальный отчёт по кубометрам сдавать надо ещё вчера!"
        ),
    ),
    SovietAnecdote(
        category="kitchen",
        title="Правда и Известия",
        text=(
            "Сидят двое на кухне, листают свежую прессу.\n"
            "— Слушай, Семен, а почему главные газеты называются «Правда» и «Известия»?\n"
            "— А чтобы не путались: в «Правде» нет известий, а в «Известиях» нет правды!"
        ),
    ),
    SovietAnecdote(
        category="kitchen",
        title="На Красной площади",
        text=(
            "Спорят американец и советский инженер о свободе слова.\n"
            "Американец:\n"
            "— У нас я могу выйти к Белому дому и крикнуть: «Рейган — дурак!» И мне ничего не будет!\n"
            "Инженер машет рукой:\n"
            "— Подумаешь! У нас я тоже могу выйти на Красную площадь и крикнуть: «Рейган — дурак!» И мне тоже ничего не будет!"
        ),
    ),
    SovietAnecdote(
        category="kitchen",
        title="Три статьи за пунктуальность",
        text=(
            "Разговаривают трое в камере:\n"
            "— Я на пять минут опоздал на завод — посадили за саботаж.\n"
            "— А я на пять минут раньше пришёл — решили, что шпион.\n"
            "— А я пришёл ровно минута в минуту...\n"
            "— Тебя-то за что?!\n"
            "— Взяли за преклонение перед Западом: откуда, говорят, у советского человека такие точные швейцарские часы?!"
        ),
    ),
    SovietAnecdote(
        category="kitchen",
        title="Коллекция анекдотов",
        text=(
            "— Слыхал, у товарища майора уже две папки отборных политических анекдотов собрано?\n"
            "— Ого! И где он их берёт?\n"
            "— Из третьей папки тех, кто их громко на кухне рассказывает!"
        ),
    ),
)


_RADIO_QA = (
    (
        "Чем отличается оптимист от пессимиста в эпоху развитого социализма?",
        "Пессимист учит китайский, а оптимист — таблицу логарифмов для расчёта талонов.",
    ),
    (
        "Можно ли завернуть бутерброд в газету «Правда»?",
        "Можно, но передовая статья сразу пропитывается реальностью.",
    ),
    (
        "Почему на заводе «Красный Луч» не хватает лампочек?",
        "Потому что всё электричество ушло на освещение перспектив следующей пятилетки!",
    ),
    (
        "Что делать, если в очереди кончилась колбаса прямо перед тобой?",
        "Гордо развернуться и сказать, что ты вообще за духовной пищей заходил.",
    ),
    (
        "Почему в советских буфетах кофе всегда с осадком?",
        "Чтобы граждане с утра не забывали о глубоком смысле бытия.",
    ),
    (
        "Можно ли вылечить зуб по телефону?",
        "Можно! Главное — позвонить из другого района и пожаловаться на местком.",
    ),
    (
        "Что общего между прогнозом погоды и докладом о выполнении плана?",
        "Оба обещают переменную облачность с переходом в бурные аплодисменты.",
    ),
)

_LEADERS_FIGURES = ("инструктор райкома", "лектор общества «Знание»", "председатель месткома")
_PLAN_ITEMS = ("ботинки «Прощай, молодость»", "гречка", "докторская колбаса", "запчасти к «Запорожцу»")


def _gen_radio(rng: random.Random) -> SovietAnecdote:
    q, a = rng.choice(_RADIO_QA)
    return SovietAnecdote(
        category="radio",
        title="Прямой эфир из Еревана",
        text=f"Спрашивают Армянское радио:\n— {q}\nАрмянское радио отвечает:\n— {a}",
        is_generated=True,
    )


def _gen_leaders(rng: random.Random) -> SovietAnecdote:
    speaker = rng.choice(_LEADERS_FIGURES)
    place = rng.choice(("в доме культуры завода", "на овощебазе", "в колхозе «Путь Ильича»"))
    years = rng.choice(("пять", "десять", "пятнадцать"))
    variants = [
        (
            "Лекция о горизонте",
            f"Выступает {speaker} {place}:\n"
            f"— Товарищи! Коммунизм уже виден на горизонте!\n"
            f"Голос с заднего ряда:\n"
            f"— Товарищ лектор, а горизонт — это ведь воображаемая линия, которая удаляется по мере приближения?!\n"
            f"— Товарищ Петров, меньше читайте энциклопедию, больше аплодируйте!",
        ),
        (
            "Светлое завтра",
            f"Спрашивают у лектора {place}:\n"
            f"— Через {years} лет у каждой семьи будет личный вертолёт?\n"
            f"— Конечно! Представьте: вдруг в Саратове сахар выбросили — сел в Москве, и через два часа ты уже в очереди!",
        ),
    ]
    title, text = rng.choice(variants)
    return SovietAnecdote(category="leaders", title=title, text=text, is_generated=True)


def _gen_plan(rng: random.Random) -> SovietAnecdote:
    item = rng.choice(_PLAN_ITEMS)
    shop = rng.choice(("универмаге «Заря»", "сельпо на станции", "районном гастрономе"))
    variants = [
        (
            "План по прилавкам",
            f"Звонит ревизор в министерство:\n"
            f"— В {shop} на витрине лежат только «{item}» и ценник!\n"
            f"— Немедленно уберите ценник, чтобы не смущать статистику!",
        ),
        (
            "Двенадцатая пятилетка",
            f"— Семён, почему вы уже второй час стоите в очереди, если «{item}» ещё даже не привезли?\n"
            f"— Эх, молодёжь! Не стой я сейчас здесь — завтра и за воздухом крайним не попадёшь!",
        ),
    ]
    title, text = rng.choice(variants)
    return SovietAnecdote(category="plan", title=title, text=text, is_generated=True)


def _gen_kitchen(rng: random.Random) -> SovietAnecdote:
    city = rng.choice(("Свердловск", "Куйбышев", "Горький", "Калинин"))
    variants = [
        (
            "Шёпот на кухне",
            f"Сидят двое друзей из города {city} на тесной кухне и шёпотом рассказывают политические анекдоты.\n"
            "— Чего ты в чайник говоришь? — шепчет гость.\n"
            "— Чтобы заварка крепче насторожилась!",
        ),
        (
            "Единогласно против",
            "На партсобрании председатель спрашивает:\n"
            "— Кто «за»? Единогласно! Кто «против»? Воздержавшиеся?\n"
            "С задней парты встаёт дед Макар:\n"
            "— Сынок, мне бы сначала понять, что мы сегодня одобрили — уборочную или выговор завхозу!",
        ),
    ]
    title, text = rng.choice(variants)
    return SovietAnecdote(category="kitchen", title=title, text=text, is_generated=True)


_CLASSICS_BY_CATEGORY: dict[str, tuple[SovietAnecdote, ...]] = {
    cat: tuple(a for a in _CLASSIC_SOVIET_ANEKDOTES if a.category == cat)
    for cat in VALID_SOVIET_CATEGORIES
}
_GENERATORS_BY_CATEGORY: dict[str, Callable[[random.Random], SovietAnecdote]] = {
    "radio": _gen_radio,
    "leaders": _gen_leaders,
    "plan": _gen_plan,
    "kitchen": _gen_kitchen,
}


class SovietAnecdoteGenerator:
    """Generates classic and combinatorially varied Soviet political anecdotes."""

    def __init__(self, *, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._recent_texts: deque[str] = deque(maxlen=25)

    def generate(self, category: str = "mix") -> SovietAnecdote:
        target = (
            self._rng.choice(VALID_SOVIET_CATEGORIES)
            if category == "mix" or category not in VALID_SOVIET_CATEGORIES
            else category
        )

        classics = _CLASSICS_BY_CATEGORY[target]
        proc_fn = _GENERATORS_BY_CATEGORY[target]
        last_text = self._recent_texts[-1] if self._recent_texts else None

        candidate: SovietAnecdote | None = None
        fallback: SovietAnecdote | None = None
        for _ in range(24):
            use_procedural = self._rng.random() < 0.45 or not classics
            picked = proc_fn(self._rng) if use_procedural else self._rng.choice(classics)
            if picked.text not in self._recent_texts:
                candidate = picked
                break
            if picked.text != last_text:
                fallback = picked
            elif fallback is None:
                fallback = picked

        chosen = candidate or fallback
        assert chosen is not None
        self._recent_texts.append(chosen.text)
        return chosen


def format_soviet_message(
    anecdote: SovietAnecdote,
    *,
    config: BotConfig,
) -> str:
    emoji, cat_title = SOVIET_CATEGORY_META.get(anecdote.category, ("🚩", "Советский юмор"))
    gen_badge = "  •  🎲 <i>свежая вариация</i>" if anecdote.is_generated else ""
    body = (
        f"🚩 <b>Советский политанекдот</b>  •  {emoji} <i>{html.escape(cat_title)}</i>{gen_badge}\n"
        f"<b>«{html.escape(anecdote.title)}»</b>\n\n"
        f"{html.escape(anecdote.text)}"
    )
    return append_ad_to_caption(body, config=config, max_length=4096) or body


def build_soviet_keyboard(active_category: str = "mix") -> InlineKeyboardMarkup:
    def _btn(cat: str, label: str) -> InlineKeyboardButton:
        text = f"• {label} •" if cat == active_category else label
        return InlineKeyboardButton(text=text, callback_data=f"sov:gen:{cat}")

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn("mix", "🎲 Ещё советский"),
                _btn("radio", "📻 Радио"),
            ],
            [
                _btn("leaders", "🎖 Генсеки"),
                _btn("plan", "🏭 Пятилетка"),
                _btn("kitchen", "🕵️ Кухня"),
            ],
        ]
    )


def register_soviet_handlers(
    router: Router,
    *,
    generator: SovietAnecdoteGenerator,
    config: BotConfig,
) -> None:
    """Attach /soviet (/ussr, /cccp, /sovok, /radio) commands and topic buttons onto router."""

    @router.message(Command("soviet", "ussr", "cccp", "sovok", "radio"))
    async def cmd_soviet(message: Message, command: CommandObject) -> None:
        category = parse_soviet_category(command.args)
        if category is None and (message.text or "").lower().startswith("/radio"):
            category = "radio"
        category = category or "mix"
        anecdote = generator.generate(category)
        await message.answer(
            format_soviet_message(anecdote, config=config),
            parse_mode=ParseMode.HTML,
            reply_markup=build_soviet_keyboard(category),
        )

    @router.callback_query(F.data.startswith("sov:gen:"))
    async def handle_soviet_callback(callback: CallbackQuery) -> None:
        if callback.message is None:
            return
        cat = (callback.data or "").split(":")[-1]
        if cat not in VALID_SOVIET_CATEGORIES and cat != "mix":
            cat = "mix"
        anecdote = generator.generate(cat)
        text = format_soviet_message(anecdote, config=config)
        kb = build_soviet_keyboard(cat)
        await callback.answer("Готово!")
        try:
            await callback.message.edit_text(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
        except TelegramBadRequest:
            await callback.message.answer(
                text,
                parse_mode=ParseMode.HTML,
                reply_markup=kb,
            )
