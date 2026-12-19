"""Shapes of what tools accept and return (Pydantic). Shared later by our own agent (stage C) and any dashboard.

Money is Decimal with at most 2 decimals (never float); in JSON it travels as an exact string.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

TxType = Literal["expense", "income", "refund", "transfer", "opening", "revaluation"]
QuantityUnit = Literal["pcs", "kg", "g", "l", "ml"]


def Money(description: str = "", **kw) -> Decimal:  # noqa: N802 — reads like a type in the models below
    return Field(max_digits=12, decimal_places=2, description=description, **kw)


# --- inputs -------------------------------------------------------------------------

class ItemIn(BaseModel):
    name_raw: str = Field(min_length=1, max_length=200, description="As printed on the receipt")
    name_clean: str | None = Field(None, max_length=200, description="Readable name; reuse the user's earlier names")
    item_type: str | None = Field(None, max_length=100, description="Short product type, e.g. 'ice cream', 'milk'")
    quantity: Decimal = Field(Decimal(1), gt=0)
    quantity_unit: QuantityUnit | None = Field(None, description="pcs, kg, g, l or ml")
    price_eur: Decimal = Money("Line total after discount; discount and deposit-return lines are negative")
    discount_eur: Decimal | None = Money("Information only; already included in price_eur", default=None)


class TransactionIn(BaseModel):
    type: TxType = "expense"
    amount_eur: Decimal | None = Money(
        "Euros, positive. Not needed for revaluation (give new_value_eur). Opening may be any amount.",
        default=None)
    date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$",
                             description="YYYY-MM-DD in the user's time zone; omit for 'now'")
    time: str | None = Field(None, pattern=r"^\d{2}:\d{2}$", description="HH:MM; a date without time = 12:00")
    account: str | None = Field(None, max_length=100,
                                description="Account name or alias; omit to use the default account")
    to_account: str | None = Field(None, max_length=100, description="Only for transfers: the receiving account")
    category: str | None = Field(None, max_length=100,
                                 description="Required for expense and refund; optional for income and transfer")
    merchant: str | None = Field(None, max_length=200)
    note: str | None = Field(None, max_length=1000)
    tags: list[str] = Field(default_factory=list, max_length=10)
    units: Decimal | None = Field(None, gt=0, description="Coins (for coin accounts) or foreign money paid")
    unit: str | None = Field(None, pattern=r"^[A-Za-z0-9]{2,10}$", description="e.g. BTC, USD")
    new_value_eur: Decimal | None = Money("Revaluation only: the value the user says the account is worth now",
                                          default=None)
    items: list[ItemIn] = Field(default_factory=list, max_length=200)
    source: Literal["chat", "receipt"] = "chat"


# --- outputs ------------------------------------------------------------------------

class CategoryOut(BaseModel):
    id: int
    name: str
    kind: str = Field(description="regular = everyday (in the forecast); structural = counts as spending, "
                                  "not in the forecast; excluded = neither spending nor income (e.g. loans)")
    parent: str | None = None
    description: str | None = None
    aliases: list[str] = Field(default_factory=list)
    icon: str | None = Field(None, description="Emoji or 'logo:<shop>'; empty = picked from the name")


class AccountOut(BaseModel):
    id: int
    name: str
    description: str | None = None
    unit: str = "EUR"
    is_default_expense: bool = False
    is_default_income: bool = False
    is_active: bool = True
    balance_eur: Decimal | None = Field(None, description="EUR accounts: current balance")
    balance_units: Decimal | None = Field(None, description="Coin accounts: number of coins held")
    net_invested_eur: Decimal | None = Field(None, description="Coin accounts: euros put in minus taken out")
    group_name: str | None = Field(None, description="The group (folder) the account sits in, if any")
    sort_order: int = 0
    daily_plan_eur: Decimal | None = Field(None, description="The user's own 'safe to spend per day' plan")


class ContextOut(BaseModel):
    today: date = Field(description="Today's date in the user's time zone. Use it for 'today', 'yesterday', etc.")
    weekday: str
    timezone: str
    accounts: list[AccountOut]
    categories: list[CategoryOut]
    notes: list[str] = Field(default_factory=list, description="Anything Claude should know before acting")


class AddAccountOut(BaseModel):
    account: AccountOut
    opening_transaction_id: int | None = None
    warnings: list[str] = Field(default_factory=list)


class TxPreview(BaseModel):
    number: int
    summary: str = Field(description="Show this line to the user before asking for 'yes'")
    type: TxType
    amount_eur: Decimal
    account: str
    to_account: str | None = None
    category: str | None = None
    occurred_at: datetime
    items_count: int = 0


class PreviewOut(BaseModel):
    status: Literal["ready", "needs_info"]
    draft_id: str | None = None
    expires_at: datetime | None = None
    transactions: list[TxPreview] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list, description="Ask the user exactly these, then preview again")
    next_step: str


class ItemOut(BaseModel):
    name_raw: str
    name_clean: str | None = None
    item_type: str | None = None
    quantity: Decimal
    quantity_unit: str | None = None
    price_eur: Decimal


class TransactionOut(BaseModel):
    id: int
    occurred_at: datetime
    day: date
    type: TxType
    amount_eur: Decimal
    account: str
    to_account: str | None = None
    category: str | None = None
    merchant: str | None = None
    note: str | None = None
    tags: list[str] = Field(default_factory=list)
    units: Decimal | None = None
    unit: str | None = None
    status: Literal["active", "void"]
    void_reason: str | None = None
    items: list[ItemOut] = Field(default_factory=list)


class SaveOut(BaseModel):
    status: Literal["saved", "already_saved"]
    transaction_ids: list[int]
    warnings: list[str] = Field(default_factory=list)


class FindOut(BaseModel):
    transactions: list[TransactionOut]
    truncated: bool = Field(description="True if there were more matches than the limit")


class VoidOut(BaseModel):
    status: Literal["voided", "restored"]
    transaction: TransactionOut
    warnings: list[str] = Field(default_factory=list)


class UpdateOut(BaseModel):
    transaction: TransactionOut
    changed: list[str] = Field(description="Which fields changed")
    warnings: list[str] = Field(default_factory=list)


class CategoryChangeOut(BaseModel):
    category: CategoryOut
    is_active: bool = True
    warnings: list[str] = Field(default_factory=list)


class MergeOut(BaseModel):
    source: str
    target: str
    moved_transactions: int
    warnings: list[str] = Field(default_factory=list)


class AccountChangeOut(BaseModel):
    account: AccountOut
    warnings: list[str] = Field(default_factory=list)


class QueryColumn(BaseModel):
    name: str
    type: str


class QueryOut(BaseModel):
    columns: list[QueryColumn]
    rows: list[list[Any]] = Field(description="Money and other numbers come as exact strings")
    row_count: int
    truncated: bool = Field(description="True if the answer was cut at the row or size limit")


class FlowLine(BaseModel):
    kind: Literal["income", "refund", "opening", "transfer", "expense", "revaluation"]
    name: str = Field(description="Category, other account, or 'market'")
    parent: str | None = Field(None, description="Parent category, if any")
    amount_eur: Decimal


class AccountPeriod(BaseModel):
    account: str
    unit: str
    description: str | None = None
    start_eur: Decimal = Field(description="Balance at the start of the period (EUR accounts); net euros in for coins")
    money_in: list[FlowLine]
    money_out: list[FlowLine]
    total_in_eur: Decimal
    total_out_eur: Decimal
    end_eur: Decimal
    start_units: Decimal | None = None
    end_units: Decimal | None = None


class Flow(BaseModel):
    source: str
    target: str
    amount_eur: Decimal


class CategoryRate(BaseModel):
    category: str
    parent: str | None = None
    spent_in_window_eur: Decimal
    avg_per_day_eur: Decimal


class ForecastOut(BaseModel):
    account: str
    today: date
    balance_eur: Decimal = Field(description="Current balance (or the balance the user gave)")
    spent_this_month_eur: Decimal = Field(description="All spending on this account this month so far")
    spent_this_month_regular_eur: Decimal
    days_left: int = Field(description="Days after today until the end of the month")
    window_from: date = Field(description="Start of the period the averages are based on")
    days_of_data: int
    avg_per_day_eur: Decimal = Field(description="Average REGULAR spending per day on this account")
    by_category: list[CategoryRate]
    projected_rest_of_month_eur: Decimal = Field(description="avg_per_day × days_left (baseline only)")
    expected_end_balance_eur: Decimal = Field(description="balance − projected (baseline only)")
    notes: list[str] = Field(default_factory=list)


class BalanceOut(BaseModel):
    account: str
    unit: str
    on: date
    balance_eur: Decimal | None = Field(None, description="EUR accounts: balance at the end of that day")
    units: Decimal | None = Field(None, description="Coin accounts: coins held at the end of that day")
    net_invested_eur: Decimal | None = Field(None, description="Coin accounts: euros put in minus taken out")
    note: str | None = None


class DayTotal(BaseModel):
    day: date = Field(description="The day, or the first day of the month when bucket = month")
    spent_eur: Decimal
    income_eur: Decimal
    daily_eur: Decimal | None = Field(None, description="Everyday (regular) spending on the daily-spending account")
    above_plan_by_eur: Decimal | None = Field(None, description="How much daily_eur went above the daily plan")


class CategoryTotal(BaseModel):
    category: str
    parent: str | None = None
    amount_eur: Decimal
    count: int


class CategoryGroup(BaseModel):
    """A top category with its subcategories, totals and last period's total for comparison."""
    name: str
    amount_eur: Decimal
    prev_amount_eur: Decimal | None = None
    pct: int = Field(description="Share of the period's total, 0–100")
    count: int
    kids: list[CategoryTotal] = Field(default_factory=list)


class CoinHolding(BaseModel):
    account: str
    units: Decimal
    unit: str


class Hero(BaseModel):
    """The one big number: money you have now (euro accounts), coins listed separately."""
    label: str
    balance_eur: Decimal | None = None
    accounts_count: int
    coins: list[CoinHolding] = Field(default_factory=list)


class SafeToSpend(BaseModel):
    account: str
    balance_eur: Decimal
    days_left: int = Field(description="Days until the end of the month, today included")
    per_day_eur: Decimal = Field(description="The plan in use: the user's own plan, or the calculated amount")
    is_custom: bool = Field(description="True when per_day_eur is the user's own plan")
    calculated_per_day_eur: Decimal = Field(description="balance ÷ days_left: reach the end of the month at 0")
    avg_per_day_eur: Decimal = Field(description="What you usually spend a day (regular spending)")
    spent_today_eur: Decimal = Field(description="Everyday spending today on this account")
    left_today_eur: Decimal = Field(description="per_day − spent today (0 when above)")
    on_track: bool
    days_of_data: int


class TxRow(BaseModel):
    """One list row, with its sign and look decided by the server (the page never works out signs)."""
    id: int
    occurred_at: datetime
    day: date
    type: TxType
    amount_eur: Decimal = Field(description="Always positive; `sign` says the direction")
    sign: Literal["+", "−", ""]
    tone: Literal["expense", "income", "refund", "transfer", "neutral"]
    counts: bool = Field(description="False for loans, transfers, openings and revaluations")
    account: str
    to_account: str | None = None
    category: str | None = None
    parent: str | None = None
    merchant: str | None = None
    note: str | None = None
    tags: list[str] = Field(default_factory=list)
    units: Decimal | None = None
    unit: str | None = None
    items_count: int = 0


class AccountGroup(BaseModel):
    name: str
    total_eur: Decimal = Field(description="Sum of the euro accounts in the group")
    accounts: list[str]


class DashboardOut(BaseModel):
    """Everything the in-chat app screen needs for one period, calculated by code in one call."""
    today: date
    date_from: date
    date_to: date
    account: str | None = Field(None, description="The account filter, or None for all accounts")
    hero: Hero
    safe_to_spend: SafeToSpend | None = None
    spending_eur: Decimal = Field(description="Spending in the period (refunds subtracted, loans excluded)")
    income_eur: Decimal = Field(description="Real income in the period (loans excluded)")
    prev_from: date | None = None
    prev_to: date | None = None
    prev_spending_eur: Decimal | None = None
    prev_income_eur: Decimal | None = None
    days: list[DayTotal] = Field(description="Per day, for the list headers")
    bucket: Literal["day", "month"] = Field(description="How `series` is grouped (month for long periods)")
    series: list[DayTotal] = Field(description="For the chart")
    spending_groups: list[CategoryGroup]
    income_groups: list[CategoryGroup]
    transactions: list[TxRow]
    has_more: bool
    quick_categories: list[str] = Field(description="Most used spending categories lately, for one-tap adding")
    accounts: list[AccountOut]
    account_groups: list[AccountGroup] = Field(default_factory=list, description="Folders of accounts, A–Z")
    categories: list[CategoryOut]


class OpenAppOut(BaseModel):
    view: Literal["transactions", "report", "accounts", "add"]
    date_from: date
    date_to: date
    message: str


class OverviewOut(BaseModel):
    date_from: date
    date_to: date
    accounts: list[AccountPeriod]
    flows: list[Flow] = Field(description="Ready for a money-flow (Sankey) chart: source → target, amount")
    income_eur: Decimal = Field(description="Real income in the period (borrowed money excluded)")
    spending_eur: Decimal = Field(description="Spending in the period (refunds subtracted, loans excluded)")
    checks: list[str] = Field(default_factory=list, description="Self-checks that passed")
    warnings: list[str] = Field(default_factory=list)
