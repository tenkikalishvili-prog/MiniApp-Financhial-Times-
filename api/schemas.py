"""Схемы запросов и ответов HTTP-API.

Суммы отдаём числом (рубли) — фронту удобно считать/форматировать.
Ключи в camelCase, чтобы совпадали с типами во фронте (webapp/src/types.ts).
"""

from __future__ import annotations

from datetime import date
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field


class CamelModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)


# ── Пользователь ─────────────────────────────────────────────────────────
class MeOut(CamelModel):
    id: int
    telegram_id: int = Field(serialization_alias="telegramId")
    name: str
    currency: str
    theme: str
    needs_onboarding: bool = Field(serialization_alias="needsOnboarding")
    planned_income: Optional[float] = Field(default=None, serialization_alias="plannedIncome")
    planned_spending: Optional[float] = Field(default=None, serialization_alias="plannedSpending")


# ── Онбординг (лёгкий мастер: доход + общий лимит трат) ───────────────────
class OnboardingIn(CamelModel):
    monthly_income: Optional[float] = Field(default=None, validation_alias="monthlyIncome")
    monthly_spending: Optional[float] = Field(default=None, validation_alias="monthlySpending")


# ── Настройки уведомлений бота ───────────────────────────────────────────
class SettingsOut(CamelModel):
    timezone: str
    morning_enabled: bool = Field(serialization_alias="morningEnabled")
    morning_hour: int = Field(serialization_alias="morningHour")
    evening_enabled: bool = Field(serialization_alias="eveningEnabled")
    evening_hour: int = Field(serialization_alias="eveningHour")
    reminders_enabled: bool = Field(serialization_alias="remindersEnabled")


class SettingsUpdate(CamelModel):
    timezone: Optional[str] = Field(default=None)
    morning_enabled: Optional[bool] = Field(default=None, validation_alias="morningEnabled")
    morning_hour: Optional[int] = Field(default=None, ge=0, le=23, validation_alias="morningHour")
    evening_enabled: Optional[bool] = Field(default=None, validation_alias="eveningEnabled")
    evening_hour: Optional[int] = Field(default=None, ge=0, le=23, validation_alias="eveningHour")
    reminders_enabled: Optional[bool] = Field(default=None, validation_alias="remindersEnabled")


# ── Обзор месяца ─────────────────────────────────────────────────────────
class TopSpendOut(CamelModel):
    category_id: int = Field(serialization_alias="subcategoryId")
    name: str
    emoji: Optional[str]
    spent: float
    limit: float


class OverviewOut(CamelModel):
    month: str  # YYYY-MM
    income: float
    expense: float
    cash_in: float = Field(serialization_alias="cashIn")
    cash_out: float = Field(serialization_alias="cashOut")
    remaining: float
    # Блок «Долги» на Аналитике: движение за месяц (только долги, без целей) + позиция.
    debt_in: float = Field(serialization_alias="debtIn")
    debt_out: float = Field(serialization_alias="debtOut")
    debt_i_owe: float = Field(serialization_alias="debtIOwe")  # я должен (накопительно)
    debt_owed_to_me: float = Field(serialization_alias="debtOwedToMe")  # мне должны
    # Разложение долговых движений месяца по смыслу (для «Свободно за месяц»).
    debt_borrowed: float = Field(serialization_alias="debtBorrowed")  # занял (не доход)
    debt_repaid: float = Field(serialization_alias="debtRepaid")  # вернул свой долг
    debt_lent: float = Field(serialization_alias="debtLent")  # дал в долг
    debt_returned: float = Field(serialization_alias="debtReturned")  # вернули мне
    # «Свободно за месяц» = доход − расход − (вернул + дал − вернули мне). Заём НЕ считается.
    free: float
    daily_limit: float = Field(serialization_alias="dailyLimit")
    days_left: int = Field(serialization_alias="daysLeft")
    has_budget: bool = Field(serialization_alias="hasBudget")
    top_spend: list[TopSpendOut] = Field(serialization_alias="topSpend")


# ── Аналитика (donut + drill-down по подкатегориям) ──────────────────────
class SubSliceOut(CamelModel):
    name: str
    emoji: Optional[str]
    value: float


class SliceOut(CamelModel):
    name: str
    emoji: Optional[str]
    value: float
    kind: str = "expense"  # 'expense' | 'debt' (синтетический слайс «Погашение долгов»)
    subcategories: list[SubSliceOut] = []


class AnalyticsOut(CamelModel):
    month: str
    article: str  # expense | income
    total: float
    slices: list[SliceOut]


# ── Бюджет ───────────────────────────────────────────────────────────────
class BudgetLineOut(CamelModel):
    category_id: int = Field(serialization_alias="subcategoryId")
    group: str
    name: str
    emoji: Optional[str]
    spent: float
    limit: float


# ── Бюджет: полный обзор всех категорий каруселью ─────────────────────────
class IncomeSlot(CamelModel):
    """Одна выплата планового дохода: день месяца (1–31) и сумма ₽ (V2, S16.1)."""

    day: int = Field(ge=1, le=31)
    amount: float = Field(ge=0)


class BudgetSubOut(CamelModel):
    subcategory_id: int = Field(serialization_alias="subcategoryId")
    name: str
    emoji: Optional[str]
    spent: float
    limit: float
    # Плановый доход для платёжного календаря (S16) — значимо только для income-подкатегорий.
    expected_day: Optional[int] = Field(default=None, serialization_alias="expectedDay")
    expected_amount: Optional[float] = Field(default=None, serialization_alias="expectedAmount")
    # V2 (S16.1): несколько выплат в месяц — [{day, amount}, …].
    income_schedule: Optional[list[IncomeSlot]] = Field(
        default=None, serialization_alias="incomeSchedule"
    )


class BudgetGroupViewOut(CamelModel):
    group: str
    emoji: Optional[str]
    spent: float
    limit: float
    subcategories: list[BudgetSubOut]


# ── Переименование подкатегории ───────────────────────────────────────────
class CategoryRename(CamelModel):
    name: str
    # Плановый доход (S16) — только для income-подкатегорий. Присланы (в т.ч. null)
    # ⇒ обновляем; отсутствуют ⇒ не трогаем (различаем по model_fields_set в роуте).
    expected_day: Optional[int] = Field(
        default=None, ge=1, le=31, validation_alias="expectedDay"
    )
    expected_amount: Optional[float] = Field(
        default=None, ge=0, validation_alias="expectedAmount"
    )
    # V2 (S16.1): несколько выплат в месяц. Прислан (в т.ч. []/null) ⇒ обновляем;
    # отсутствует ⇒ не трогаем (различаем по model_fields_set в роуте).
    income_schedule: Optional[list[IncomeSlot]] = Field(
        default=None, validation_alias="incomeSchedule"
    )


# ── Переименование категории (группы) ─────────────────────────────────────
class GroupRename(CamelModel):
    old_name: str = Field(validation_alias="oldName")
    new_name: str = Field(validation_alias="newName")
    article: str = "expense"


class GroupRenameOut(CamelModel):
    group: str
    renamed: int


# ── Создание подкатегории / категории ────────────────────────────────────
class SubcategoryCreate(CamelModel):
    article: str = "expense"
    group: str
    name: str
    emoji: Optional[str] = None


class CreatedSubcategoryOut(CamelModel):
    id: int
    name: str
    emoji: Optional[str]
    group: str
    article: str


# ── Удаление подкатегории / категории ────────────────────────────────────
class DeleteResultOut(CamelModel):
    # 'deleted' — удалено физически; 'archived' — скрыто (по подкатегории есть операции)
    action: str
    id: int


class GroupDeleteResultOut(CamelModel):
    deleted: int
    archived: int


# ── Категории (для экрана «Добавить») ────────────────────────────────────
class SubcategoryOut(CamelModel):
    id: int
    name: str
    emoji: Optional[str]


class CategoryGroupOut(CamelModel):
    group: str
    emoji: Optional[str]
    subcategories: list[SubcategoryOut]


# ── Операции ─────────────────────────────────────────────────────────────
class TransactionOut(CamelModel):
    id: int
    article: str
    # kind — тип движения для рендера: expense | income | goal | debt.
    kind: str
    # flow — знак движения ДС для операций по целям/долгам: in | out. NULL у доход/расход.
    flow: Optional[str] = None
    category_id: Optional[int] = Field(default=None, serialization_alias="categoryId")
    category_name: str = Field(serialization_alias="categoryName")
    subcategory_name: str = Field(serialization_alias="subcategoryName")
    emoji: Optional[str]
    amount: float
    date: date
    comment: Optional[str]
    # Привязка к цели/долгу — чтобы из «Истории» открыть карточку.
    goal_id: Optional[int] = Field(default=None, serialization_alias="goalId")
    debt_id: Optional[int] = Field(default=None, serialization_alias="debtId")
    debt_role: Optional[str] = Field(default=None, serialization_alias="debtRole")


class TransactionCreate(CamelModel):
    # ``on_date`` (alias ``date``) намеренно НЕ называется ``date``: одноимённое поле
    # в связке с ``from __future__ import annotations`` затеняет тип ``date`` собственным
    # значением по умолчанию, и pydantic резолвит тип в NoneType (см. TransactionUpdate).
    category_id: int = Field(validation_alias="categoryId")
    amount: float
    on_date: Optional[date] = Field(default=None, validation_alias="date")
    comment: Optional[str] = None


class TransactionUpdate(CamelModel):
    """Частичное изменение операции. Любое поле опционально — меняем присланные.

    ``on_date`` (alias ``date``) намеренно НЕ называется ``date``: одноимённое поле
    в связке с ``from __future__ import annotations`` затеняет тип ``date`` собственным
    значением по умолчанию, и pydantic резолвит тип в NoneType.
    """

    amount: Optional[float] = Field(default=None, gt=0)
    category_id: Optional[int] = Field(default=None, validation_alias="categoryId")
    on_date: Optional[date] = Field(default=None, validation_alias="date")
    comment: Optional[str] = None


# ── Изменение бюджета подкатегории ───────────────────────────────────────
class BudgetSet(CamelModel):
    amount: float


# ── Умный ввод (S5 в приложении): «кофе 350» → предзаполнение ─────────────
class SmartParseIn(CamelModel):
    text: str


class SmartParseOut(CamelModel):
    amount: Optional[float]          # None — сумму распознать не удалось
    description: str                 # очищенное описание (без суммы/валюты)
    article: str                     # предполагаемая статья: expense | income | debt
    matched: bool                    # угадана ли подкатегория
    category_id: Optional[int] = Field(default=None, serialization_alias="categoryId")
    group: Optional[str] = None      # категория (группа) подобранной подкатегории
    subcategory_name: Optional[str] = Field(default=None, serialization_alias="subcategoryName")
    emoji: Optional[str] = None


# ── Долги (направление C, S8) ────────────────────────────────────────────
class DebtOut(CamelModel):
    id: int
    direction: str                   # owe — я должен; lent — мне должны
    counterparty: str                # кому / кто должен
    amount: float                    # изначальная сумма
    paid: float                      # погашено (S9; пока 0)
    remaining: float                 # остаток = amount − paid
    due_date: Optional[date] = Field(default=None, serialization_alias="dueDate")
    # Дата движения тела (когда деньги перешли) — операция-тело в реестре.
    started_on: Optional[date] = Field(default=None, serialization_alias="startedOn")
    note: Optional[str] = None
    is_closed: bool = Field(serialization_alias="isClosed")
    # Платёжный календарь (S16): ручной перенос между отрезками (1 | 2 | null).
    segment_override: Optional[int] = Field(default=None, serialization_alias="segmentOverride")


class DebtCreate(CamelModel):
    direction: str
    counterparty: str
    amount: float
    # ``due_date`` (alias ``dueDate``) намеренно НЕ называется ``date`` — см. TransactionCreate.
    due_date: Optional[date] = Field(default=None, validation_alias="dueDate")
    # Дата движения тела долга (по умолчанию сегодня). Старый долг → прошлая дата.
    started_on: Optional[date] = Field(default=None, validation_alias="startedOn")
    note: Optional[str] = None


class DebtUpdate(CamelModel):
    """Частичное изменение долга. Любое поле опционально — меняем присланные."""

    direction: Optional[str] = None
    counterparty: Optional[str] = None
    amount: Optional[float] = Field(default=None, gt=0)
    due_date: Optional[date] = Field(default=None, validation_alias="dueDate")
    started_on: Optional[date] = Field(default=None, validation_alias="startedOn")
    note: Optional[str] = None
    is_closed: Optional[bool] = Field(default=None, validation_alias="isClosed")
    # Перенос между отрезками платёжного календаря (S16): 1 | 2 | null. Различаем
    # «не прислано» и «null» через model_fields_set в роуте.
    segment_override: Optional[int] = Field(default=None, validation_alias="segmentOverride")


class DebtPaymentOut(CamelModel):
    id: int
    amount: float
    # сериализуем как ``date`` наружу; внутри поле зовётся on_date (см. TransactionCreate).
    on_date: date = Field(serialization_alias="date")


class DebtPaymentCreate(CamelModel):
    amount: float = Field(gt=0)
    # ``on_date`` (alias ``date``) намеренно НЕ называется ``date`` — см. TransactionCreate.
    on_date: Optional[date] = Field(default=None, validation_alias="date")


# ── Финансовые цели (направление D, S13) ─────────────────────────────────
class GoalOut(CamelModel):
    id: int
    title: str                       # на что копим
    target_amount: float = Field(serialization_alias="targetAmount")  # сколько нужно
    saved: float                     # накоплено (сумма пополнений)
    remaining: float                 # остаток = target − saved
    deadline: Optional[date] = None  # срок цели
    note: Optional[str] = None
    is_done: bool = Field(serialization_alias="isDone")


class GoalCreate(CamelModel):
    title: str
    target_amount: float = Field(gt=0, validation_alias="targetAmount")
    deadline: Optional[date] = None
    note: Optional[str] = None


class GoalUpdate(CamelModel):
    """Частичное изменение цели. Любое поле опционально — меняем присланные."""

    title: Optional[str] = None
    target_amount: Optional[float] = Field(default=None, gt=0, validation_alias="targetAmount")
    deadline: Optional[date] = None
    note: Optional[str] = None
    is_done: Optional[bool] = Field(default=None, validation_alias="isDone")


class GoalContributionOut(CamelModel):
    id: int
    amount: float
    # сериализуем как ``date`` наружу; внутри — on_date (см. TransactionCreate).
    on_date: date = Field(serialization_alias="date")


class GoalContributionCreate(CamelModel):
    amount: float = Field(gt=0)
    on_date: Optional[date] = Field(default=None, validation_alias="date")


# ── Обязательные платежи (направление C, S10) ────────────────────────────
class BillOut(CamelModel):
    id: int
    title: str
    amount: float
    due_day: int = Field(serialization_alias="dueDay")
    category_id: int = Field(serialization_alias="categoryId")
    category_name: str = Field(serialization_alias="categoryName")  # подкатегория
    group: str                                                       # категория (группа)
    emoji: Optional[str] = None
    note: Optional[str] = None
    is_active: bool = Field(serialization_alias="isActive")
    paid: bool  # оплачен ли за выбранный месяц
    # Платёжный календарь (S16): ручной перенос между отрезками (1 | 2 | null).
    segment_override: Optional[int] = Field(default=None, serialization_alias="segmentOverride")


class BillCreate(CamelModel):
    title: str
    amount: float = Field(gt=0)
    due_day: int = Field(ge=1, le=31, validation_alias="dueDay")
    category_id: int = Field(validation_alias="categoryId")
    note: Optional[str] = None


class BillUpdate(CamelModel):
    title: Optional[str] = None
    amount: Optional[float] = Field(default=None, gt=0)
    due_day: Optional[int] = Field(default=None, ge=1, le=31, validation_alias="dueDay")
    category_id: Optional[int] = Field(default=None, validation_alias="categoryId")
    note: Optional[str] = None
    is_active: Optional[bool] = Field(default=None, validation_alias="isActive")
    # Перенос между отрезками платёжного календаря (S16): 1 | 2 | null. Различаем
    # «не прислано» и «null» через model_fields_set в роуте.
    segment_override: Optional[int] = Field(default=None, validation_alias="segmentOverride")


class BillPaidUpdate(CamelModel):
    month: str          # 'YYYY-MM'
    paid: bool


# ── Платёжный календарь (направление D, S16) ─────────────────────────────
class CashflowItemOut(CamelModel):
    """Одно обязательство к оплате (платёж или долг) внутри половины месяца."""

    kind: str                        # 'bill' | 'debt'
    id: int
    title: str
    emoji: Optional[str] = None
    day: int                         # число месяца-срок (1–31, склампленное)
    amount: float
    category_name: Optional[str] = Field(default=None, serialization_alias="categoryName")
    counterparty: Optional[str] = None
    overridden: bool = False         # перенесён вручную в эту половину
    overdue: bool = False            # срок уже прошёл
    paid: bool = False               # обязательство закрыто полностью (оплачен / долг возвращён)
    paid_amount: float = Field(default=0.0, serialization_alias="paidAmount")  # уже оплачено/возвращено
    origin_label: Optional[str] = Field(default=None, serialization_alias="originLabel")
    origin_period: Optional[str] = Field(default=None, serialization_alias="originPeriod")


class CashflowIncomeOut(CamelModel):
    """Одна выплата планового дохода (день + сумма) внутри половины месяца."""

    name: str
    group: str
    emoji: Optional[str] = None
    day: int
    amount: float
    actual: bool = False             # деньги уже пришли — amount фактический, иначе плановый
    planned_amount: Optional[float] = Field(default=None, serialization_alias="plannedAmount")


class CashflowSegmentOut(CamelModel):
    """Половина месяца (① до 15 / ② после 15): три цифры + детализация."""

    index: int                       # 1 | 2
    label: str
    expected_income: float = Field(serialization_alias="expectedIncome")  # «Придёт»
    obligations: float               # «К оплате» — весь план половины (оплаченные + нет)
    paid_amount: float = Field(default=0.0, serialization_alias="paidAmount")  # уже оплачено
    coverage: float                  # «Останется» = доход − обязательства (может быть < 0)
    incomes: list[CashflowIncomeOut]
    items: list[CashflowItemOut]


class CashflowPlanOut(CamelModel):
    """Ответ ``GET /api/cashflow-plan`` — две плитки за выбранный месяц."""

    month: str                       # 'YYYY-MM'
    today: date
    boundary_day: int = Field(serialization_alias="boundaryDay")  # всегда 15
    segments: list[CashflowSegmentOut]
    overdue: list[CashflowItemOut] = []  # просрочка прошлых месяцев — отдельным блоком


# ── Кредиты и досрочное погашение ────────────────────────────────────────
class CreditOut(CamelModel):
    id: int
    kind: str                         # credit | card
    bank: str
    amount: float                     # тело кредита
    paid: float                       # факт досрочки
    remaining: float                  # остаток = amount − paid
    monthly_payment: float = Field(serialization_alias="monthlyPayment")
    note: Optional[str] = None
    is_closed: bool = Field(serialization_alias="isClosed")


class CreditsOut(CamelModel):
    fund: float                       # фонд досрочного погашения (рекомендуемая сумма)
    total_debt: float = Field(serialization_alias="totalDebt")
    freed_payments: float = Field(serialization_alias="freedPayments")
    paid_total: float = Field(serialization_alias="paidTotal")
    # Досрочка, внесённая в выбранном месяце (для блока «Досрочное погашение» на «Платежах»).
    month_paid: float = Field(serialization_alias="monthPaid")
    items: list[CreditOut]


class CreditCreate(CamelModel):
    kind: str = "credit"
    bank: str
    amount: float = Field(gt=0)
    monthly_payment: float = Field(default=0, ge=0, validation_alias="monthlyPayment")
    note: Optional[str] = None


class CreditUpdate(CamelModel):
    kind: Optional[str] = None
    bank: Optional[str] = None
    amount: Optional[float] = Field(default=None, gt=0)
    monthly_payment: Optional[float] = Field(default=None, ge=0, validation_alias="monthlyPayment")
    note: Optional[str] = None


class CreditFundUpdate(CamelModel):
    fund: float = Field(ge=0)


class CreditRepaymentOut(CamelModel):
    id: int
    amount: float
    on_date: date = Field(serialization_alias="date")


class CreditRepaymentCreate(CamelModel):
    amount: float = Field(gt=0)
    on_date: Optional[date] = Field(default=None, validation_alias="date")


# ── Геймификация: серия (G1) ─────────────────────────────────────────────
class StreakOut(CamelModel):
    current: int                       # текущая серия (дней подряд «день закрыт»)
    longest: int                       # рекорд
    closed_today: bool = Field(serialization_alias="closedToday")
    at_risk: bool = Field(serialization_alias="atRisk")  # серия идёт, сегодня ещё не закрыт
    today: date                        # локальная дата пользователя
    freezes: int = 0                   # заморозок сейчас
    max_freezes: int = Field(default=2, serialization_alias="maxFreezes")
    freeze_cost: int = Field(default=150, serialization_alias="freezeCost")  # цена заморозки, XP
    frozen_yesterday: bool = Field(default=False, serialization_alias="frozenYesterday")


# ── Геймификация: кольцо дня (G2) ────────────────────────────────────────
class WeekDayOut(CamelModel):
    day: date
    state: str                          # within | over | open


class DayRingOut(CamelModel):
    has_budget: bool = Field(serialization_alias="hasBudget")
    today: date
    today_spent: float = Field(serialization_alias="todaySpent")
    daily_target: float = Field(serialization_alias="dailyTarget")
    status: str                         # good | medium | bad
    pct: int                            # доля дневного ориентира, % (может быть > 100)
    days_closed: int = Field(serialization_alias="daysClosed")
    days_within: int = Field(serialization_alias="daysWithin")
    week: list[WeekDayOut]


# ── Геймификация: XP и уровень (G3) ──────────────────────────────────────
class XpOut(CamelModel):
    xp: int                              # заработано всего
    spent: int                           # потрачено (заморозки)
    balance: int                         # доступно
    today: int                           # заработано сегодня
    level: int
    level_name: str = Field(serialization_alias="levelName")
    level_start: int = Field(serialization_alias="levelStart")
    next_at: int = Field(serialization_alias="nextAt")
    progress: int                        # % внутри уровня
