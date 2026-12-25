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

VALID_SKAZKA_CATEGORIES = ("soldier", "barin", "pop", "devil")

SKAZKA_CATEGORY_META: dict[str, tuple[str, str]] = {
    "soldier": ("🪖", "Солдат и смекалка"),
    "barin": ("👑", "Барин и мужик"),
    "pop": ("🔔", "Поп и работник"),
    "devil": ("👹", "Чёрт и диковинка"),
}

_SKAZKA_ALIASES: dict[str, str] = {
    "mix": "mix",
    "all": "mix",
    "random": "mix",
    "микс": "mix",
    "случайная": "mix",
    "любая": "mix",
    "soldier": "soldier",
    "soldat": "soldier",
    "солдат": "soldier",
    "служивый": "soldier",
    "смекалка": "soldier",
    "barin": "barin",
    "muzhik": "barin",
    "барин": "barin",
    "мужик": "barin",
    "помещик": "barin",
    "pop": "pop",
    "priest": "pop",
    "поп": "pop",
    "дьяк": "pop",
    "работник": "pop",
    "devil": "devil",
    "chert": "devil",
    "чёрт": "devil",
    "черт": "devil",
    "бес": "devil",
    "нечистый": "devil",
}


@dataclass(frozen=True, slots=True)
class RussianZavetSkazka:
    category: str
    title: str
    text: str
    moral: str
    is_generated: bool = False


def parse_skazka_category(arg: str | None) -> str | None:
    if not arg:
        return None
    token = arg.strip().lower().split()[0]
    return _SKAZKA_ALIASES.get(token)


_CLASSIC_SKAZKI: tuple[RussianZavetSkazka, ...] = (
    RussianZavetSkazka(
        category="soldier",
        title="Говоруха на печи",
        text=(
            "Шёл отставной солдат мимо богатой избы, да только хозяйка прижимиста была: говорит, и корки сухой нет, и заночевать негде. "
            "Солдат не растерялся, достал из ранца деревянную ложку, покрутил её у уха и прошептал:\n"
            "— Эх, матушка, жаль! Ложка у меня заветная — слышит, где в доме пироги с печёнкой спрятаны, да где брага под половицей стоит.\n"
            "Приложил ложку к лавке — «Вот тут, — говорит, — три калача!» Приложил к печке — «А тут утка жареная томится!» "
            "Хозяйка ахнула: «Нечистое дело, или колдун!» — сама на стол всё выставила, лишь бы служивый чудесную ложку в избе не оставлял."
        ),
        moral="Не всяк колдун, кто глазами зоркий, да у голодного и ложка разговаривает.",
    ),
    RussianZavetSkazka(
        category="soldier",
        title="Волшебный мешок с тремя узлами",
        text=(
            "Напросился служивый к жадному купцу на постой. Купец спит на перине, а солдата в сени на рогожку прогнал. "
            "Только захрапел купец, солдат впустил в сени петуха, козу да собачку со двора, а как купец проснулся от гама — "
            "солдат вздохнул важно:\n"
            "— Это, ваше степенство, мои ночные сторожа: пока я сплю, они домовых гоняют. Только без рюмки медовухи на душу не утихомирятся.\n"
            "Купец со страху вынес целый штоф да окорок — лишь бы «сторожа» в спальню не зашли!"
        ),
        moral="Где лестью не возьмёшь — там шуткой да шумом верх одержишь.",
    ),
    RussianZavetSkazka(
        category="soldier",
        title="Как солдат скупца сном накормил",
        text=(
            "Поспорили богатый мельник да проезжий солдат, кому больше приснится добра. Мельник хвалится: «Кому слаще сон приснится, тому и гусь жареный!»\n"
            "Ночью мельник уснул, а солдат тихонько гуся умял. Утром мельник рассказывает: «Приснилось мне, будто по небу золотые телеги катаются!»\n"
            "— Ишь ты! — отвечает солдат. — А мне приснилось, будто ты мне того гуся сам подарил, ну я во сне-то и поужинал, чтобы не портился!"
        ),
        moral="Кто первым за ложку взялся — тому и сны сытнее.",
    ),
    RussianZavetSkazka(
        category="barin",
        title="Барин, мужик и три правды",
        text=(
            "Задумал спесивый барин мужика Ерёму проучить да приказал: «Коли скажешь мне за раз три горьких правды — отпущу с возом пшеницы, а соврёшь — на конюшню!»\n"
            "Ерёма шапку снял, поклонился:\n"
            "— Первая правда: вы, батюшка, сладко спите, а мужик за вас с петухами пашет. "
            "Вторая правда: ваша собака жирнее всей нашей слободы ест. "
            "А третья — хоть бейте, барин, но без нас вы и лаптя себе не сплетёте!\n"
            "Покраснел барин, да делать нечего — велел мешок отсыпать, лишь бы люди не смеялись."
        ),
        moral="Правда глаза колет, зато мешки с зерном исправно носит.",
    ),
    RussianZavetSkazka(
        category="barin",
        title="Хитрый делёж урожая",
        text=(
            "Договорились барин с хитрым мужиком репу да рожь пополам растить: барин, чтобы не прогадать, в первый год выбрал всё, что сверху растёт, а мужику — корешки.\n"
            "Мужик посадил репу: забрал сладкие клубни, а барину ботву на телегу свалил. Рассердился барин на другой год: «Теперь мне всё, что в земле, а тебе вершки!»\n"
            "Мужик взял да посеял пшеницу. С тех пор барин зарекся с крестьянином наперёд загадывать."
        ),
        moral="Не хватай верх, коли не знаешь, что под землёй схоронено.",
    ),
    RussianZavetSkazka(
        category="barin",
        title="Загадка про кобылу и указ",
        text=(
            "Захотел барин у мужика лучшую кобылу за бесценок отсудить и загадал загадку: «Что на свете быстрее ветра, жирнее земли и милее всего?»\n"
            "Помещичий прихлебатель сказал: «Быстрее — ваш скакун, жирнее — ваша усадьба, милее — ваше жалованье». "
            "А мужикова дочка Фёкла ответила иначе: «Быстрее всего — мысль человечья, жирнее — матушка-земля кормилица, а милее — крепкий сон после честной работы».\n"
            "Барин хотел было придраться, да гости засмеялись — пришлось кобылу в покое оставить."
        ),
        moral="Острый язык иной раз крепче дубины двор стережёт.",
    ),
    RussianZavetSkazka(
        category="pop",
        title="Поп и чудесная кадушка",
        text=(
            "Был у жадного попа работник Тимоха: кормил его поп одной болтушкой, а себе — сметану да мёд в чулане держал.\n"
            "Подглядел Тимоха, где кадушка с мёдом стоит, вымазал себе усы да напел попу утром:\n"
            "— Беда, батюшка! Ночью у вас в чулане пчёлы взбунтовались, хотели весь мёд обратно унести — я еле отбился, только чуток в усы попало!\n"
            "Поп сунулся в чулан — кадушка пуста! А ругаться совестно: ведь «от пчёл же спасал»."
        ),
        moral="На чужом меду не экономь, а то и пчёлы с усами прилетят.",
    ),
    RussianZavetSkazka(
        category="pop",
        title="Как дьяк с попом барана делили",
        text=(
            "Подарили прихожане попу да дьяку одного жирного барана на двоих. Стали спорить, кому лучший кусок достанется.\n"
            "Поп говорит: «Мне — по сану перед, а тебе — остатки!» Дьяк хитрит: «А по писанию последние будут первыми!»\n"
            "Пока они цитатами кидались да бороды теребили, баран верёвку перегрыз и удрал обратно в стадо. Сидят теперь оба с цитатами, да без шашлыка."
        ),
        moral="Пока двое за чужую шкуру спорят — шкура на своих ногах уходит.",
    ),
    RussianZavetSkazka(
        category="pop",
        title="Тёплый тулуп для мороза",
        text=(
            "Поехал зимой поп с работником в соседний уезд. Поп в собольем тулупе сидит, зубами стучит, а работник в одном кафтане на облучке поёт.\n"
            "— Нешто тебе не холодно?! — диву даётся поп.\n"
            "— Никак нет, батюшка! У меня тулуп на семь ветров подбит, да в нём все дырки насквозь продувает: один ветер влетит, другой его тут же выгоняет — так и не задерживается мороз!"
        ),
        moral="Весёлый нрав иной шубы теплее греет.",
    ),
    RussianZavetSkazka(
        category="devil",
        title="Как мужик чёрта в лапти обул",
        text=(
            "Пристал на лесной дороге к мужику Вавиле мелкий бесёнок: «Продай душу за мешок серебра!»\n"
            "Вавила почесал затылок:\n"
            "— Мешок серебра дело хорошее, только я мужик грамотный — давай условие: принесёшь мне такую штуку, чтоб и ветер в неё дул, и баба в ней замолкала, да чтоб без дна была!\n"
            "Чёрт три ночи в преисподней кумекал, чуть рога не стёр — не придумал ничего. Бросил мешок со злости в канаву и сбежал. "
            "А Вавила поднял серебро и усмехнулся: «Эх, бестолковый! Обычную балалайку не угадал!»"
        ),
        moral="Не всяк рогатый умнее русского мужика с балалайкой.",
    ),
    RussianZavetSkazka(
        category="devil",
        title="Баба хитрее нечистого",
        text=(
            "Поселился в старой бане бес да стал мужиков пугать. Никто веник запарить не смеет! Вызвалась одна дошлая бабка Марфа — пришла в баню с решетом и лучиной.\n"
            "— Ты чего притащилась?! — рычит бес из-под полка.\n"
            "— А вот, касатик, хочу три ушата воды этим решетом натаскать, чтоб тебя сварить да на базар отнести!\n"
            "Заглянул бес, глядит — старуха упёртая, до утра и впрямь натаскает! Вылетел в окошко с визгом, только пятки сверкнули."
        ),
        moral="От упрямой бабки да от решета и нечистый без оглядки бежит.",
    ),
    RussianZavetSkazka(
        category="devil",
        title="Спор на болоте",
        text=(
            "Вышел чёрт из омута и предложил кузнецу Игнату побороться: кто кого громче пересвистит — тому и клад под корягой.\n"
            "Чёрт свистнул — с берёз все листья осыпались! «Ну, теперь твой черёд!»\n"
            "Игнат повязал чёрту глаза кушаком — чтоб, мол, не ослеп от богатырского свиста — да как огрел по макушке деревянной колотушкой!\n"
            "— Ох! — взвыл чёрт. — Ничего ж не слышно, только искры из глаз посыпались!\n"
            "— То-то же! У нас на кузне свист такой — сразу в оба уха искры бьют!"
        ),
        moral="На всякую хитрость найдётся кузнец с колотушкой.",
    ),
)


_ZACHINY = (
    "В некотором уезде, где петухи по праздникам в городки играли,",
    "За тремя оврагами, в селе Верхние Перемёты,",
    "В стародавние времена, когда квас слаще мёда был,",
    "Не за горами, а прямо за околицей у старого моста,",
)
_HEROES_SOLDIER = ("служивый Ерёма", "бывалый солдат Лука", "капрал Сидор", "отставной драгун Мирон")
_HEROES_MUZHIK = ("хитрый мужик Прохор", "кум Терентий", "мужик Вавила", "смекалистая девка Акулина")
_BARINS = ("спесивый барин Пузобрюхов", "жадный помещик Скрягин", "самодур Брюховозов")
_POPS = ("толстый поп Варфоломей", "прижимистый дьяк Фалалей", "жадный причетник Кузьма")
_DEVILS = ("хромой бесёнок Ерошка", "болотный чёрт Шмыга", "рогатый хитрец из омута")
_MORALS = (
    "Сказка ложь, да в ней намёк — кто смекливый, тот и в плюсе!",
    "Вот так и водится на Руси: ум да шутка всякий замок откроют.",
    "Кто в сказку не поверил — пускай пойдёт да у барина переспросит!",
    "Хитростью да присказкой и гору свернуть можно, лишь бы квас не прокис.",
)


def _gen_soldier(rng: random.Random) -> RussianZavetSkazka:
    zachin = rng.choice(_ZACHINY)
    hero = rng.choice(_HEROES_SOLDIER)
    item, trick = rng.choice(
        [
            ("старая фляга", "«заговорённой от скуки водой»"),
            ("солдатская шинель", "«непромокаемой от бабьих слёз»"),
            ("медная пуговица", "«золотой монетой заморского султана»"),
            ("кривая трубка", "«волшебным свистком на удачу»"),
        ]
    )
    text = (
        f"{zachin} зашёл на ночлег {hero}. Хозяйка хотела отказать, да увидела, как он {item} на стол кладёт.\n"
        f"— Это что за чудо? — спрашивает.\n"
        f"— Эх, хозяйка, — вздыхает {hero}, — вещь заветная: назовём её {trick}. Стоит только возле кастрюли положить — сама ужин накрывает!\n"
        f"Пока хозяйка в чулане за сметаной бегала проверять, {hero} и поужинал всласть, да ещё с собой краюху на дорогу выменял."
    )
    return RussianZavetSkazka(
        category="soldier",
        title="Заветная диковинка служивого",
        text=text,
        moral=rng.choice(_MORALS),
        is_generated=True,
    )


def _gen_barin(rng: random.Random) -> RussianZavetSkazka:
    zachin = rng.choice(_ZACHINY)
    hero = rng.choice(_HEROES_MUZHIK)
    barin = rng.choice(_BARINS)
    tax = rng.choice(("три воза сена", "бочку солёных огурцов", "две дюжины пирогов", "лучшего гуся"))
    text = (
        f"{zachin} вздумал {barin} наложить на деревню новый оброк — брать {tax} за то, что тень от его усадьбы на огород падает.\n"
        f"Вышел вперёд {hero}, почесал бороду и поклонился в пояс:\n"
        f"— Всё верно, ваша светлость! Только и с вас тогда причитается: ведь наш дым из печных труб вверх летит — ваши облака коптит да тучи греет!\n"
        f"Задумался {barin}, попробовал на бумаге прикинуть — выходит, ещё и должен остался. Махнул рукой да отменил оброк от греха подальше."
    )
    return RussianZavetSkazka(
        category="barin",
        title="Налог на тень и дым",
        text=text,
        moral=rng.choice(_MORALS),
        is_generated=True,
    )


def _gen_pop(rng: random.Random) -> RussianZavetSkazka:
    zachin = rng.choice(_ZACHINY)
    hero = rng.choice(_HEROES_MUZHIK)
    pop = rng.choice(_POPS)
    dish = rng.choice(("жареный поросёнок", "целый крынка топлёных сливок", "большой пирог с грибами", "горшок сладкой кутьи"))
    text = (
        f"{zachin} нанял {pop} себе работника — да такого, чтоб работал за троих, а ел за четверть.\n"
        f"Вот разглядел {hero}, что в трапезной остывает {dish}, и шепчет на ухо:\n"
        f"— Батюшка, а ведь коты на завалинке шепчутся, будто вы от прихожан вкусное прячете!\n"
        f"Испугался {pop} дурной молвы: «Бери скорей, неси на двор да скажи котам, что я с людьми делюсь!»\n"
        f"Так {hero} весь месяц на пару с воображаемыми котами пировал."
    )
    return RussianZavetSkazka(
        category="pop",
        title="Заговор на котах",
        text=text,
        moral=rng.choice(_MORALS),
        is_generated=True,
    )


def _gen_devil(rng: random.Random) -> RussianZavetSkazka:
    zachin = rng.choice(_ZACHINY)
    hero = rng.choice(_HEROES_MUZHIK)
    devil = rng.choice(_DEVILS)
    task = rng.choice(
        (
            "завязать бантиком весенний ветер",
            "пересчитать все иголки на сосне за околицей",
            "выпрямить кузнечику коленки наоборот",
            "насушить дыму в мешок на зиму",
        )
    )
    text = (
        f"{zachin} выскочил перед путником {devil} и потребовал плату за проход через мостик.\n"
        f"Но {hero} не оробел:\n"
        f"— Плату дам царскую, коли исполнишь сущий пустяк: надобно тебе {task}!\n"
        f"Пыхтел-кряхтел {devil} до третьих петухов, чуть хвост узлом не завязал — ничего не вышло. "
        f"Плюнул с досады, подарил шапку золотых, лишь бы {hero} над ним по уезду байки не травил!"
    )
    return RussianZavetSkazka(
        category="devil",
        title="Непосильный обет на мостике",
        text=text,
        moral=rng.choice(_MORALS),
        is_generated=True,
    )


_CLASSICS_BY_CATEGORY: dict[str, tuple[RussianZavetSkazka, ...]] = {
    cat: tuple(s for s in _CLASSIC_SKAZKI if s.category == cat)
    for cat in VALID_SKAZKA_CATEGORIES
}
_GENERATORS_BY_CATEGORY: dict[str, Callable[[random.Random], RussianZavetSkazka]] = {
    "soldier": _gen_soldier,
    "barin": _gen_barin,
    "pop": _gen_pop,
    "devil": _gen_devil,
}


class ZavetSkazkaGenerator:
    """Generates classic and procedurally varied Russian 'zavetnye skazki'."""

    def __init__(self, *, rng: random.Random | None = None) -> None:
        self._rng = rng or random.Random()
        self._recent_texts: deque[str] = deque(maxlen=25)

    def generate(self, category: str = "mix") -> RussianZavetSkazka:
        target = (
            self._rng.choice(VALID_SKAZKA_CATEGORIES)
            if category == "mix" or category not in VALID_SKAZKA_CATEGORIES
            else category
        )

        classics = _CLASSICS_BY_CATEGORY[target]
        proc_fn = _GENERATORS_BY_CATEGORY[target]

        candidate: RussianZavetSkazka | None = None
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


def format_skazka_message(
    skazka: RussianZavetSkazka,
    *,
    config: BotConfig,
) -> str:
    emoji, cat_title = SKAZKA_CATEGORY_META.get(skazka.category, ("🪆", "Заветная байка"))
    gen_badge = "  •  🎲 <i>свежая вариация</i>" if skazka.is_generated else ""
    body = (
        f"🪆 <b>Русская заветная сказка</b>  •  {emoji} <i>{html.escape(cat_title)}</i>{gen_badge}\n"
        f"<b>«{html.escape(skazka.title)}»</b>\n\n"
        f"{html.escape(skazka.text)}\n\n"
        f"<i>👉 {html.escape(skazka.moral)}</i>"
    )
    return append_ad_to_caption(body, config=config, max_length=4096) or body


def build_skazka_keyboard(active_category: str = "mix") -> InlineKeyboardMarkup:
    def _btn(cat: str, label: str) -> InlineKeyboardButton:
        text = f"• {label} •" if cat == active_category else label
        return InlineKeyboardButton(text=text, callback_data=f"skaz:gen:{cat}")

    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                _btn("mix", "🎲 Ещё сказка"),
                _btn("soldier", "🪖 Солдат"),
            ],
            [
                _btn("barin", "👑 Барин"),
                _btn("pop", "🔔 Поп"),
                _btn("devil", "👹 Чёрт"),
            ],
        ]
    )


def register_skazka_handlers(
    router: Router,
    *,
    generator: ZavetSkazkaGenerator,
    config: BotConfig,
) -> None:
    """Attach /skazka (/zavet, /tales, /bayka) commands and theme buttons onto router."""

    @router.message(Command("skazka", "zavet", "tales", "bayka"))
    async def cmd_skazka(message: Message, command: CommandObject) -> None:
        category = parse_skazka_category(command.args) or "mix"
        skazka = generator.generate(category)
        await message.answer(
            format_skazka_message(skazka, config=config),
            parse_mode=ParseMode.HTML,
            reply_markup=build_skazka_keyboard(category),
        )

    @router.callback_query(F.data.startswith("skaz:gen:"))
    async def handle_skazka_callback(callback: CallbackQuery) -> None:
        if callback.message is None:
            return
        cat = (callback.data or "").split(":")[-1]
        if cat not in VALID_SKAZKA_CATEGORIES and cat != "mix":
            cat = "mix"
        skazka = generator.generate(cat)
        text = format_skazka_message(skazka, config=config)
        kb = build_skazka_keyboard(cat)
        await callback.answer("Сказка готова!")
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
