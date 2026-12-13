"""Платёжный календарь (направление D, S16 → V2 S16.1).

Отвечает на вопрос «хватит ли денег в каждой половине месяца на её платежи».
Месяц ВСЕГДА делится по 15-му числу на две плитки-отрезка:

* отрезок ①  «Оплатить до 15-го»          — дни 1…15;
* отрезок ②  «Оплатить до конца месяца»    — дни 16…конец.

Плановый доход (income-подкатегория) может приходить НЕСКОЛЬКО раз в месяц
(``categories.income_schedule`` = ``[{"day", "amount"}, …]``; фолбэк — одна выплата
``expected_day``/``expected_amount``). Каждая выплата и каждый платёж/долг попадают
в свой отрезок ПО ДАТЕ.

Просрочка (неоплаченное обязательство, чей отрезок уже в прошлом) ПЕРЕНОСИТСЯ вперёд
и показывается в текущем (ближайшем незакрытом) отрезке — с пометкой «просрочен» и
исходной датой. Ручной перенос платежа между двумя половинами — постоянный флаг
``segment_override`` (1|2|NULL).

Ответ строится за КОНКРЕТНЫЙ месяц (степпер на «Аналитике»); по умолчанию — текущий
месяц в часовом поясе пользователя. Расчёт — read-only агрегат поверх
``categories``/``bills``/``bill_marks``/``debts``. «Останется» считается ИЗОЛИРОВАННО
в каждой половине (доход половины − её платежи), без переноса остатка между плитками.
"""

from __future__ import annotations

from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import Bill, BillMark, Category, Debt, Transaction, User

BOUNDARY = 15  # фиксированная граница половин месяца

_MONTHS_SHORT = [
    "", "янв", "фев", "мар", "апр", "мая", "июн",
    "июл", "авг", "сен", "окт", "ноя", "дек",
]


def _user_today(tz_name: Optional[str]) -> date:
    """«Сегодня» в часовом поясе пользователя (fallback — локальная дата сервера)."""
    if tz_name:
        try:
            from datetime import datetime
            from zoneinfo import ZoneInfo

            return datetime.now(ZoneInfo(tz_name)).date()
        except Exception:  # noqa: BLE001  (нет zoneinfo / неизвестная зона)
            pass
    return date.today()


def _clamp_day(day: int, year: int, month: int) -> int:
    """Число-срок → фактический день месяца (клампим к последнему, напр. 31 → 30)."""
    last = monthrange(year, month)[1]
    return min(max(int(day), 1), last)


def _half(day: int) -> int:
    """Половина месяца по дню: 1 (1…15) или 2 (16…конец)."""
    return 1 if day <= BOUNDARY else 2


def _half_ord(year: int, month: int, half: int) -> int:
    """Глобальный порядковый номер половины — для сравнения «раньше/позже»."""
    return (year * 12 + (month - 1)) * 2 + (half - 1)


def _sub_month(year: int, month: int, i: int) -> tuple[int, int]:
    """(год, месяц) на ``i`` месяцев назад."""
    total = year * 12 + (month - 1) - i
    return total // 12, total % 12 + 1


def _origin_label(year: int, month: int, day: int) -> str:
    """Человеческая метка исходной даты просрочки, напр. «с 28 авг»."""
    return f"с {day} {_MONTHS_SHORT[month]}"


def _income_slots(cat: Category, year: int, month: int) -> list[tuple[int, Decimal]]:
    """Список выплат дохода за месяц как (день, сумма).

    Источник — ``income_schedule``; фолбэк — легаси одна выплата
    ``expected_day``/``expected_amount``. Дни клампятся к длине месяца.
    """
    slots: list[tuple[int, Decimal]] = []
    sched = cat.income_schedule if isinstance(cat.income_schedule, list) else None
    if sched:
        for row in sched:
            try:
                day = _clamp_day(int(row["day"]), year, month)
                amount = Decimal(str(row["amount"]))
            except (KeyError, TypeError, ValueError):
                continue
            if amount > 0:
                slots.append((day, amount))
    elif cat.expected_day is not None and cat.expected_amount is not None:
        slots.append((_clamp_day(int(cat.expected_day), year, month), Decimal(str(cat.expected_amount))))
    return slots


@dataclass
class CashflowItem:
    kind: str                         # 'bill' | 'debt'
    id: int
    title: str
    emoji: Optional[str]
    day: int
    amount: Decimal
    category_name: Optional[str] = None
    counterparty: Optional[str] = None
    override: Optional[int] = None     # segment_override: 1 | 2 | None (авто)
    overdue: bool = False              # срок уже прошёл
    paid: bool = False                 # обязательство закрыто полностью (bill_mark / долг возвращён)
    paid_amount: Decimal = Decimal("0")  # сколько уже оплачено/возвращено (для прогресса; долг — частично)
    origin_label: Optional[str] = None  # «с 28 авг» — исходная дата (для блока «Просрочено»)
    origin_period: Optional[str] = None  # 'YYYY-MM' исходного инстанса — чтобы отметить оплату

    @property
    def overridden(self) -> bool:
        return self.override in (1, 2)


@dataclass
class CashflowIncome:
    name: str
    group: str
    emoji: Optional[str]
    day: int
    amount: Decimal
    actual: bool = False               # True — деньги уже пришли (сумма фактическая), иначе плановая
    planned_amount: Optional[Decimal] = None  # плановая сумма выплаты (для сравнения с фактом)


@dataclass
class CashflowSegment:
    index: int
    label: str
    incomes: list[CashflowIncome] = field(default_factory=list)
    items: list[CashflowItem] = field(default_factory=list)

    @property
    def expected_income(self) -> Decimal:
        return sum((i.amount for i in self.incomes), Decimal("0"))

    @property
    def obligations(self) -> Decimal:
        """«К оплате» — ВЕСЬ план половины: оплаченные + неоплаченные обязательства.

        Считаем целиком (а не только неоплаченное), чтобы «Останется» не менялось
        при отметке платежа оплаченным — деньги-то уже ушли.
        """
        return sum((it.amount for it in self.items), Decimal("0"))

    @property
    def paid_amount(self) -> Decimal:
        """Сколько уже оплачено/возвращено в половине (для строки прогресса).

        Платёж — вся сумма либо 0; долг — фактически возвращённая часть (может быть < суммы).
        """
        return sum((it.paid_amount for it in self.items), Decimal("0"))

    @property
    def coverage(self) -> Decimal:
        return self.expected_income - self.obligations


@dataclass
class CashflowPlan:
    month: str
    today: date
    boundary_day: int
    segments: list[CashflowSegment]
    # Просрочка прошлых месяцев (неоплаченные инстансы) — отдельным блоком, не в половинах.
    overdue: list[CashflowItem] = field(default_factory=list)


def _parse_month(month: Optional[str], today: date) -> tuple[int, int]:
    """'YYYY-MM' → (год, месяц); мусор/пусто → текущий месяц пользователя."""
    if month:
        try:
            year, mon = month.split("-")
            y, m = int(year), int(mon)
            if 1 <= m <= 12:
                return y, m
        except (ValueError, AttributeError):
            pass
    return today.year, today.month


async def build_plan(
    session: AsyncSession, user: User, month: Optional[str] = None
) -> CashflowPlan:
    """Собирает две плитки платёжного календаря за месяц ``month`` (по умолчанию — текущий)."""
    today = _user_today(user.timezone)
    year, mon = _parse_month(month, today)
    period = f"{year:04d}-{mon:02d}"

    seg1 = CashflowSegment(index=1, label="Оплатить до 15-го")
    seg2 = CashflowSegment(index=2, label="Оплатить до конца месяца")

    # ── 1. Плановые доходы: раскладываем выплаты по половинам ──────────────
    inc_rows = await session.execute(
        select(Category).where(
            Category.user_id == user.id,
            Category.article == "income",
            Category.is_archived == False,  # noqa: E712
        )
    )
    inc_cats = inc_rows.scalars().all()
    # Фактические поступления месяца по доходным категориям: пока выплата не пришла — в плитке
    # плановая сумма из бюджета, как только пришла — фактическая.
    month_start = date(year, mon, 1)
    month_end = date(year, mon, monthrange(year, mon)[1])
    actual_rows = (
        await session.execute(
            select(Transaction)
            .where(
                Transaction.user_id == user.id,
                Transaction.article == "income",
                Transaction.category_id.in_([c.id for c in inc_cats] or [0]),
                Transaction.date >= month_start,
                Transaction.date <= month_end,
            )
            .order_by(Transaction.date, Transaction.id)
        )
    ).scalars().all()
    actual_by_cat: dict[int, list[Transaction]] = {}
    for t in actual_rows:
        actual_by_cat.setdefault(t.category_id, []).append(t)

    for c in inc_cats:
        slots = sorted(_income_slots(c, year, mon))
        txs = actual_by_cat.get(c.id, [])
        # k-я фактическая выплата закрывает k-ю плановую (по порядку дат); лишние поступления
        # сверх плана тоже учитываются (в половине своей даты), невыплаченные слоты остаются планом.
        for k in range(max(len(slots), len(txs))):
            if k < len(txs):
                t = txs[k]
                planned = slots[k][1] if k < len(slots) else None
                tday = t.date.day
                (seg1 if tday <= BOUNDARY else seg2).incomes.append(
                    CashflowIncome(
                        name=c.name, group=c.group, emoji=c.emoji, day=tday,
                        amount=Decimal(str(t.amount)), actual=True, planned_amount=planned,
                    )
                )
            else:
                day, amount = slots[k]
                (seg1 if day <= BOUNDARY else seg2).incomes.append(
                    CashflowIncome(
                        name=c.name, group=c.group, emoji=c.emoji, day=day,
                        amount=amount, planned_amount=amount,
                    )
                )

    # ── 2. Кандидаты-обязательства (bills за окно [M−1; M], debts — все открытые) ──
    cats = {
        c.id: c
        for c in (
            await session.execute(select(Category).where(Category.user_id == user.id))
        ).scalars().all()
    }
    bills = (
        await session.execute(
            select(Bill).where(Bill.user_id == user.id, Bill.is_active.is_(True))
        )
    ).scalars().all()

    # Смотрим ли мы ТЕКУЩИЙ месяц? Только в нём подтягиваем просрочку из прошлого
    # (BILLS_LOOKBACK месяцев назад); на других месяцах — лишь свои инстансы.
    is_current_view = (year == today.year and mon == today.month)
    # Неоплаченные платежи прошлых месяцев всплывают как просрочка. Глубина ограничена: у платежа
    # нет достоверной даты создания, а «без отметки» значит «не оплачен», поэтому без предела
    # любой давний платёж считался бы просроченным за всю историю.
    BILLS_LOOKBACK = 2

    periods_needed = [period]
    if is_current_view:
        for i in range(1, BILLS_LOOKBACK + 1):
            py, pm = _sub_month(year, mon, i)
            periods_needed.append(f"{py:04d}-{pm:02d}")
    marks = {
        (m.bill_id, m.period)
        for m in (
            await session.execute(
                select(BillMark).where(
                    BillMark.user_id == user.id, BillMark.period.in_(periods_needed)
                )
            )
        ).scalars().all()
    }

    def _add_item(seg: CashflowSegment, item: CashflowItem) -> None:
        # Ручной перенос между половинами ЭТОГО месяца имеет приоритет над датой.
        target = seg
        if item.override == 1:
            target = seg1
        elif item.override == 2:
            target = seg2
        target.items.append(item)

    overdue_items: list[CashflowItem] = []

    # bills — повторяющиеся (одна запись, срок = число месяца). Раскладываем ДВА независимых
    # среза, без задвоения в пределах одного среза:
    #   (a) инстанс просматриваемого месяца → своя половина по дате (даже если срок уже прошёл —
    #       остаётся в половине с пометкой «просрочен»);
    #   (b) неоплаченные инстансы ПРОШЛЫХ месяцев (окно BILLS_LOOKBACK, только в текущем виде) →
    #       отдельный блок «Просрочено».
    # NB: НЕ фильтруем по created_at — колонка добавлена миграцией задним числом (у старых строк
    #     стоит время миграции, а не реальный возраст), поэтому как признак «существовал тогда»
    #     она недостоверна и скрывала настоящую просрочку.
    max_back = BILLS_LOOKBACK if is_current_view else 0
    for b in bills:
        cat = cats.get(b.category_id)
        if cat is None or cat.is_archived:
            continue  # подкатегорию удалили/архивировали — платёж не показываем
        # (a) инстанс просматриваемого месяца — кладём ВСЕГДА, оплаченный помечаем `paid`
        #     (не выкидываем: иначе «Останется» растёт, а оплаченное исчезает из плитки).
        is_paid = (b.id, period) in marks
        nday = _clamp_day(int(b.due_day), year, mon)
        if is_current_view and not is_paid and date(year, mon, nday) < today:
            # срок в ЭТОМ месяце уже прошёл → красный блок «Просрочено» (не в половину)
            overdue_items.append(
                CashflowItem(
                    kind="bill",
                    id=b.id,
                    title=b.title,
                    emoji=cat.emoji if cat else None,
                    day=nday,
                    amount=Decimal(str(b.amount)),
                    category_name=cat.name if cat else None,
                    overdue=True,
                    origin_label=_origin_label(year, mon, nday),
                    origin_period=period,
                )
            )
        else:
            _add_item(
                seg1 if nday <= BOUNDARY else seg2,
                CashflowItem(
                    kind="bill",
                    id=b.id,
                    title=b.title,
                    emoji=cat.emoji if cat else None,
                    day=nday,
                    amount=Decimal(str(b.amount)),
                    category_name=cat.name if cat else None,
                    override=b.segment_override if b.segment_override in (1, 2) else None,
                    overdue=False,
                    paid=is_paid,
                    paid_amount=Decimal(str(b.amount)) if is_paid else Decimal("0"),
                ),
            )
        # (b) просрочка прошлых месяцев
        for i in range(1, max_back + 1):
            iy, im = _sub_month(year, mon, i)
            if (b.id, f"{iy:04d}-{im:02d}") in marks:
                continue  # оплачен за тот период
            nday = _clamp_day(int(b.due_day), iy, im)
            if date(iy, im, nday) >= today:
                continue  # срок ещё не наступил (не просрочен)
            overdue_items.append(
                CashflowItem(
                    kind="bill",
                    id=b.id,
                    title=b.title,
                    emoji=cat.emoji if cat else None,
                    day=nday,
                    amount=Decimal(str(b.amount)),
                    category_name=cat.name if cat else None,
                    overdue=True,
                    origin_label=_origin_label(iy, im, nday),
                    origin_period=f"{iy:04d}-{im:02d}",
                )
            )

    # debts: «я должен» со сроком. Срок в просматриваемом месяце → своя половина
    # (как платёж: обязательство = ПОЛНОЕ тело долга, возврат помечается `paid`/`paid_amount`,
    # чтобы «Останется» не менялось при возврате); срок в прошлом → блок «Просрочено».
    # НЕ фильтруем по is_closed: возвращённый долг этого месяца показываем как оплаченный.
    debts = (
        await session.execute(
            select(Debt).where(
                Debt.user_id == user.id,
                Debt.direction == "owe",
                Debt.due_date.is_not(None),
            )
        )
    ).scalars().all()
    for d in debts:
        body = Decimal(str(d.amount))               # тело долга — стабильное обязательство месяца
        returned = min(Decimal(str(d.paid)), body)  # сколько уже возвращено (не больше тела)
        remaining = body - returned
        due = d.due_date
        is_returned = remaining <= 0
        in_view_month = (due.year, due.month) == (year, mon)
        if is_current_view and not is_returned and due < today:
            # срок прошёл (в этом или прошлых месяцах) → красный блок «Просрочено»
            overdue_items.append(
                CashflowItem(
                    kind="debt",
                    id=d.id,
                    title=d.counterparty,
                    emoji="🤝",
                    day=due.day,
                    amount=remaining,
                    counterparty=d.counterparty,
                    overdue=True,
                    origin_label=_origin_label(due.year, due.month, due.day),
                    origin_period=f"{due.year:04d}-{due.month:02d}",
                )
            )
        elif in_view_month:
            _add_item(
                seg1 if due.day <= BOUNDARY else seg2,
                CashflowItem(
                    kind="debt",
                    id=d.id,
                    title=d.counterparty,
                    emoji="🤝",
                    day=due.day,
                    amount=body,
                    counterparty=d.counterparty,
                    override=d.segment_override if d.segment_override in (1, 2) else None,
                    overdue=(not is_returned) and due < today,
                    paid=is_returned,
                    paid_amount=returned,
                ),
            )

    # ── 3. Сортировка: в половинах — просрочка сверху, дальше по дню; в блоке — по дате ──
    for seg in (seg1, seg2):
        seg.incomes.sort(key=lambda i: (i.day, i.name))
        # Оплаченные — вниз; среди неоплаченных просрочка сверху, дальше по дню.
        seg.items.sort(key=lambda it: (it.paid, not it.overdue, it.day, it.title))
    overdue_items.sort(key=lambda it: (it.origin_period or "", it.day, it.title))

    return CashflowPlan(
        month=period,
        today=today,
        boundary_day=BOUNDARY,
        segments=[seg1, seg2],
        overdue=overdue_items,
    )
