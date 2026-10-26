"""Эндпоинты Mini App. Тонкий слой поверх backend/services."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, status
from sqlalchemy import delete, select

from backend.models import Bill, BillMark, Budget, Category, Debt, Transaction
from backend.models import Credit, Goal, User
from backend.services import credits as credits_svc
from backend.services import dayring as dayring_svc
from backend.services import streak as streak_svc
from backend.services import xp as xp_svc
from backend.services import bills as bills_svc
from backend.services import cashflow as cashflow_svc
from backend.services import categories as categories_svc
from backend.services import debts as debts_svc
from backend.services import goals as goals_svc
from backend.services import onboarding as onboarding_svc
from backend.services import reports
from backend.services import settings as settings_svc
from backend.services import transactions as tx_svc
from backend.services.limits import DISCRETIONARY_GROUP, get_daily_limit
from backend.services.smart_input import interpret

from .deps import CurrentUser, SessionDep
from .schemas import (
    AnalyticsOut,
    BillCreate,
    BillOut,
    BillPaidUpdate,
    BillUpdate,
    BudgetGroupViewOut,
    CashflowIncomeOut,
    CashflowItemOut,
    CashflowPlanOut,
    CashflowSegmentOut,
    BudgetLineOut,
    BudgetSet,
    BudgetSubOut,
    IncomeSlot,
    CategoryGroupOut,
    CategoryRename,
    CreatedSubcategoryOut,
    CreditCreate,
    CreditFundUpdate,
    CreditOut,
    CreditRepaymentCreate,
    CreditRepaymentOut,
    CreditsOut,
    CreditUpdate,
    DayRingOut,
    WeekDayOut,
    XpOut,
    DebtCreate,
    DebtOut,
    DebtPaymentCreate,
    DebtPaymentOut,
    DebtUpdate,
    DeleteResultOut,
    GoalContributionCreate,
    GoalContributionOut,
    GoalCreate,
    GoalOut,
    GoalUpdate,
    GroupDeleteResultOut,
    GroupRename,
    GroupRenameOut,
    MeOut,
    OnboardingIn,
    OverviewOut,
    SettingsOut,
    StreakOut,
    SettingsUpdate,
    SliceOut,
    SubSliceOut,
    SmartParseIn,
    SmartParseOut,
    SubcategoryCreate,
    SubcategoryOut,
    TopSpendOut,
    TransactionCreate,
    TransactionOut,
    TransactionUpdate,
)

router = APIRouter(prefix="/api")


def _parse_month(month: Optional[str]) -> tuple[int, int, str]:
    """'YYYY-MM' → (year, month, 'YYYY-MM'). По умолчанию — текущий месяц."""
    today = date.today()
    if not month:
        return today.year, today.month, f"{today.year:04d}-{today.month:02d}"
    try:
        year_s, month_s = month.split("-")
        year, mon = int(year_s), int(month_s)
        if not 1 <= mon <= 12:
            raise ValueError
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "month must be YYYY-MM") from exc
    return year, mon, f"{year:04d}-{mon:02d}"


def _tx_out(t: Transaction) -> TransactionOut:
    """Операция для списков. Доход/расход — по категории; цели/долги — по привязке.

    У операций по целям/долгам категории нет: подставляем имя цели/контрагента и иконку
    (🎯/🤝), знак движения берётся фронтом из ``flow``.
    """
    if t.goal_id is not None:
        kind = "goal"
        name = ""
        sub = (t.goal.title if t.goal else None) or t.description or "Цель"
        emoji = "🎯"
    elif t.debt_id is not None:
        kind = "debt"
        name = ""
        sub = (t.debt.counterparty if t.debt else None) or t.description or "Долг"
        emoji = "🤝"
    else:
        kind = t.article
        name = t.category.group if t.category else ""
        sub = t.category.name if t.category else ""
        emoji = t.category.emoji if t.category else None

    return TransactionOut(
        id=t.id,
        article=t.article,
        kind=kind,
        flow=t.flow,
        category_id=t.category_id,
        category_name=name,
        subcategory_name=sub,
        emoji=emoji,
        amount=float(t.amount),
        date=t.date,
        comment=t.description,
        goal_id=t.goal_id,
        debt_id=t.debt_id,
        debt_role=t.debt_role,
    )


def _debt_out(d: Debt) -> DebtOut:
    amount = float(d.amount)
    paid = float(d.paid)
    return DebtOut(
        id=d.id,
        direction=d.direction,
        counterparty=d.counterparty,
        amount=amount,
        paid=paid,
        remaining=round(amount - paid, 2),
        due_date=d.due_date,
        started_on=d.started_on,
        note=d.note,
        is_closed=d.is_closed,
        segment_override=d.segment_override,
    )


# ── Пользователь ─────────────────────────────────────────────────────────
def _me_out(user: User) -> MeOut:
    return MeOut(
        id=user.id,
        telegram_id=user.telegram_id,
        name=user.name,
        currency=user.currency,
        theme=user.theme,
        needs_onboarding=user.onboarded_at is None,
        planned_income=float(user.monthly_income) if user.monthly_income is not None else None,
        planned_spending=(
            float(user.discretionary_budget) if user.discretionary_budget is not None else None
        ),
    )


@router.get("/me", response_model=MeOut)
async def me(user: CurrentUser) -> MeOut:
    return _me_out(user)


@router.post("/onboarding", response_model=MeOut)
async def submit_onboarding(
    body: OnboardingIn,
    user: CurrentUser,
    session: SessionDep,
) -> MeOut:
    """Лёгкий мастер первого входа: сохраняет доход и общий лимит трат."""
    updated = await onboarding_svc.complete_onboarding(
        session,
        user,
        monthly_income=body.monthly_income,
        monthly_spending=body.monthly_spending,
    )
    return _me_out(updated)


# ── Настройки уведомлений ────────────────────────────────────────────────
def _settings_out(user: User) -> SettingsOut:
    s = settings_svc.get_notification_settings(user)
    return SettingsOut(
        timezone=s.timezone,
        morning_enabled=s.morning_enabled,
        morning_hour=s.morning_hour,
        evening_enabled=s.evening_enabled,
        evening_hour=s.evening_hour,
        reminders_enabled=s.reminders_enabled,
    )


@router.get("/settings", response_model=SettingsOut)
async def get_settings(user: CurrentUser) -> SettingsOut:
    return _settings_out(user)


@router.patch("/settings", response_model=SettingsOut)
async def update_settings(
    body: SettingsUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> SettingsOut:
    """Меняет настройки уведомлений (часовой пояс, вкл/выкл и час утра/вечера)."""
    if body.timezone is not None and not settings_svc.is_valid_timezone(body.timezone):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "unknown timezone")
    updated = await settings_svc.update_notification_settings(
        session,
        user,
        timezone=body.timezone,
        morning_enabled=body.morning_enabled,
        morning_hour=body.morning_hour,
        evening_enabled=body.evening_enabled,
        evening_hour=body.evening_hour,
        reminders_enabled=body.reminders_enabled,
    )
    return _settings_out(updated)


# ── Серия «день закрыт» (геймификация G1) ────────────────────────────────
def _streak_out(info, user) -> StreakOut:
    return StreakOut(
        current=info.current,
        longest=info.longest,
        closed_today=info.closed_today,
        at_risk=info.at_risk,
        today=info.today,
        freezes=user.streak_freezes or 0,
        max_freezes=streak_svc.MAX_FREEZES,
        freeze_cost=streak_svc.FREEZE_COST_XP,
        frozen_yesterday=info.frozen_yesterday,
    )


@router.get("/streak", response_model=StreakOut)
async def get_streak(user: CurrentUser, session: SessionDep) -> StreakOut:
    return _streak_out(await streak_svc.get_streak(session, user), user)


@router.post("/day/close", response_model=StreakOut)
async def close_day(user: CurrentUser, session: SessionDep) -> StreakOut:
    """«Трат не было»: закрывает сегодняшний день без операции (идемпотентно)."""
    return _streak_out(await streak_svc.close_day_manual(session, user), user)


@router.post("/streak/freeze", response_model=StreakOut)
async def buy_streak_freeze(user: CurrentUser, session: SessionDep) -> StreakOut:
    """Покупка заморозки серии за XP (G4): до 2 штук, цена фиксирована."""
    try:
        await xp_svc.buy_freeze(session, user)
    except xp_svc.FreezeError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return _streak_out(await streak_svc.get_streak(session, user), user)


@router.get("/xp", response_model=XpOut)
async def get_xp(user: CurrentUser, session: SessionDep) -> XpOut:
    """XP и уровень (G3): считаются из истории с дневными капами."""
    x = await xp_svc.compute_xp(session, user)
    return XpOut(
        xp=x.earned,
        spent=x.spent,
        balance=x.balance,
        today=x.today,
        level=x.level,
        level_name=x.level_name,
        level_start=x.level_start,
        next_at=x.next_at,
        progress=x.progress,
    )


@router.get("/day-ring", response_model=DayRingOut)
async def get_day_ring(user: CurrentUser, session: SessionDep) -> DayRingOut:
    """«Кольцо дня» (G2): траты сегодня vs дневной ориентир «Трат» + дни «в рамках»."""
    r = await dayring_svc.get_day_ring(session, user)
    return DayRingOut(
        has_budget=r.has_budget,
        today=r.today,
        today_spent=float(r.today_spent),
        daily_target=float(r.daily_target),
        status=r.status,
        pct=r.pct,
        days_closed=r.days_closed,
        days_within=r.days_within,
        week=[WeekDayOut(day=w.day, state=w.state) for w in r.week],
    )


# ── Обзор месяца (Главная) ───────────────────────────────────────────────
@router.get("/overview", response_model=OverviewOut)
async def overview(
    user: CurrentUser,
    session: SessionDep,
    month: Optional[str] = Query(default=None),
) -> OverviewOut:
    year, mon, month_str = _parse_month(month)

    totals = await reports.month_totals(session, user.id, year, mon)
    daily = await get_daily_limit(session, user.id)
    # Движения по целям/долгам (возврат долга, взятое в долг, взносы в цели) входят в
    # «остаток» (деньги на руках) и в сводные «Доход»/«Расход» KPI-строки Аналитики
    # (реальное движение денег), но НЕ в донат-разбивку трат по категориям.
    flows = await reports.entity_cash_flows(session, user.id, year, mon)
    # Блок «Долги» на Аналитике: движение только по долгам (без целей) + позиция.
    debt_flows = await reports.debt_cash_flows(session, user.id, year, mon)
    # Разбор долгов на 4 потока (занял/вернул/дал/вернули мне) для «Свободно за месяц».
    debt_br = await reports.debt_free_breakdown(session, user.id, year, mon)
    position = await reports.debt_position(session, user.id)

    lines = await reports.budget_lines(
        session, user.id, year, mon, group=DISCRETIONARY_GROUP
    )
    top = sorted(lines, key=lambda l: l.spent, reverse=True)[:3]

    return OverviewOut(
        month=month_str,
        income=float(totals.income),
        expense=float(totals.expense),
        cash_in=float(flows.cash_in),
        cash_out=float(flows.cash_out),
        remaining=float(totals.income - totals.expense + flows.net),
        debt_in=float(debt_flows.cash_in),
        debt_out=float(debt_flows.cash_out),
        debt_i_owe=float(position.i_owe),
        debt_owed_to_me=float(position.owed_to_me),
        debt_borrowed=float(debt_br.borrowed),
        debt_repaid=float(debt_br.repaid),
        debt_lent=float(debt_br.lent_out),
        debt_returned=float(debt_br.returned_to_me),
        # Свободно = заработок (доход − расход) минус то, что долги забрали. Заём не в счёт.
        free=float(totals.income - totals.expense - debt_br.free_impact),
        daily_limit=float(daily.per_day),
        days_left=daily.days_left,
        has_budget=daily.has_budget,
        top_spend=[
            TopSpendOut(
                category_id=l.category_id,
                name=l.name,
                emoji=l.emoji,
                spent=float(l.spent),
                limit=float(l.limit),
            )
            for l in top
        ],
    )


# ── Аналитика (donut + drill-down) ───────────────────────────────────────
@router.get("/analytics", response_model=AnalyticsOut)
async def analytics(
    user: CurrentUser,
    session: SessionDep,
    month: Optional[str] = Query(default=None),
    article: str = Query(default="expense"),
) -> AnalyticsOut:
    if article not in ("expense", "income"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "article must be expense or income")
    year, mon, month_str = _parse_month(month)
    groups = await reports.breakdown_by_group(session, user.id, year, mon, article)
    total = sum((g.amount for g in groups), Decimal("0"))
    return AnalyticsOut(
        month=month_str,
        article=article,
        total=float(total),
        slices=[
            SliceOut(
                name=g.group,
                emoji=g.emoji,
                value=float(g.amount),
                kind=g.kind,
                subcategories=[
                    SubSliceOut(name=s.name, emoji=s.emoji, value=float(s.amount))
                    for s in g.subcategories
                ],
            )
            for g in groups
        ],
    )


# ── Бюджет ───────────────────────────────────────────────────────────────
@router.get("/budget/overview", response_model=list[BudgetGroupViewOut])
async def budget_overview(
    user: CurrentUser,
    session: SessionDep,
    month: Optional[str] = Query(default=None),
    article: str = Query(default="expense"),
) -> list[BudgetGroupViewOut]:
    """Полный обзор категорий каруселью: все категории статьи → все подкатегории.

    Для расходов (``article=expense``) — с лимитами (бюджет). Для доходов
    (``article=income``) лимитов нет: ``limit`` всегда 0, ``spent`` — сумма полученного
    за месяц по категории.
    """
    if article not in ("income", "expense", "debt"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bad article")
    year, mon, _ = _parse_month(month)
    groups = await reports.budget_overview(session, user.id, year, mon, article=article)
    return [
        BudgetGroupViewOut(
            group=g.group,
            emoji=g.emoji,
            spent=float(g.spent),
            limit=float(g.limit),
            subcategories=[
                BudgetSubOut(
                    subcategory_id=s.category_id,
                    name=s.name,
                    emoji=s.emoji,
                    spent=float(s.spent),
                    limit=float(s.limit),
                    expected_day=s.expected_day,
                    expected_amount=float(s.expected_amount) if s.expected_amount is not None else None,
                    income_schedule=_income_schedule_out(s),
                )
                for s in g.subcategories
            ],
        )
        for g in groups
    ]


@router.get("/budget", response_model=list[BudgetLineOut])
async def budget(
    user: CurrentUser,
    session: SessionDep,
    month: Optional[str] = Query(default=None),
    group: str = Query(default=DISCRETIONARY_GROUP, description="имя группы или 'all'"),
) -> list[BudgetLineOut]:
    year, mon, _ = _parse_month(month)
    group_filter = None if group == "all" else group
    lines = await reports.budget_lines(session, user.id, year, mon, group=group_filter)
    return [
        BudgetLineOut(
            category_id=l.category_id,
            group=l.group,
            name=l.name,
            emoji=l.emoji,
            spent=float(l.spent),
            limit=float(l.limit),
        )
        for l in lines
    ]


@router.patch("/budget/{category_id}", response_model=BudgetLineOut)
async def set_budget(
    category_id: int,
    body: BudgetSet,
    user: CurrentUser,
    session: SessionDep,
) -> BudgetLineOut:
    category = await session.get(Category, category_id)
    if category is None or category.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "category not found")

    result = await session.execute(
        select(Budget).where(
            Budget.user_id == user.id,
            Budget.category_id == category_id,
            Budget.period_month.is_(None),
        )
    )
    budget_row = result.scalar_one_or_none()
    if budget_row is None:
        budget_row = Budget(
            user_id=user.id,
            category_id=category_id,
            amount=Decimal(str(body.amount)),
            period_month=None,
        )
        session.add(budget_row)
    else:
        budget_row.amount = Decimal(str(body.amount))
    await session.commit()

    now = date.today()
    spent = await tx_svc.get_month_spent(session, user.id, category_id, now.year, now.month)
    return BudgetLineOut(
        category_id=category.id,
        group=category.group,
        name=category.name,
        emoji=category.emoji,
        spent=float(spent),
        limit=float(budget_row.amount),
    )


# ── Категории (экран «Добавить») ─────────────────────────────────────────
@router.get("/categories", response_model=list[CategoryGroupOut])
async def categories(
    user: CurrentUser,
    session: SessionDep,
    article: str = Query(default="expense"),
) -> list[CategoryGroupOut]:
    if article not in ("income", "expense", "debt"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bad article")

    groups = await categories_svc.get_groups(session, user.id, article)
    out: list[CategoryGroupOut] = []
    for group in groups:
        subs = await categories_svc.get_subcategories(session, user.id, article, group)
        out.append(
            CategoryGroupOut(
                group=group,
                emoji=subs[0].emoji if subs else None,
                subcategories=[
                    SubcategoryOut(id=s.id, name=s.name, emoji=s.emoji) for s in subs
                ],
            )
        )
    return out


@router.post("/categories", response_model=CreatedSubcategoryOut, status_code=201)
async def create_category(
    body: SubcategoryCreate,
    user: CurrentUser,
    session: SessionDep,
) -> CreatedSubcategoryOut:
    """Создаёт подкатегорию. Если её категории (группы) ещё нет — создаётся и она
    (передаётся имя новой группы). Так добавляется и новая категория целиком.
    """
    if body.article not in ("income", "expense", "debt"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bad article")
    try:
        created = await categories_svc.create_subcategory(
            session, user.id, body.article, body.group, body.name, body.emoji
        )
    except ValueError as exc:
        detail = {
            "empty group": "group name required",
            "empty name": "name required",
            "duplicate name": "duplicate name",
        }.get(str(exc), str(exc))
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail) from exc
    return CreatedSubcategoryOut(
        id=created.id,
        name=created.name,
        emoji=created.emoji,
        group=created.group,
        article=created.article,
    )


# DELETE /categories/group объявлен ДО /categories/{category_id}: literal-путь
# должен перехватить запрос раньше, чем параметрический (иначе "group" → int).
@router.delete("/categories/group", response_model=GroupDeleteResultOut)
async def delete_group_route(
    user: CurrentUser,
    session: SessionDep,
    article: str = Query(default="expense"),
    name: str = Query(..., description="имя категории (группы)"),
) -> GroupDeleteResultOut:
    """Удаляет категорию (группу) целиком. Подкатегории без операций удаляются,
    с историей — архивируются. Служебную группу «Траты» удалять нельзя (по ней
    считается дневной лимит)."""
    if article not in ("income", "expense", "debt"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bad article")
    if name.strip() == DISCRETIONARY_GROUP:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "cannot delete service group")
    try:
        result = await categories_svc.delete_group(session, user.id, article, name)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "group not found") from exc
    return GroupDeleteResultOut(**result)


@router.delete("/categories/{category_id}", response_model=DeleteResultOut)
async def delete_category(
    category_id: int,
    user: CurrentUser,
    session: SessionDep,
) -> DeleteResultOut:
    """Удаляет подкатегорию, если по ней нет операций; иначе архивирует (историю храним)."""
    category = await session.get(Category, category_id)
    if category is None or category.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "category not found")
    action = await categories_svc.delete_subcategory(session, category)
    return DeleteResultOut(action=action, id=category_id)


@router.patch("/categories/group", response_model=GroupRenameOut)
async def rename_group(
    body: GroupRename,
    user: CurrentUser,
    session: SessionDep,
) -> GroupRenameOut:
    """Переименование категории (группы) — меняет её у всех подкатегорий пользователя."""
    if body.article not in ("income", "expense", "debt"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bad article")
    try:
        renamed = await categories_svc.rename_group(
            session, user.id, body.article, body.old_name, body.new_name
        )
    except ValueError as exc:
        detail = "group exists" if str(exc) == "group exists" else str(exc)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail) from exc
    if renamed == 0:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "group not found")
    return GroupRenameOut(group=body.new_name.strip(), renamed=renamed)


@router.patch("/categories/{category_id}", response_model=SubcategoryOut)
async def rename_category(
    category_id: int,
    body: CategoryRename,
    user: CurrentUser,
    session: SessionDep,
) -> SubcategoryOut:
    """Переименование подкатегории (название). id не меняется — история сохраняется."""
    category = await session.get(Category, category_id)
    if category is None or category.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "category not found")
    try:
        updated = await categories_svc.rename_subcategory(session, category, body.name)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    # Плановый доход (S16 → V2): поля значимы только для income. Присланы (в т.ч. null)
    # ⇒ обновляем; отсутствуют ⇒ не трогаем (различаем по model_fields_set).
    fields = body.model_fields_set
    if fields & {"expected_day", "expected_amount", "income_schedule"}:
        if category.article != "income":
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "expected income fields valid only for income"
            )
        if "income_schedule" in fields:
            # V2: несколько выплат — источник правды. Зеркалим первую в легаси-поля.
            slots = body.income_schedule or []
            if slots:
                category.income_schedule = [
                    {"day": int(s.day), "amount": float(s.amount)} for s in slots
                ]
                first = min(slots, key=lambda s: s.day)
                category.expected_day = int(first.day)
                category.expected_amount = Decimal(str(first.amount))
            else:
                category.income_schedule = None
                category.expected_day = None
                category.expected_amount = None
        else:
            # Легаси-путь: одна выплата отдельными полями.
            if "expected_day" in fields:
                category.expected_day = body.expected_day
            if "expected_amount" in fields:
                category.expected_amount = (
                    Decimal(str(body.expected_amount)) if body.expected_amount is not None else None
                )
            category.income_schedule = None
        await session.commit()
    return SubcategoryOut(id=updated.id, name=updated.name, emoji=updated.emoji)


# ── Умный ввод (экран «Добавить») ────────────────────────────────────────
@router.post("/smart-parse", response_model=SmartParseOut)
async def smart_parse(
    body: SmartParseIn,
    user: CurrentUser,
    session: SessionDep,
) -> SmartParseOut:
    """«кофе 350» → сумма + подобранная подкатегория для предзаполнения формы.

    Переиспользует ``smart_input.interpret`` (та же логика, что в боте: Claude S5
    при наличии ключа, иначе детерминированная эвристика S4). Ничего не пишет в БД —
    только разбирает текст.
    """
    parsed = await interpret(session, user.id, body.text or "")
    cat = parsed.category
    return SmartParseOut(
        amount=float(parsed.amount) if parsed.amount is not None else None,
        description=parsed.description,
        article=parsed.article,
        matched=cat is not None,
        category_id=cat.id if cat else None,
        group=cat.group if cat else None,
        subcategory_name=cat.name if cat else None,
        emoji=cat.emoji if cat else None,
    )


# ── Операции ─────────────────────────────────────────────────────────────
@router.get("/transactions", response_model=list[TransactionOut])
async def list_transactions(
    user: CurrentUser,
    session: SessionDep,
    month: Optional[str] = Query(default=None),
    limit: int = Query(default=30, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    article: Optional[str] = Query(default=None, description="income | expense | debt"),
    group: Optional[str] = Query(default=None, description="имя категории (группы)"),
    q: Optional[str] = Query(default=None, description="поиск по описанию и подкатегории"),
) -> list[TransactionOut]:
    """Список операций (Главная + экран «История»). Все фильтры опциональны."""
    year = mon = None
    if month:
        year, mon, _ = _parse_month(month)
    if article is not None and article not in ("income", "expense", "debt", "goal"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bad article")
    rows = await reports.recent_transactions(
        session,
        user.id,
        limit=limit,
        offset=offset,
        year=year,
        month=mon,
        article=article,
        group=group,
        query=q,
    )
    return [_tx_out(t) for t in rows]


@router.post("/transactions", response_model=TransactionOut, status_code=201)
async def create_transaction(
    body: TransactionCreate,
    user: CurrentUser,
    session: SessionDep,
) -> TransactionOut:
    category = await session.get(Category, body.category_id)
    if category is None or category.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "category not found")
    if body.amount <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "amount must be > 0")

    tx = await tx_svc.create_transaction(
        session,
        user_id=user.id,
        category_id=category.id,
        article=category.article,
        amount=Decimal(str(body.amount)),
        source="manual_app",
        description=body.comment,
        on_date=body.on_date,
    )
    # подгружаем категорию для ответа
    tx.category = category
    return _tx_out(tx)


@router.patch("/transactions/{tx_id}", response_model=TransactionOut)
async def update_transaction(
    tx_id: int,
    body: TransactionUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> TransactionOut:
    """Редактирование операции: сумма / категория / дата / заметка (любое подмножество).

    При смене категории статья (``article``) синхронизируется с новой категорией —
    так операцию можно переносить между расходом/доходом/долгом.
    """
    tx = await session.get(Transaction, tx_id)
    if tx is None or tx.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "transaction not found")
    # Операции по целям/долгам редактируются в своих карточках (там пересчёт прогресса).
    if tx.goal_id is not None or tx.debt_id is not None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "edit goal/debt operations on their card"
        )
    if tx.credit_id is not None and body.category_id is not None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "early-repayment category cannot be changed"
        )

    category = await session.get(Category, tx.category_id) if tx.category_id else None
    if body.category_id is not None and body.category_id != tx.category_id:
        category = await session.get(Category, body.category_id)
        if category is None or category.user_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "category not found")
        tx.category_id = category.id
        tx.article = category.article

    if body.amount is not None:
        tx.amount = Decimal(str(body.amount))
    if body.on_date is not None:
        tx.date = body.on_date
    if body.comment is not None:
        tx.description = body.comment.strip() or None

    if tx.credit_id is not None:
        # Сумма досрочки изменилась — пересчитываем факт по кредиту.
        credit = await session.get(Credit, tx.credit_id)
        await session.flush()
        await credits_svc.recalc_paid(session, credit)
    await session.commit()
    tx.category = category
    return _tx_out(tx)


@router.delete("/transactions/{tx_id}", status_code=204)
async def delete_transaction(
    tx_id: int,
    user: CurrentUser,
    session: SessionDep,
) -> None:
    tx = await session.get(Transaction, tx_id)
    if tx is None or tx.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "transaction not found")

    # Операции по целям/долгам — удаляем с пересчётом прогресса привязанной сущности.
    if tx.goal_id is not None:
        goal = await session.get(Goal, tx.goal_id)
        await goals_svc.delete_contribution(session, tx, goal)
        return
    if tx.debt_id is not None:
        if tx.debt_role == "principal":
            # Тело долга нельзя удалить из истории — только вместе с карточкой долга.
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, "delete the debt card to remove its principal"
            )
        debt = await session.get(Debt, tx.debt_id)
        await debts_svc.delete_payment(session, tx, debt)
        return

    if tx.credit_id is not None:
        credit = await session.get(Credit, tx.credit_id)
        await credits_svc.delete_repayment(session, tx, credit)
        return

    await session.delete(tx)
    await session.commit()


# ── Долги (направление C, S8) ────────────────────────────────────────────
@router.get("/debts", response_model=list[DebtOut])
async def list_debts(
    user: CurrentUser,
    session: SessionDep,
    include_closed: bool = Query(False, alias="includeClosed"),
) -> list[DebtOut]:
    """Реестр долгов пользователя (по умолчанию — только открытые)."""
    debts = await debts_svc.list_debts(session, user.id, include_closed=include_closed)
    return [_debt_out(d) for d in debts]


@router.post("/debts", response_model=DebtOut, status_code=201)
async def create_debt(
    body: DebtCreate,
    user: CurrentUser,
    session: SessionDep,
) -> DebtOut:
    if body.direction not in debts_svc.DIRECTIONS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "direction must be owe|lent")
    name = body.counterparty.strip()
    if not name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "counterparty is required")
    if body.amount <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "amount must be > 0")

    debt = await debts_svc.create_debt(
        session,
        user_id=user.id,
        direction=body.direction,
        counterparty=name,
        amount=Decimal(str(body.amount)),
        due_date=body.due_date,
        note=(body.note or "").strip() or None,
        started_on=body.started_on,
    )
    return _debt_out(debt)


@router.patch("/debts/{debt_id}", response_model=DebtOut)
async def update_debt(
    debt_id: int,
    body: DebtUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> DebtOut:
    """Правка карточки долга: направление / контрагент / сумма / срок / заметка / закрытие."""
    debt = await session.get(Debt, debt_id)
    if debt is None or debt.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "debt not found")

    if body.direction is not None:
        if body.direction not in debts_svc.DIRECTIONS:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "direction must be owe|lent")
        debt.direction = body.direction
    if body.counterparty is not None:
        name = body.counterparty.strip()
        if not name:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "counterparty is required")
        debt.counterparty = name
    if body.amount is not None:
        debt.amount = Decimal(str(body.amount))
    if body.due_date is not None:
        debt.due_date = body.due_date
    if body.started_on is not None:
        debt.started_on = body.started_on
    if body.note is not None:
        debt.note = body.note.strip() or None
    if body.is_closed is not None:
        debt.is_closed = body.is_closed
    if "segment_override" in body.model_fields_set:
        debt.segment_override = _valid_segment(body.segment_override)

    # Приводим операцию-тело в реестре к новым сумме/дате/направлению.
    await debts_svc.sync_principal(session, debt)
    # Сумма/направление могли поменяться → пересчитываем статус закрытия.
    await debts_svc._recalc_paid(session, debt)
    await session.commit()
    return _debt_out(debt)


@router.delete("/debts/{debt_id}", status_code=204)
async def delete_debt(
    debt_id: int,
    user: CurrentUser,
    session: SessionDep,
) -> None:
    debt = await session.get(Debt, debt_id)
    if debt is None or debt.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "debt not found")
    # Сначала убираем все операции долга (тело + возвраты) — нет каскада FK.
    await debts_svc.delete_debt_ledger(session, debt.id)
    await session.delete(debt)
    await session.commit()


# ── Возвраты долга частями (операции реестра) ─────────────────────────────
def _payment_out(p: Transaction) -> DebtPaymentOut:
    return DebtPaymentOut(id=p.id, amount=float(p.amount), on_date=p.date)


async def _get_owned_debt(session, user, debt_id: int) -> Debt:
    debt = await session.get(Debt, debt_id)
    if debt is None or debt.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "debt not found")
    return debt


@router.get("/debts/{debt_id}/payments", response_model=list[DebtPaymentOut])
async def list_debt_payments(
    debt_id: int,
    user: CurrentUser,
    session: SessionDep,
) -> list[DebtPaymentOut]:
    """История возвратов по долгу (свежие сверху)."""
    await _get_owned_debt(session, user, debt_id)
    payments = await debts_svc.list_payments(session, debt_id)
    return [_payment_out(p) for p in payments]


@router.post("/debts/{debt_id}/payments", response_model=DebtOut, status_code=201)
async def add_debt_payment(
    debt_id: int,
    body: DebtPaymentCreate,
    user: CurrentUser,
    session: SessionDep,
) -> DebtOut:
    """Записывает частичный возврат. Возвращает обновлённую карточку долга.

    Сумма возврата не должна превышать остаток (округление до копеек).
    """
    debt = await _get_owned_debt(session, user, debt_id)
    if body.amount <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "amount must be > 0")
    remaining = round(float(debt.amount) - float(debt.paid), 2)
    if round(body.amount, 2) > remaining:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "amount exceeds remaining")

    await debts_svc.add_payment(
        session,
        debt,
        amount=Decimal(str(body.amount)),
        on_date=body.on_date or date.today(),
    )
    return _debt_out(debt)


@router.delete("/debts/{debt_id}/payments/{payment_id}", response_model=DebtOut)
async def delete_debt_payment(
    debt_id: int,
    payment_id: int,
    user: CurrentUser,
    session: SessionDep,
) -> DebtOut:
    """Удаляет возврат и пересчитывает остаток/статус. Возвращает карточку долга."""
    debt = await _get_owned_debt(session, user, debt_id)
    payment = await session.get(Transaction, payment_id)
    if (
        payment is None
        or payment.debt_id != debt.id
        or payment.debt_role != "payment"
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "payment not found")
    await debts_svc.delete_payment(session, payment, debt)
    return _debt_out(debt)


# ── Финансовые цели (направление D, S13) ─────────────────────────────────
def _goal_out(g: Goal) -> GoalOut:
    target = float(g.target_amount)
    saved = float(g.saved)
    return GoalOut(
        id=g.id,
        title=g.title,
        target_amount=target,
        saved=saved,
        remaining=round(target - saved, 2),
        deadline=g.deadline,
        note=g.note,
        is_done=g.is_done,
    )


def _contribution_out(c: Transaction) -> GoalContributionOut:
    return GoalContributionOut(id=c.id, amount=float(c.amount), on_date=c.date)


async def _get_owned_goal(session, user, goal_id: int) -> Goal:
    goal = await session.get(Goal, goal_id)
    if goal is None or goal.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "goal not found")
    return goal


@router.get("/goals", response_model=list[GoalOut])
async def list_goals(
    user: CurrentUser,
    session: SessionDep,
    include_done: bool = Query(False, alias="includeDone"),
) -> list[GoalOut]:
    """Цели пользователя (по умолчанию — только активные)."""
    goals = await goals_svc.list_goals(session, user.id, include_done=include_done)
    return [_goal_out(g) for g in goals]


@router.post("/goals", response_model=GoalOut, status_code=201)
async def create_goal(
    body: GoalCreate,
    user: CurrentUser,
    session: SessionDep,
) -> GoalOut:
    title = body.title.strip()
    if not title:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "title is required")
    if body.target_amount <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "targetAmount must be > 0")

    goal = await goals_svc.create_goal(
        session,
        user_id=user.id,
        title=title,
        target_amount=Decimal(str(body.target_amount)),
        deadline=body.deadline,
        note=(body.note or "").strip() or None,
    )
    return _goal_out(goal)


@router.patch("/goals/{goal_id}", response_model=GoalOut)
async def update_goal(
    goal_id: int,
    body: GoalUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> GoalOut:
    """Правка цели: название / сумма / срок / заметка / статус достижения."""
    goal = await _get_owned_goal(session, user, goal_id)

    if body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "title is required")
        goal.title = title
    if body.target_amount is not None:
        goal.target_amount = Decimal(str(body.target_amount))
    if body.deadline is not None:
        goal.deadline = body.deadline
    if body.note is not None:
        goal.note = body.note.strip() or None
    if body.is_done is not None:
        goal.is_done = body.is_done

    await session.commit()
    return _goal_out(goal)


@router.delete("/goals/{goal_id}", status_code=204)
async def delete_goal(
    goal_id: int,
    user: CurrentUser,
    session: SessionDep,
) -> None:
    goal = await _get_owned_goal(session, user, goal_id)
    # Сначала убираем операции-пополнения (нет каскада FK) — иначе останутся сироты.
    await session.execute(delete(Transaction).where(Transaction.goal_id == goal.id))
    await session.delete(goal)
    await session.commit()


@router.get("/goals/{goal_id}/contributions", response_model=list[GoalContributionOut])
async def list_goal_contributions(
    goal_id: int,
    user: CurrentUser,
    session: SessionDep,
) -> list[GoalContributionOut]:
    """История пополнений цели (свежие сверху)."""
    await _get_owned_goal(session, user, goal_id)
    items = await goals_svc.list_contributions(session, goal_id)
    return [_contribution_out(c) for c in items]


@router.post("/goals/{goal_id}/contributions", response_model=GoalOut, status_code=201)
async def add_goal_contribution(
    goal_id: int,
    body: GoalContributionCreate,
    user: CurrentUser,
    session: SessionDep,
) -> GoalOut:
    """Записывает пополнение. Возвращает обновлённую карточку цели.

    Сумма пополнения не должна превышать остаток (округление до копеек).
    """
    goal = await _get_owned_goal(session, user, goal_id)
    if body.amount <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "amount must be > 0")
    remaining = round(float(goal.target_amount) - float(goal.saved), 2)
    if round(body.amount, 2) > remaining:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "amount exceeds remaining")

    await goals_svc.add_contribution(
        session,
        goal,
        amount=Decimal(str(body.amount)),
        on_date=body.on_date or date.today(),
    )
    return _goal_out(goal)


@router.delete("/goals/{goal_id}/contributions/{contribution_id}", response_model=GoalOut)
async def delete_goal_contribution(
    goal_id: int,
    contribution_id: int,
    user: CurrentUser,
    session: SessionDep,
) -> GoalOut:
    """Удаляет пополнение и пересчитывает накопленное/статус. Возвращает карточку цели."""
    goal = await _get_owned_goal(session, user, goal_id)
    item = await session.get(Transaction, contribution_id)
    if item is None or item.goal_id != goal.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "contribution not found")
    await goals_svc.delete_contribution(session, item, goal)
    return _goal_out(goal)


# ── Кредиты и досрочное погашение ────────────────────────────────────────
def _credit_out(c: Credit) -> CreditOut:
    amount = float(c.amount)
    paid = float(c.paid)
    return CreditOut(
        id=c.id,
        kind=c.kind,
        bank=c.bank,
        amount=amount,
        paid=paid,
        remaining=round(max(0.0, amount - paid), 2),
        monthly_payment=float(c.monthly_payment),
        note=c.note,
        is_closed=c.is_closed,
    )


async def _credits_payload(session, user, month: Optional[str] = None) -> CreditsOut:
    items = await credits_svc.list_credits(session, user.id)
    s = credits_svc.summarize(items)
    year, mon, _ = _parse_month(month)
    month_paid = await credits_svc.month_paid_total(session, user.id, year, mon)
    return CreditsOut(
        fund=float(user.credit_fund or 0),
        total_debt=float(s.total_debt),
        freed_payments=float(s.freed_payments),
        paid_total=float(s.paid_total),
        month_paid=float(month_paid),
        items=[_credit_out(c) for c in items],
    )


async def _get_owned_credit(session, user, credit_id: int) -> Credit:
    credit = await session.get(Credit, credit_id)
    if credit is None or credit.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "credit not found")
    return credit


def _norm_kind(kind: str) -> str:
    if kind not in ("credit", "card"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "kind must be credit or card")
    return kind


@router.get("/credits", response_model=CreditsOut)
async def list_credits(
    user: CurrentUser,
    session: SessionDep,
    month: Optional[str] = Query(default=None),
) -> CreditsOut:
    """Экран «Кредиты»: фонд + сводка + все кредиты (закрытые тоже — для «Высвободившихся»)."""
    return await _credits_payload(session, user, month)


@router.patch("/credits/fund", response_model=CreditsOut)
async def set_credit_fund(
    body: CreditFundUpdate, user: CurrentUser, session: SessionDep
) -> CreditsOut:
    user.credit_fund = Decimal(str(body.fund))
    await session.commit()
    return await _credits_payload(session, user)


@router.post("/credits", response_model=CreditOut, status_code=201)
async def create_credit(
    body: CreditCreate, user: CurrentUser, session: SessionDep
) -> CreditOut:
    bank = body.bank.strip()
    if not bank:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "bank is required")
    credit = await credits_svc.create_credit(
        session,
        user_id=user.id,
        kind=_norm_kind(body.kind),
        bank=bank,
        amount=Decimal(str(body.amount)),
        monthly_payment=Decimal(str(body.monthly_payment)),
        note=(body.note or "").strip() or None,
    )
    return _credit_out(credit)


@router.patch("/credits/{credit_id}", response_model=CreditOut)
async def update_credit(
    credit_id: int, body: CreditUpdate, user: CurrentUser, session: SessionDep
) -> CreditOut:
    credit = await _get_owned_credit(session, user, credit_id)
    if body.kind is not None:
        credit.kind = _norm_kind(body.kind)
    if body.bank is not None:
        bank = body.bank.strip()
        if not bank:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "bank is required")
        credit.bank = bank
    if body.amount is not None:
        credit.amount = Decimal(str(body.amount))
    if body.monthly_payment is not None:
        credit.monthly_payment = Decimal(str(body.monthly_payment))
    if body.note is not None:
        credit.note = body.note.strip() or None
    await session.flush()
    await credits_svc.recalc_paid(session, credit)  # тело могло измениться → статус закрытия
    await session.commit()
    return _credit_out(credit)


@router.delete("/credits/{credit_id}", status_code=204)
async def delete_credit(credit_id: int, user: CurrentUser, session: SessionDep) -> None:
    credit = await _get_owned_credit(session, user, credit_id)
    await credits_svc.delete_credit(session, credit)


@router.get("/credits/{credit_id}/repayments", response_model=list[CreditRepaymentOut])
async def list_credit_repayments(
    credit_id: int, user: CurrentUser, session: SessionDep
) -> list[CreditRepaymentOut]:
    await _get_owned_credit(session, user, credit_id)
    items = await credits_svc.list_repayments(session, credit_id)
    return [CreditRepaymentOut(id=t.id, amount=float(t.amount), on_date=t.date) for t in items]


@router.post("/credits/{credit_id}/repayments", response_model=CreditOut, status_code=201)
async def add_credit_repayment(
    credit_id: int, body: CreditRepaymentCreate, user: CurrentUser, session: SessionDep
) -> CreditOut:
    """Внести часть тела (досрочка). Не больше остатка."""
    credit = await _get_owned_credit(session, user, credit_id)
    left = round(float(credits_svc.remaining(credit)), 2)
    if round(body.amount, 2) > left:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "amount exceeds remaining")
    await credits_svc.add_repayment(
        session, credit, Decimal(str(body.amount)), body.on_date or date.today()
    )
    return _credit_out(credit)


@router.post("/credits/{credit_id}/close", response_model=CreditOut)
async def close_credit(credit_id: int, user: CurrentUser, session: SessionDep) -> CreditOut:
    """Галочка «погашен полностью»: вносит остаток тела одной операцией (идемпотентно)."""
    credit = await _get_owned_credit(session, user, credit_id)
    left = credits_svc.remaining(credit)
    if left > 0:
        await credits_svc.add_repayment(session, credit, left, date.today())
    return _credit_out(credit)


@router.post("/credits/{credit_id}/reopen", response_model=CreditOut)
async def reopen_credit(credit_id: int, user: CurrentUser, session: SessionDep) -> CreditOut:
    """Снятие галочки: сбрасывает факт (удаляет все погашения кредита)."""
    credit = await _get_owned_credit(session, user, credit_id)
    await credits_svc.reset_repayments(session, credit)
    return _credit_out(credit)


@router.delete("/credits/{credit_id}/repayments/{repayment_id}", response_model=CreditOut)
async def delete_credit_repayment(
    credit_id: int, repayment_id: int, user: CurrentUser, session: SessionDep
) -> CreditOut:
    credit = await _get_owned_credit(session, user, credit_id)
    item = await session.get(Transaction, repayment_id)
    if item is None or item.credit_id != credit.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "repayment not found")
    await credits_svc.delete_repayment(session, item, credit)
    return _credit_out(credit)


# ── Обязательные платежи (направление C, S10) ────────────────────────────
def _bill_out(bill: Bill, category: Category | None, paid: bool) -> BillOut:
    return BillOut(
        id=bill.id,
        title=bill.title,
        amount=float(bill.amount),
        due_day=bill.due_day,
        category_id=bill.category_id,
        category_name=category.name if category else "—",
        group=category.group if category else "—",
        emoji=category.emoji if category else None,
        note=bill.note,
        is_active=bill.is_active,
        paid=paid,
        segment_override=bill.segment_override,
    )


async def _get_expense_category(session, user, category_id: int) -> Category:
    cat = await session.get(Category, category_id)
    if cat is None or cat.user_id != user.id or cat.article != "expense":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "category must be an expense subcategory")
    return cat


async def _get_owned_bill(session, user, bill_id: int) -> Bill:
    bill = await session.get(Bill, bill_id)
    if bill is None or bill.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "bill not found")
    return bill


@router.get("/bills", response_model=list[BillOut])
async def list_bills(
    user: CurrentUser,
    session: SessionDep,
    month: Optional[str] = Query(default=None),
) -> list[BillOut]:
    """Обязательные платежи с отметкой оплаты за выбранный месяц (по умолчанию — текущий)."""
    _, _, period = _parse_month(month)
    bills = await bills_svc.list_bills(session, user.id, active_only=True)
    marks = await bills_svc.marks_for_period(session, user.id, period)
    out: list[BillOut] = []
    for b in bills:
        cat = await session.get(Category, b.category_id)
        out.append(_bill_out(b, cat, b.id in marks))
    return out


@router.post("/bills", response_model=BillOut, status_code=201)
async def create_bill(
    body: BillCreate,
    user: CurrentUser,
    session: SessionDep,
) -> BillOut:
    title = body.title.strip()
    if not title:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "title is required")
    if body.amount <= 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "amount must be > 0")
    cat = await _get_expense_category(session, user, body.category_id)
    bill = await bills_svc.create_bill(
        session,
        user_id=user.id,
        title=title,
        amount=Decimal(str(body.amount)),
        due_day=body.due_day,
        category_id=body.category_id,
        note=(body.note or "").strip() or None,
    )
    return _bill_out(bill, cat, paid=False)


@router.patch("/bills/{bill_id}", response_model=BillOut)
async def update_bill(
    bill_id: int,
    body: BillUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> BillOut:
    """Правка платежа: название / сумма / число-срок / категория / заметка / активность."""
    bill = await _get_owned_bill(session, user, bill_id)
    if body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "title is required")
        bill.title = title
    if body.amount is not None:
        bill.amount = Decimal(str(body.amount))
    if body.due_day is not None:
        bill.due_day = body.due_day
    if body.category_id is not None:
        await _get_expense_category(session, user, body.category_id)
        bill.category_id = body.category_id
    if body.note is not None:
        bill.note = body.note.strip() or None
    if body.is_active is not None:
        bill.is_active = body.is_active
    if "segment_override" in body.model_fields_set:
        bill.segment_override = _valid_segment(body.segment_override)
    await session.commit()

    _, _, period = _parse_month(None)
    marks = await bills_svc.marks_for_period(session, user.id, period)
    cat = await session.get(Category, bill.category_id)
    return _bill_out(bill, cat, bill.id in marks)


@router.delete("/bills/{bill_id}", status_code=204)
async def delete_bill(
    bill_id: int,
    user: CurrentUser,
    session: SessionDep,
) -> None:
    """Удаляет платёж и его отметки. Ранее записанные операции остаются в истории."""
    bill = await _get_owned_bill(session, user, bill_id)
    await session.execute(delete(BillMark).where(BillMark.bill_id == bill.id))
    await session.delete(bill)
    await session.commit()


@router.patch("/bills/{bill_id}/paid", response_model=BillOut)
async def set_bill_paid(
    bill_id: int,
    body: BillPaidUpdate,
    user: CurrentUser,
    session: SessionDep,
) -> BillOut:
    """Ставит/снимает отметку оплаты за месяц. Отметка создаёт/удаляет расходную операцию."""
    bill = await _get_owned_bill(session, user, bill_id)
    _, _, period = _parse_month(body.month)
    await bills_svc.set_paid(session, user.id, bill, period, body.paid)
    cat = await session.get(Category, bill.category_id)
    return _bill_out(bill, cat, body.paid)


# ── Платёжный календарь (направление D, S16) ─────────────────────────────
def _valid_segment(value: Optional[int]) -> Optional[int]:
    """Проверяет segment_override: допустимо 1, 2 или None (авто)."""
    if value is not None and value not in (1, 2):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "segmentOverride must be 1, 2 or null")
    return value


def _income_schedule_out(s) -> Optional[list[IncomeSlot]]:
    """Расписание выплат дохода для вывода: schedule или фолбэк на одну легаси-выплату."""
    sched = s.income_schedule if isinstance(s.income_schedule, list) else None
    if sched:
        out: list[IncomeSlot] = []
        for row in sched:
            try:
                out.append(IncomeSlot(day=int(row["day"]), amount=float(row["amount"])))
            except (KeyError, TypeError, ValueError):
                continue
        return out or None
    if s.expected_day is not None:
        return [IncomeSlot(day=int(s.expected_day), amount=float(s.expected_amount or 0))]
    return None


def _cf_item_out(it: cashflow_svc.CashflowItem) -> CashflowItemOut:
    return CashflowItemOut(
        kind=it.kind,
        id=it.id,
        title=it.title,
        emoji=it.emoji,
        day=it.day,
        amount=float(it.amount),
        category_name=it.category_name,
        counterparty=it.counterparty,
        overridden=it.overridden,
        overdue=it.overdue,
        paid=it.paid,
        paid_amount=float(it.paid_amount),
        origin_label=it.origin_label,
        origin_period=it.origin_period,
    )


@router.get("/cashflow-plan", response_model=CashflowPlanOut)
async def cashflow_plan(
    user: CurrentUser,
    session: SessionDep,
    month: Optional[str] = Query(default=None, description="'YYYY-MM'; по умолчанию текущий месяц"),
) -> CashflowPlanOut:
    """«Платёжный календарь» V2: две плитки-половины месяца (до 15 / после 15).

    Граница фиксирована на 15-м. Доходы (в т.ч. несколько выплат) и платежи
    раскладываются по половинам по дате; просрочка переносится вперёд в ближайшую
    незакрытую половину. Месяц — из степпера ``month`` (по умолчанию текущий, в tz юзера).
    """
    plan = await cashflow_svc.build_plan(session, user, month)
    return CashflowPlanOut(
        month=plan.month,
        today=plan.today,
        boundary_day=plan.boundary_day,
        segments=[
            CashflowSegmentOut(
                index=s.index,
                label=s.label,
                expected_income=float(s.expected_income),
                obligations=float(s.obligations),
                paid_amount=float(s.paid_amount),
                coverage=float(s.coverage),
                incomes=[
                    CashflowIncomeOut(
                        name=i.name, group=i.group, emoji=i.emoji, day=i.day, amount=float(i.amount),
                        actual=i.actual,
                        planned_amount=float(i.planned_amount) if i.planned_amount is not None else None,
                    )
                    for i in s.incomes
                ],
                items=[_cf_item_out(it) for it in s.items],
            )
            for s in plan.segments
        ],
        overdue=[_cf_item_out(it) for it in plan.overdue],
    )
