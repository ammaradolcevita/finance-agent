"""Shapes of what tools accept and return (Pydantic). Shared later by our own agent (stage C) and any dashboard.

Money is Decimal with at most 2 decimals (never float); in JSON it travels as an exact string.
"""

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

TxType = Literal["expense", "income", "refund", "transfer", "opening", "revaluation"]
QuantityUnit = Literal["pcs", "kg", "g", "l", "ml"]


def Money(description: str = "", **kw) -> Decimal:  # noqa: N802 — reads like a type in the models below
    return Field(max_digits=12, decimal_places=2, description=description, **kw)


# --- inputs -------------------------------------------------------------------------

class ItemIn(BaseModel):
    model_config = ConfigDict(extra="forbid")      # an unknown field is an error, never silently dropped
    name_raw: str = Field(min_length=1, max_length=200, description="As printed on the receipt")
    name_clean: str | None = Field(None, max_length=200, description="Readable name; reuse the user's earlier names")
    item_type: str | None = Field(None, max_length=100, description="Short product type, e.g. 'ice cream', 'milk'")
    quantity: Decimal = Field(Decimal(1), gt=0)
    quantity_unit: QuantityUnit | None = Field(None, description="pcs, kg, g, l or ml")
    price_eur: Decimal | None = Money("Line total after discount, ONLY if known (receipt or the user said it); "
                                      "never estimate or split a total. Leave it out when unknown. Deposit-return "
                                      "lines are negative", default=None)
    discount_eur: Decimal | None = Field(None, ge=0, max_digits=12, decimal_places=2,
                                         description="Money SAVED on this line (positive), whenever the receipt or "
                                                     "the user shows a discount; price_eur is already after it. "
                                                     "Used for 'how much did I save on discounts'.")


class TransactionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")      # e.g. the old `note` field: refused, so nothing is lost
    type: TxType = "expense"
    amount_eur: Decimal | None = Money(
        "Euros, positive. Not needed for revaluation (give new_value_eur). Opening may be any amount.",
        default=None)
    amount: Decimal | None = Money(
        "The amount as the user said it, in `currency` (default: the account's own currency). For foreign "
        "money add amount_eur if the bank shows the euros. Positive; the type gives the direction.", default=None)
    currency: Literal["EUR", "USD"] | None = Field(
        None, description="Currency of `amount` (e.g. USD for a dollar payment from a euro card; the server "
                          "converts at that day's ECB rate and keeps the dollars on the record)")
    to_amount: Decimal | None = Money("Transfers between currencies: what arrived, in the receiving account's "
                                      "currency, if the user knows it (includes bank fees)", default=None)
    date: str | None = Field(None, pattern=r"^\d{4}-\d{2}-\d{2}$",
                             description="YYYY-MM-DD in the user's time zone; omit for 'now'")
    time: str | None = Field(None, pattern=r"^\d{2}:\d{2}$", description="HH:MM; a date without time = 12:00")
    account: str | None = Field(None, max_length=100,
                                description="Account name; omit to use the default account")
    to_account: str | None = Field(None, max_length=100, description="Only for transfers: the receiving account")
    category: str | None = Field(None, max_length=100,
                                 description="Required for expense and refund; optional for income and transfer")
    merchant: str | None = Field(None, max_length=200)
    context: str | None = Field(
        None, max_length=2000,
        description="Extra context the user gave about THIS purchase, in their own words, only if they said "
                    "it: circumstances, how it went, what happened after (\"missed the last bus, took a taxi\"; "
                    "\"a gift for a friend\"). Never invent or infer it. Products go in "
                    "items, not here. About a whole day or week? That is an account note (save_note), not this.")
    tags: list[str] = Field(default_factory=list, max_length=10)
    units: Decimal | None = Field(None, gt=0, description="Coins (for coin accounts) or foreign money paid")
    unit: str | None = Field(None, pattern=r"^[A-Za-z0-9]{2,10}$", description="e.g. BTC, USD")
    new_value_eur: Decimal | None = Money("Revaluation only: what the account is worth, IN THE ACCOUNT'S OWN currency",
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
    side: str = Field("expense", description="expense | income | both: expenses and refunds use expense "
                                             "categories, income uses income categories; both = e.g. loans")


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
    kind: str = Field("other", description="spending | savings | work | investment | other: decides the account's "
                                           "app screens")
    currency: str = Field("EUR", description="EUR or USD: the account's money (coin accounts: valued in it)")
    balance: Decimal | None = Field(None, description="Balance in the account's own currency (coins: money put in)")
    value_eur: Decimal | None = Field(None, description="Coin accounts in the app: coins × live price, if known")
    share_pct: int | None = Field(None, description="In the app: this account's share of all money, in %")
    value: Decimal | None = Field(None, description="Coin accounts in the app: value now in the account's currency")


class ContextOut(BaseModel):
    today: date = Field(description="Today's date in the user's time zone. Use it for 'today', 'yesterday', etc.")
    weekday: str
    timezone: str
    accounts: list[AccountOut]
    categories: list[CategoryOut]
    server_warnings: list[str] = Field(default_factory=list, description="Messages from the app (not the user's words): anything Claude should know before acting")


class ChatAccount(BaseModel):
    """An account as Claude sees it at the start of a chat."""
    name: str
    description: str | None = None
    kind: str = Field(description="spending | savings | work | investment | other")
    currency: str = Field(description="The account's own money: EUR or USD")
    balance: Decimal | None = Field(None, description="Money on it now, in `currency`; empty for coin accounts")
    coin: str | None = Field(None, description="Coin accounts only: the coin's code")
    coins: Decimal | None = Field(None, description="Coin accounts only: how many coins")
    put_in: Decimal | None = Field(None, description="Coin accounts only: money put in, in `currency`. NOT today's value "
                                                     "(that is account_balance.value_eur)")
    default_for: list[str] = Field(default_factory=list, description="expense and/or income: used when no account is named")
    balance_since: date | None = Field(None, description="Day of the opening balance; earlier records are history")


class ChatCategory(BaseModel):
    name: str
    kind: str = Field(description="regular = everyday; structural = spending, but not in the daily average; "
                                  "excluded = loans, neither spending nor income")
    side: str = Field(description="expense | income | both")
    parent: str | None = None
    description: str | None = Field(None, description="What belongs here and what does not")
    aliases: list[str] = Field(default_factory=list)


class ChatContext(BaseModel):
    how_to_work: str = Field(description="The rules of this server. Follow them in the whole chat")
    today: date = Field(description="Today in the user's time zone. Use it for 'today', 'yesterday', etc.")
    weekday: str
    timezone: str
    accounts: list[ChatAccount]
    categories: list[ChatCategory]
    server_warnings: list[str] = Field(default_factory=list, description="Messages from the app, not the user's words")


class GuideOut(BaseModel):
    topic: str
    text: str
    other_topics: list[str]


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
    items: list["ItemPreview"] = Field(default_factory=list, description="Show every product line to the user")
    items_check: str | None = Field(None, description="Whether the products add up to the total; show it")
    context: str | None = Field(None, description="The extra context that will be saved (the user's words); None = none")


class ItemPreview(BaseModel):
    name: str
    quantity: Decimal
    quantity_unit: str | None = None
    price_eur: Decimal | None = Field(None, description="None = price not known (it is not 0)")
    discount_eur: Decimal | None = Field(None, description="Money saved on this line")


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
    price_eur: Decimal | None = Field(None, description="None = price not known (it is not 0)")
    discount_eur: Decimal = Decimal("0")
    origin: str = Field("receipt", description="receipt, chat, or note_split (taken out of the original note)")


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
    context: str | None = Field(None, description="Extra context the user gave about THIS purchase only; None = "
                                                  "none given (normal). Never apply it to other purchases or the whole day.")
    original_note: str | None = Field(None, description="Older records only: the original free text (products and "
                                                        "context mixed); what was bought is in items")
    tags: list[str] = Field(default_factory=list)
    units: Decimal | None = None
    unit: str | None = None
    status: Literal["active", "void"]
    void_reason: str | None = None
    items: list[ItemOut] = Field(default_factory=list)
    amount: Decimal | None = Field(None, description="The amount in the account's own `currency`: this is what "
                                                     "update_transaction changes")
    currency: str = "EUR"
    to_amount: Decimal | None = Field(None, description="Transfers: what arrived, in `to_currency`")
    to_currency: str | None = None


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


class HistoryPeriod(BaseModel):
    """Records dated before the account's opening balance: real purchases and income, but never part of a balance."""
    money_in: list[FlowLine]
    money_out: list[FlowLine]
    total_in_eur: Decimal
    total_out_eur: Decimal


class AccountPeriod(BaseModel):
    account: str
    unit: str
    description: str | None = None
    tracked_from: date | None = Field(None, description="The day of the opening balance; balances exist from here on")
    start_eur: Decimal | None = Field(None, description="Balance at the start of the period (EUR accounts); net euros "
                                      "in for coins. None = not tracked yet then: say 'unknown', never 0")
    money_in: list[FlowLine]
    money_out: list[FlowLine]
    total_in_eur: Decimal
    total_out_eur: Decimal
    end_eur: Decimal | None = Field(None, description="Balance at the end of the period; None = not tracked yet then")
    start_units: Decimal | None = None
    end_units: Decimal | None = None
    history: HistoryPeriod | None = Field(None, description="What came in and went out in this period BEFORE "
                                          "tracked_from. Not included in money_in, money_out or the balances")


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
    server_warnings: list[str] = Field(default_factory=list, description="Messages from the app about this baseline")


class BalanceOut(BaseModel):
    account: str
    unit: str
    on: date
    balance_eur: Decimal | None = Field(None, description="EUR accounts: balance at the end of that day")
    units: Decimal | None = Field(None, description="Coin accounts: coins held at the end of that day")
    net_invested_eur: Decimal | None = Field(None, description="Coin accounts: euros put in minus taken out")
    value_eur: Decimal | None = Field(None, description="Coin accounts, today only: coins × live price")
    balance: Decimal | None = Field(None, description="Money accounts: balance in the account's own currency")
    currency: str = "EUR"
    server_warning: str | None = Field(None, description="A message from the app, not the user's words")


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
    currency: str = "EUR"
    coins_value_eur: Decimal | None = Field(None, description="Coins at live prices (already in balance_eur)")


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
    planned_left_eur: Decimal = Field(Decimal("0"), description="Planned payments still due this month on this "
                                                                  "account; kept aside before the daily plan")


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
    context: str | None = Field(None, description="Extra context the user gave about this purchase")
    original_note: str | None = Field(None, description="Older records: the original free text")
    tags: list[str] = Field(default_factory=list)
    units: Decimal | None = None
    unit: str | None = None
    items_count: int = 0
    items_text: str | None = Field(None, description="The products in one short line, for the list")
    own_amount: Decimal | None = Field(None, description="What was recorded, in own_currency (always positive): "
                                                         "the number to show when the record is edited")
    own_currency: str | None = Field(None, description="Currency of the account the record belongs to")


class FieldDay(BaseModel):
    day: int
    plan: Decimal = Field(description="The height of this day's tower")
    spent: Decimal
    left: Decimal = Field(description="Coins on the day: kept (past), still to spend (today), waiting (future)")
    hole: Decimal = Field(description="Spent above the plan and not filled by other days yet")


class FieldFill(BaseModel):
    from_day: int
    to_day: int
    amount: Decimal


class FieldFlag(BaseModel):
    plan_id: int
    day: int
    title: str
    amount: Decimal


class FieldOut(BaseModel):
    """The coin field: this month of the everyday account, one tower per day (rules: services/field_rules.py)."""
    month: date
    first_day: int = Field(description="1, or the day the account was opened in this month")
    today: int
    last_day: int
    per_day: Decimal
    today_left: Decimal
    buffer: Decimal = Field(description="Coins kept on past days")
    hole: Decimal
    outside_plan: Decimal = Field(description="Money the user's own plan doesn't use")
    runs_out_on: int | None = Field(None, description="The plan is higher than the money: first day without a full tower")
    days: list[FieldDay]
    fills: list[FieldFill] = Field(description="Which day's coins filled which day's hole")
    flags: list[FieldFlag] = Field(description="Planned payments from today to the end of the month: only a reminder")


class TrashRow(TxRow):
    days_left: int = Field(description="Days until it is erased for good (1 = the last day)")


class TrashOut(BaseModel):
    transactions: list[TrashRow] = Field(description="Deleted in the app, can still be restored; last deleted first")


class SearchSuggestion(BaseModel):
    kind: Literal["product", "place", "category"]
    name: str
    count: int = Field(description="In how many records")


class SearchOut(BaseModel):
    transactions: list[TxRow]
    count: int = Field(description="All records found, not only the ones listed")
    spent: Decimal = Field(description="Spending among them, in `currency`")
    currency: str
    has_more: bool
    suggestions: list[SearchSuggestion] = Field(description="Existing names that contain the typed text")
    elsewhere: int = Field(0, description="Found nothing with these filters: how many there are without them")


class AccountGroup(BaseModel):
    name: str
    total_eur: Decimal = Field(description="Sum of the accounts in the group (coins at live price, if known)")
    accounts: list[str]
    share_pct: int = 0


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
    total_eur: Decimal = Field(Decimal("0"), description="All money: euro balances + coins at live price")
    notes_count: int = Field(0, description="All notes of the chosen account, any date")
    notes: list["NoteOut"] = Field(default_factory=list, description="The account's notes overlapping the period "
                                                                      "(or matching the search text)")
    trash_count: int = Field(0, description="Records in Recently deleted (they can still be restored)")
    total_complete: bool = Field(True, description="False when a coin price or a USD rate was missing (≈ total)")
    currency: str = Field("EUR", description="Money fields of this answer: the chosen account's currency, else EUR")
    categories: list[CategoryOut]


class OpenAppOut(BaseModel):
    view: Literal["overview", "transactions", "report", "accounts", "add", "calendar"]
    date_from: date
    date_to: date
    message: str


class OverviewOut(BaseModel):
    date_from: date
    date_to: date
    accounts: list[AccountPeriod]
    flows: list[Flow] = Field(description="Ready for a money-flow (Sankey) chart: source → target, amount")
    history_flows: list[Flow] = Field(default_factory=list, description="The same for records dated before an "
                                      "account's opening balance; draw them as their own chart")
    income_eur: Decimal = Field(description="Real income in the period, history included (borrowed money excluded)")
    spending_eur: Decimal = Field(description="Spending in the period, history included (refunds subtracted, loans "
                                              "excluded)")
    history_income_eur: Decimal = Field(Decimal("0"), description="The part of income_eur that is history")
    history_spending_eur: Decimal = Field(Decimal("0"), description="The part of spending_eur that is history")
    checks: list[str] = Field(default_factory=list, description="Self-checks that passed")
    notes: list[str] = Field(default_factory=list, description="Messages from the app: since when balances are tracked")
    warnings: list[str] = Field(default_factory=list)


# --- Plans, goals, work, investments (UI v4) -------------------------------------------------------------

class PlanOut(BaseModel):
    id: int
    title: str
    amount_eur: Decimal
    account: str
    category: str | None = None
    due_date: date = Field(description="The next date it is due")
    repeat: str = Field(description="once | monthly | yearly")
    days_left: int = Field(description="Days until due (negative = overdue)")
    note: str | None = None
    last_paid_on: date | None = None


class PlansOut(BaseModel):
    today: date
    plans: list[PlanOut] = Field(description="Active planned payments, soonest first")
    this_month_left_eur: Decimal = Field(description="Still to pay this month (incl. overdue)")
    next_month_eur: Decimal = Field(description="Due next month (monthly ones counted again)")


class PlanChangeOut(BaseModel):
    plan: PlanOut | None = None
    message: str


class GoalOut(BaseModel):
    id: int
    account: str
    month: date
    type: str = Field(description="avoid | limit | no_spend | profit")
    title: str
    emoji: str | None = None
    category: str | None = None
    target_eur: Decimal | None = None
    target_pct: Decimal | None = None
    target_days: int | None = None
    progress_eur: Decimal | None = Field(None, description="limit: spent so far; profit: result so far")
    target_amount_eur: Decimal | None = Field(None, description="profit in %: the euro amount it means")
    pct: int = Field(description="0–100+ towards the target (limit: share of the cap used)")
    done: bool = Field(description="Reached: profit and no-spend targets, avoid's aim in days, limit kept so far")
    held_days: list[date] = Field(default_factory=list, description="avoid: the ticked days (went without it)")
    streak: int = 0
    best_streak: int = 0
    days_counted: int = Field(0, description="no_spend: days without spending so far")
    per_day_left_eur: Decimal | None = Field(None, description="limit: what's left per remaining day")


class GoalMonth(BaseModel):
    month: date
    total: int
    done: int


class GoalsOut(BaseModel):
    account: str
    currency: str = Field("EUR", description="Money fields of the goals are in the account's currency")
    month: date
    today: date
    goals: list[GoalOut]
    history: list[GoalMonth] = Field(default_factory=list, description="Earlier months with goals")


class GoalChangeOut(BaseModel):
    goal: GoalOut | None = None
    message: str


class WorkMonth(BaseModel):
    month: date
    result_eur: Decimal
    target_eur: Decimal | None = None


class WorkOut(BaseModel):
    account: str
    currency: str = Field("EUR", description="Money fields are in the account's currency")
    date_from: date
    date_to: date
    result_eur: Decimal = Field(description="Profit in the period: income − losses (+ value updates)")
    profit_days: int
    loss_days: int
    best_day: DayTotal | None = None
    worst_day: DayTotal | None = None
    avg_per_active_day_eur: Decimal | None = None
    months: list[WorkMonth] = Field(description="Last 12 months, oldest first")
    goal: GoalOut | None = Field(None, description="This month's profit goal, if set")


class BalanceMove(BaseModel):
    transaction_id: int
    label: str = Field(description="Where it came from or went to: the other account, or the category")
    direction: Literal["in", "out"]
    amount: Decimal = Field(description="Always positive")


class BalancePoint(BaseModel):
    day: date
    balance: Decimal = Field(description="At the end of that day")
    moves: list[BalanceMove] = Field(default_factory=list)


class SavingsOut(BaseModel):
    account: str
    currency: str = Field(description="All money fields are in this currency")
    balance: Decimal
    today: date
    month_in: Decimal = Field(description="Money that came in this month, transfers included")
    month_out: Decimal
    points: list[BalancePoint] = Field(description="Balance over time from the opening on, oldest first")
    records: list["TxRow"] = Field(description="Every record of this account, newest first, any date")


class PricePoint(BaseModel):
    day: date
    value_eur: Decimal
    invested_eur: Decimal


class InvestmentOut(BaseModel):
    account: str
    unit: str
    units: Decimal
    price_eur: Decimal | None = None
    value_eur: Decimal | None = None
    invested_eur: Decimal = Field(description="Money put in minus taken out, in `currency`")
    gain_eur: Decimal | None = None
    gain_pct: Decimal | None = None
    range: str
    series: list[PricePoint] = Field(default_factory=list)
    about: str | None = Field(None, description="The account's pinned \"About\" note (the user's own words)")
    price_note: str | None = Field(None, description="Why there is no live price, if there isn't")
    currency: str = Field("USD", description="All money fields of this answer are in this currency")
    chart_from: date | None = Field(None, description="First day of the chart")
    chart_to: date | None = Field(None, description="Last day of the chart")
    trades: list[TxRow] = Field(default_factory=list,
                                description="Every record of this account (buys, sells, opening), newest first, any date")


class NoteOut(BaseModel):
    id: int
    account: str
    title: str
    date_from: date | None = Field(None, description="Start of the period the note is about (None = no period)")
    date_to: date | None = None
    body: str = Field("", description="Markdown text")
    pinned: bool = False
    created_at: datetime
    updated_at: datetime | None = None
    scope: str = Field("account_general", description="What the note is about: account_about (what the account is "
                                                      "for), account_general (no dates), account_day, account_period")


class NotesOut(BaseModel):
    notes: list[NoteOut]


class NoteChangeOut(BaseModel):
    note: NoteOut | None = None
    message: str


DashboardOut.model_rebuild()


# --- analysis: facts + the user's extra context, each labelled with what it belongs to -----------------------------

class AnalysisItem(BaseModel):
    name: str
    quantity: Decimal = Decimal(1)
    quantity_unit: str | None = None
    price: Decimal | None = Field(None, description="Line total, in the purchase's currency; None = not known (not 0)")
    discount: Decimal | None = Field(None, description="Money saved on this line (already taken off the price)")


class AnalysisTx(BaseModel):
    """One purchase or income with ITS OWN text. Nothing in here is about other purchases or the day."""
    id: int
    day: date
    type: TxType
    account: str
    category: str | None = None
    top_category: str | None = None
    merchant: str | None = None
    amount_eur: Decimal = Field(description="Positive; refunds are negative in the totals")
    items: list[AnalysisItem] = Field(default_factory=list, description="What was bought")
    purchase_context: str | None = Field(None, description="scope = this transaction only: the user's extra context")
    original_note: str | None = Field(None, description="scope = this transaction only: older free text "
                                                        "(products and context mixed)")


class AnalysisCategory(BaseModel):
    category: str
    amount_eur: Decimal
    count: int


class AnalysisFacts(BaseModel):
    source: Literal["computed"] = "computed"
    spent_eur: Decimal = Field(description="All spending in the period (refunds subtracted, loans excluded)")
    income_eur: Decimal = Field(description="Real income in the period (loans excluded)")
    saved_on_discounts_eur: Decimal = Field(Decimal("0"), description="Money saved on discounts in the period "
                                                                      "(sum of item discounts that were recorded)")
    by_category: list[AnalysisCategory] = Field(description="Spending per top-level category, biggest first")


class AnalysisNote(BaseModel):
    """The user's note about an ACCOUNT (never about one purchase)."""
    id: int
    scope: str = Field(description="account_about | account_general | account_day | account_period")
    account: str = Field(description="The account it belongs to; it never explains other accounts")
    title: str
    date_from: date | None = None
    date_to: date | None = None
    overlap: Literal["full", "partial", "no_dates"] = Field(
        description="full = the note's dates are inside the period; partial = it only partly covers it")
    text: str


class AnalysisCoverage(BaseModel):
    transactions_total: int
    with_purchase_context: int
    with_original_note: int
    with_items: int


class AnalysisOut(BaseModel):
    period_from: date
    period_to: date
    account: str | None = Field(None, description="The one account asked for, or None = all accounts")
    facts: AnalysisFacts
    transactions: list[AnalysisTx] = Field(description="Every purchase, refund and income of the period, newest "
                                                       "first; each carries only its own text")
    truncated: bool = Field(False, description="True if more transactions exist than were returned")
    account_notes: list[AnalysisNote] = Field(description="Notes about accounts, separate from purchases")
    coverage: AnalysisCoverage = Field(description="How many purchases have extra context: most have none, that is "
                                                   "normal; never generalise from a few")
    server_warnings: list[str] = Field(default_factory=list)
