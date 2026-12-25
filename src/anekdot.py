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

VALID_ANEKDOT_CATEGORIES = ("rabinovich", "family", "wisdom", "everyday")

CATEGORY_META: dict[str, tuple[str, str]] = {
    "rabinovich": ("💰", "Одесса и дела"),
    "family": ("🏠", "Семья и Сара"),
    "wisdom": ("🕎", "Ребе и мудрость"),
    "everyday": ("🎩", "Жизнь и быт"),
}

_CATEGORY_ALIASES: dict[str, str] = {
    "mix": "mix",
    "all": "mix",
    "random": "mix",
    "микс": "mix",
    "случайный": "mix",
    "случайно": "mix",
    "любой": "mix",
    "rabinovich": "rabinovich",
    "odessa": "rabinovich",
    "business": "rabinovich",
    "одесса": "rabinovich",
    "рабинович": "rabinovich",
    "бизнес": "rabinovich",
    "дела": "rabinovich",
    "привоз": "rabinovich",
    "family": "family",
    "sara": "family",
    "семья": "family",
    "сара": "family",
    "мойша": "family",
    "брак": "family",
    "wisdom": "wisdom",
    "rebe": "wisdom",
    "rabbi": "wisdom",
    "ребе": "wisdom",
    "раввин": "wisdom",
    "мудрость": "wisdom",
    "everyday": "everyday",
    "life": "everyday",
    "быт": "everyday",
    "жизнь": "everyday",
    "врач": "everyday",
}


@dataclass(frozen=True, slots=True)
class JewishAnecdote:
    category: str
    title: str
    text: str
    is_generated: bool = False


def parse_anekdot_category(arg: str | None) -> str | None:
    if not arg:
        return None
    token = arg.strip().lower().split()[0]
    return _CATEGORY_ALIASES.get(token)


_CLASSIC_ANEKDOTES: tuple[JewishAnecdote, ...] = (
    JewishAnecdote(
        category="rabinovich",
        title="Два стакана у кровати",
        text=(
            "Умирает старый Рабинович и зовёт к себе нотариуса.\n"
            "— Скажи мне, Абрам, зачем у тебя на тумбочке всегда стоят два стакана — один полный воды, а другой пустой?\n"
            "— Понимаешь, на всякий случай: вдруг перед смертью захочется пить, а вдруг — нет!"
        ),
    ),
    JewishAnecdote(
        category="rabinovich",
        title="Вывеска на Дерибасовской",
        text=(
            "Изя открыл на Дерибасовской булочную с вывеской: «Лучшая выпечка во всей Одессе».\n"
            "Через неделю напротив открылся Кац с вывеской: «Лучшая выпечка во всём мире!»\n"
            "Ещё через три дня сбоку пристроился старый Шмуликов и повесил скромную табличку: «Лучшая выпечка на этой улице»."
        ),
    ),
    JewishAnecdote(
        category="rabinovich",
        title="Как правильно торговаться",
        text=(
            "На Привозе:\n"
            "— Почём у вас эти помидоры?\n"
            "— Двадцать за кило, золотой мой.\n"
            "— А почему так дорого?! У соседа напротив точно такие же по десять!\n"
            "— Так идите и купите у соседа!\n"
            "— У него уже закончились...\n"
            "— Ну, когда у меня закончатся, я тоже буду продавать по десять!"
        ),
    ),
    JewishAnecdote(
        category="rabinovich",
        title="Курс доллара и оптимизм",
        text=(
            "— Рабинович, как вы оцениваете финансовую ситуацию?\n"
            "— Я бы сказал — стабильно тяжёлая, но с лёгким одесским акцентом: деньги есть у всех, просто не у нас."
        ),
    ),
    JewishAnecdote(
        category="rabinovich",
        title="Беспроигрышная лотерея",
        text=(
            "Фима встречает Моисея на вокзале:\n"
            "— Мойша, ты слышал, Рабинович вчера выиграл в лотерею «Волгу»?\n"
            "— Слышал, только не вчера, а позавчера. И не в лотерею, а в преферанс. И не «Волгу», а сто рублей. И не выиграл, а проиграл!"
        ),
    ),
    JewishAnecdote(
        category="rabinovich",
        title="Вопрос на вопрос",
        text=(
            "— Изя, почему евреи всегда отвечают вопросом на вопрос?\n"
            "— А кто вам такое сказал?!"
        ),
    ),
    JewishAnecdote(
        category="family",
        title="Три рубашки от тёщи",
        text=(
            "Тёща подарила зятю на юбилей две красивые рубашки — синюю и белую.\n"
            "Желая сделать ей приятное, зять наутро надел синюю.\n"
            "Тёща посмотрела на него и грустно вздохнула:\n"
            "— Ну понятно... Белая тебе сразу не понравилась!"
        ),
    ),
    JewishAnecdote(
        category="family",
        title="Чья очередь волноваться",
        text=(
            "Три часа ночи. Мойша ворочается в кровати и тяжело вздыхает.\n"
            "— Мойша, что случилось? — спрашивает Сара.\n"
            "— Я занял у соседа Каца сто рублей и завтра должен отдать, а денег нет...\n"
            "Сара встаёт, открывает окно и кричит во двор:\n"
            "— Кац! Эй, Кац!\n"
            "Из окна напротив выглядывает сонный сосед:\n"
            "— Что?!\n"
            "— Так вот, Кац: Мойша не сможет отдать тебе завтра сто рублей!\n"
            "Закрывает окно и ложится:\n"
            "— Спи спокойно, Мойша. Теперь пусть Кац не спит!"
        ),
    ),
    JewishAnecdote(
        category="family",
        title="Комплимент на годы",
        text=(
            "— Фима, я сегодня пошла к парикмахеру, а он мне сказал, что я выгляжу на тридцать пять!\n"
            "— Сарочка, так чего ты ждёшь? Передавай ему от меня привет и спроси, когда он последний раз проверял зрение — может, у меня есть знакомый окулист со скидкой!"
        ),
    ),
    JewishAnecdote(
        category="family",
        title="Идеальный завтрак",
        text=(
            "— Циля, сколько сахара класть тебе в чай?\n"
            "— Дома — две ложки, в гостях — четыре, но вообще я люблю три!"
        ),
    ),
    JewishAnecdote(
        category="family",
        title="Главный в доме",
        text=(
            "— Сёма, а кто в вашей семье принимает важные решения?\n"
            "— У нас строгое разделение: все мелкие вопросы вроде покупки квартиры, машины и отпуска решает Сара, а я — глобальные: объявлять ли войну Антарктиде и надо ли спасать китов."
        ),
    ),
    JewishAnecdote(
        category="wisdom",
        title="И ты тоже прав!",
        text=(
            "Пришли к ребе два спорящих соседа. Первый долго излагал свою версию. Ребе подумал и сказал:\n"
            "— Ты прав.\n"
            "Второй возмутился и выложил свои аргументы. Ребе кивнул:\n"
            "— И ты тоже прав!\n"
            "Тут вмешалась жена ребе:\n"
            "— Но ведь так не бывает! Не могут же оба быть правы!\n"
            "Ребе задумался на секунду и ответил:\n"
            "— Знаешь, жена... и ты тоже права!"
        ),
    ),
    JewishAnecdote(
        category="wisdom",
        title="Заведи козу",
        text=(
            "Пришёл бедняк к ребе жаловаться: в одной комнате жена, шестеро детей, тёща — не продохнуть!\n"
            "— Купи козу и посели в доме, — посоветовал ребе.\n"
            "Через неделю бедняк прибегает в отчаянии: совсем жить невозможно!\n"
            "— А теперь продай козу.\n"
            "На следующий день бедняк сияет:\n"
            "— Ребе, спасибо! Какое счастье и сколько свободного места в доме!"
        ),
    ),
    JewishAnecdote(
        category="wisdom",
        title="Секрет долгого мира",
        text=(
            "Ученик спрашивает ребе:\n"
            "— Ребе, почему одни люди постоянно ссорятся, а с вами невозможно поругаться?\n"
            "— Всё просто: когда кто-то начинает кричать, я мысленно сразу соглашаюсь, что он великий мудрец, а на сэкономленные нервы пью чай с лимоном."
        ),
    ),
    JewishAnecdote(
        category="wisdom",
        title="О ценности времени",
        text=(
            "— Ребе, почему богатые часто приходят на встречу вовремя, а бедные опаздывают?\n"
            "— Потому что богатый экономит минуты, чтобы заработать, а бедный бережёт удовольствие не торопиться."
        ),
    ),
    JewishAnecdote(
        category="everyday",
        title="Спасибо, что взял деньгами!",
        text=(
            "Потерял Абрам кошелёк с крупной суммой. Долго молился, поднял глаза к небу, вздохнул с облегчением и прошептал:\n"
            "— Спасибо Тебе, Господи, что взял деньгами!"
        ),
    ),
    JewishAnecdote(
        category="everyday",
        title="У доктора Гольдберга",
        text=(
            "— Доктор, я всё время боюсь, что забуду, зачем пришёл.\n"
            "— Не переживайте, давайте сначала рассчитаемся за консультацию, а там вспоминайте сколько угодно!"
        ),
    ),
    JewishAnecdote(
        category="everyday",
        title="В купе поезда",
        text=(
            "В одесском поезде едут двое. Через три часа молчания один смотрит на другого:\n"
            "— Простите, вы, случайно, не из Бердичева?\n"
            "— Нет, из Жмеринки. А что?\n"
            "— Удивительно... Такой интеллигентный вид, и вдруг из Жмеринки!"
        ),
    ),
    JewishAnecdote(
        category="everyday",
        title="Прогноз погоды по-одесски",
        text=(
            "— Изя, ты слышал, завтра обещают сильный ливень!\n"
            "— Ну и прекрасно: в дождь меньше людей на улице, значит, конкуренция за скамейку в парке падает вдвое."
        ),
    ),
    JewishAnecdote(
        category="everyday",
        title="Чай без сахара",
        text=(
            "Сидят двое в гостях. Хозяин спрашивает:\n"
            "— Абрам, ты будешь чай с сахаром или с лимоном?\n"
            "— Можно без лимона... Но если лимона нет — можно без чая!"
        ),
    ),
)


_HEROES = ("Рабинович", "Мойша", "Изя", "Абрам", "Фима", "дядя Сёма", "старый Хаим")
_PLACES = (
    "на Привозе",
    "на Дерибасовской",
    "в одесском трамвае",
    "в лавке старого Каца",
    "на бульваре у Дюка",
    "у входа в синагогу",
)


def _gen_rabinovich(rng: random.Random) -> JewishAnecdote:
    hero = rng.choice(_HEROES)
    partner = rng.choice([h for h in _HEROES if h != hero])
    place = rng.choice(_PLACES)
    item, cheap, fair = rng.choice(
        [
            ("зонтик", "двести", "сто пятьдесят"),
            ("старый патефон", "тысячу", "шестьсот"),
            ("карманные часы", "пятьсот", "триста"),
            ("самовар", "восемьсот", "пятьсот"),
            ("шляпу с полями", "триста", "двести"),
        ]
    )
    variants = [
        (
            "Торг без потерь",
            f"Встретились {place} {hero} и {partner}.\n"
            f"— Слушай, {partner}, купи у меня {item}! Всего {cheap} рублей, почти даром.\n"
            f"— За {cheap}? Да ему красная цена — {fair}!\n"
            f"— Так я и говорю: давай {fair}, но рассказывать всем будешь, что сторговался с двух тысяч!",
        ),
        (
            "Двойная бухгалтерия",
            f"{hero} открыл новое дело {place}. Через месяц заглядывает {partner}:\n"
            f"— Ну как бизнес? Прибыль уже пошла?\n"
            f"— Ой, {partner}, оборот бешеный! Только расходы всё время обгоняют доходы на два поворота, зато все думают, что я миллионер.",
        ),
        (
            "Коммерческая тайна",
            f"— {hero}, почему ты продаёшь {item} дороже, чем на соседнем углу?\n"
            f"— На соседнем углу просто продают вещь, а у меня — вещь плюс хорошее настроение и бесплатный совет от души!",
        ),
    ]
    title, text = rng.choice(variants)
    return JewishAnecdote(category="rabinovich", title=title, text=text, is_generated=True)


def _gen_family(rng: random.Random) -> JewishAnecdote:
    husband = rng.choice(("Мойша", "Абрам", "Сёма", "Фима", "Яша"))
    wife = rng.choice(("Сара", "Циля", "Роза", "Белла", "Софочка"))
    variants = [
        (
            "Тонкий расчёт",
            f"— {husband}, почему ты уже полчаса смотришь в нашу сберкнижку?\n"
            f"— Пытаюсь понять, {wife}, кто из нас двоих вчера экономил, а кто — просто красиво жил!",
        ),
        (
            "Семейная дипломатия",
            f"{wife} строго спрашивает:\n"
            f"— {husband}, скажи честно: тебе больше нравится мой борщ или мамин фаршмак?\n"
            f"— {wife}, золотце, после такого вопроса любой умный человек сначала говорит «конечно твой», а потом на всякий случай хвалит тёщу!",
        ),
        (
            "Шестьдесят лет вместе",
            f"Спрашивают у {husband} и {wife} в золотую свадьбу:\n"
            f"— Неужели за все годы ни разу не хотели развестись?\n"
            f"— Поругаться хотели часто, но как доходили до делёжки сервиза и дачи — сразу мирились из экономии на юристах!",
        ),
    ]
    title, text = rng.choice(variants)
    return JewishAnecdote(category="family", title=title, text=text, is_generated=True)


def _gen_wisdom(rng: random.Random) -> JewishAnecdote:
    asker = rng.choice(("Изя", "Мойша", "Абрам", "молодой Хаим", "студент Сёма"))
    variants = [
        (
            "Ответ мудреца",
            f"Пришёл {asker} к ребе:\n"
            f"— Ребе, я никак не могу выбрать: вложить деньги в дело или оставить под матрасом?\n"
            f"— Знаешь, {asker}, на чём бы ты ни остановился — всё равно потом скажешь жене, что это она посоветовала.",
        ),
        (
            "Секрет спокойствия",
            f"— Ребе, как научиться не расстраиваться из-за пустяков?\n"
            f"— Очень просто: каждый раз, когда случается неприятность, спроси себя: «Можно ли это решить чаем и здравым смыслом?» "
            f"Если да — пей чай. Если нет — тем более пей чай!",
        ),
        (
            "Закон вопроса",
            f"— Ребе, почему мудрец часто отвечает вопросом?\n"
            f"— А разве тебе самому не приятнее догадаться, чем просто выслушать готовый ответ?",
        ),
    ]
    title, text = rng.choice(variants)
    return JewishAnecdote(category="wisdom", title=title, text=text, is_generated=True)


def _gen_everyday(rng: random.Random) -> JewishAnecdote:
    hero = rng.choice(_HEROES)
    place = rng.choice(_PLACES)
    variants = [
        (
            "Правильный диагноз",
            f"Заходит {hero} к знакомому терапевту:\n"
            f"— Доктор, когда я поднимаю руку вверх и смотрю на цены в аптеке, у меня сразу колет в боку!\n"
            f"— Так не смотрите на ценники, батенька — сразу станет легче и сердцу, и бюджету!",
        ),
        (
            "Одесская логика",
            f"Встречаются двое {place}:\n"
            f"— Слушай, {hero}, ты куда так спешишь с двумя чемоданами?\n"
            f"— На вокзал! Уезжаю отдыхать: дома слишком тихо, нервы не выдерживают.",
        ),
        (
            "Главное — настрой",
            f"— {hero}, как твоё здоровье?\n"
            f"— Ой, не дождётесь: врачи говорят, что с моим упрямством я переживу даже ремонт у соседей сверху!",
        ),
    ]
    title, text = rng.choice(variants)
    return JewishAnecdote(category="everyday", title=title, text=text, is_generated=True)


_CLASSICS_BY_CATEGORY: dict[str, tuple[JewishAnecdote, ...]] = {
    cat: tuple(a for a in _CLASSIC_ANEKDOTES if a.category == cat)
    for cat in VALID_ANEKDOT_CATEGORIES
}
_GENERATORS_BY_CATEGORY: dict[str, Callable[[random.Random], JewishAnecdote]] = {
    "rabinovich": _gen_rabinovich,
    "family": _gen_family,
    "wisdom": _gen_wisdom,
    "everyday": _gen_everyday,
}


class JewishAnecdoteGenerator:
    """Generates classic and combinatorially varied Jewish anecdotes without immediate repeats."""

    def __init__(self, *, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._recent_texts: deque[str] = deque(maxlen=25)

    def generate(self, category: str = "mix") -> JewishAnecdote:
        target = (
            self._rng.choice(VALID_ANEKDOT_CATEGORIES)
            if category == "mix" or category not in VALID_ANEKDOT_CATEGORIES
            else category
        )

        classics = _CLASSICS_BY_CATEGORY[target]
        proc_fn = _GENERATORS_BY_CATEGORY[target]

        candidate: JewishAnecdote | None = None
        for _ in range(14):
            use_procedural = self._rng.random() < 0.45 or not classics
            picked = proc_fn(self._rng) if use_procedural else self._rng.choice(classics)
            if picked.text not in self._recent_texts:
                candidate = picked
                break
            candidate = picked

        assert candidate is not None
        self._recent_texts.append(candidate.text)
        return candidate


def format_anekdot_message(
    anecdote: JewishAnecdote,
    *,
    config: BotConfig,
) -> str:
    emoji, cat_title = CATEGORY_META.get(anecdote.category, ("🕎", "Еврейский юмор"))
    gen_badge = "  •  🎲 <i>свежая вариация</i>" if anecdote.is_generated else ""
    body = (
        f"🕎 <b>Еврейский анекдот</b>  •  {emoji} <i>{html.escape(cat_title)}</i>{gen_badge}\n"
        f"<b>«{html.escape(anecdote.title)}»</b>\n\n"
        f"{html.escape(anecdote.text)}"
    )
    return append_ad_to_caption(body, config=config, max_length=4096) or body


def build_anekdot_keyboard(active_category: str = "mix") -> InlineKeyboardMarkup:
    def _btn(cat: str, label: str) -> InlineKeyboardButton:
        text = f"• {label} •" if cat == active_category else label
        return InlineKeyboardButton(text=text, callback_data=f"anek:gen:{cat}")

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn("mix", "🎲 Ещё случайный"),
                _btn("rabinovich", "💰 Одесса"),
            ],
            [
                _btn("family", "🏠 Семья"),
                _btn("wisdom", "🕎 Ребе"),
                _btn("everyday", "🎩 Быт"),
            ],
        ]
    )


def register_anekdot_handlers(
    router: Router,
    *,
    generator: JewishAnecdoteGenerator,
    config: BotConfig,
) -> None:
    """Attach /anekdot (/anek, /joke, /evrey) commands and category buttons onto router."""

    @router.message(Command("anekdot", "anek", "joke", "evrey"))
    async def cmd_anekdot(message: Message, command: CommandObject) -> None:
        category = parse_anekdot_category(command.args) or "mix"
        anecdote = generator.generate(category)
        await message.answer(
            format_anekdot_message(anecdote, config=config),
            parse_mode=ParseMode.HTML,
            reply_markup=build_anekdot_keyboard(category),
        )

    @router.callback_query(F.data.startswith("anek:gen:"))
    async def handle_anekdot_callback(callback: CallbackQuery) -> None:
        if callback.message is None:
            return
        cat = (callback.data or "").split(":")[-1]
        if cat not in VALID_ANEKDOT_CATEGORIES and cat != "mix":
            cat = "mix"
        anecdote = generator.generate(cat)
        text = format_anekdot_message(anecdote, config=config)
        kb = build_anekdot_keyboard(cat)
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
