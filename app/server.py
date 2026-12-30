"""The MCP server: registers tools, adds /health and the token check, starts HTTP.

Tools here are thin: read input → call a service → return a typed answer.
Run locally:  uv run --env-file .env python -m app.server
"""

import base64
import functools
import json
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pathlib import Path

from mcp.server import MCPServer
from mcp.server.apps import Apps
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp

from app import db
from app.auth import BearerAuthMiddleware
from app.config import Settings, load_settings
from app.errors import UserError
from app import guide as guide_text
from app.instructions import SERVER_INSTRUCTIONS
from app.models import (AccountChangeOut, AddAccountOut, BalanceOut, CategoryChangeOut, DashboardOut,
                        FindOut, ForecastOut, MergeOut, OpenAppOut, OverviewOut, PreviewOut, QueryOut, SaveOut,
                        TransactionIn, TransactionOut, TxType, UpdateOut, VoidOut)
from app.models import AnalysisOut, ChatContext, GuideOut, NoteChangeOut, NotesOut
from app.models import GoalChangeOut, GoalsOut, InvestmentOut, PlanChangeOut, PlansOut, SavingsOut, SearchOut, TrashOut, WorkOut
from app.month_map import tools as month_map
from app.services import accounts as accounts_service
from app.services import analysis as analysis_service
from app.services import autoplan as autoplan_service
from app.services import coins as coins_service
from app.services import goals as goals_service
from app.services import notes as notes_service
from app.services import plans as plans_service
from app.services import savings as savings_service
from app.services import search as search_service
from app.services import categories as categories_service
from app.services import dashboard as dashboard_service
from app.services import forecast as forecast_service
from app.services import overview as overview_service
from app.services import query as query_service
from app.services import context as context_service
from app.services import transactions as tx_service
from app.services import trash as trash_service

log = logging.getLogger("finance_agent")

_settings: Settings | None = None


def settings() -> Settings:
    """Loaded once, on first use (in tests: from the test's environment)."""
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def logged_tool(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wraps a tool: logs name, duration and result code (never inputs or outputs, they're private),
    turns UserError into a helpful message for Claude, and hides internal details behind a reference id."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start = time.perf_counter()
        ref = uuid.uuid4().hex[:8]
        outcome = "ok"
        try:
            return fn(*args, **kwargs)
        except UserError as e:
            outcome = e.code
            raise ToolError(e.for_model()) from e
        except Exception as e:
            outcome = "internal_error"
            log.exception("tool=%s ref=%s internal error", fn.__name__, ref)
            raise ToolError(f"internal error (ref {ref}). Tell the user something went wrong; "
                            "do not retry more than once.") from e
        finally:
            ms = (time.perf_counter() - start) * 1000
            log.info("tool=%s ms=%.0f result=%s ref=%s", fn.__name__, ms, outcome, ref)

    return wrapper


def _now() -> datetime:
    return datetime.now(settings().timezone)


PURGE_EVERY_SECONDS = 3600
_last_purge: float | None = None


def _empty_old_trash() -> None:
    """At most once an hour: erase what the user deleted in the app more than 7 days ago. Housekeeping in its own
    transaction: if it fails, the user's request still works and the next hour tries again."""
    global _last_purge
    if _last_purge is not None and time.monotonic() - _last_purge < PURGE_EVERY_SECONDS:
        return
    _last_purge = time.monotonic()
    try:
        with db.tx() as conn:
            erased = trash_service.purge(conn)
        if erased:
            log.info("trash: %d erased", erased)
    except Exception:
        log.exception("trash: purge failed")


def _record_due_plans() -> None:
    """Planned payments whose day has come become expenses, before anything is shown or added (so a purchase the user
    adds by hand meets the usual duplicate warning). In its own transaction: a failure never blocks the user."""
    try:
        with db.tx() as conn:
            new_ids = autoplan_service.record_due(conn, settings().timezone, _now())
        if new_ids:
            log.info("plans: %d recorded", len(new_ids))
    except Exception:
        log.exception("plans: recording failed")


# --- The in-chat app (MCP Apps) --------------------------------------------------------------------------
# A tool can carry a link to a small web page (a `ui://` resource). Claude shows that page inside the chat;
# the page then calls our tools through Claude (same connection, same token), never the internet directly.
# open_app is for Claude ("show me my money"); app_dashboard is visible only to the page itself.

APP_URI = "ui://finance-agent/app.html"
UI_DIR = Path(__file__).parent / "ui"


def _with_logos(html: str) -> str:
    """Puts the shop logos (app/ui/logos/*.png) into the page as data: URLs: Claude's frame can't load files
    from anywhere else. The page decides by category or place name which logo to show (see LOGO_RULES)."""
    logos = {f.stem: "data:image/png;base64," + base64.b64encode(f.read_bytes()).decode()
             for f in sorted((UI_DIR / "logos").glob("*.png"))}
    return html.replace("/*LOGOS*/{}", json.dumps(logos))


APP_HTML = month_map.into_page(_with_logos((UI_DIR / "app.html").read_text(encoding="utf-8")))
apps = Apps()
apps.add_html_resource(APP_URI, APP_HTML, name="Finance Agent app", title="Finance Agent",
                       description="Transactions, report and accounts, with forms to add and fix records",
                       prefers_border=False)


@apps.tool(resource_uri=APP_URI, meta={"ui/resourceUri": APP_URI},   # flat key: for older hosts
           annotations=ToolAnnotations(title="Open the money app", read_only_hint=True))
@logged_tool
def open_app(view: Literal["overview", "transactions", "report", "accounts", "add", "calendar"] = "overview",
             date_from: str | None = None, date_to: str | None = None) -> OpenAppOut:
    """Open the Finance Agent app inside the chat. It starts on "All accounts": the total and every account with
    its share; the user taps an account to open its own screens. Use it when the user wants to see or browse
    their money, or to enter something by hand.
    view: overview (default), transactions or report (opens the main everyday account on its list or its
    report), accounts (the accounts list), add (the form to add a record), calendar (spending per day).
    dates (YYYY-MM-DD) pick the period of the list and report (default: this month)."""
    today = _now().date()
    start, end = dashboard_service.period(date_from, date_to, today)
    first = {"overview": 'the "All accounts" screen (the total and every account with its share)',
             "transactions": "the main everyday account, its list of records",
             "report": "the main everyday account, its report",
             "accounts": "the list of accounts", "add": "the form to add a record",
             "calendar": "the calendar of spending per day"}[view]
    return OpenAppOut(view=view, date_from=start, date_to=end, message=(
        f"The app is open in the chat on {first}. From there the user opens any account by tapping it. Main "
        "account: Home (the map of the month and the records by day), Plans, Goals, Insights. Savings: one screen with the balance over time and "
        "every record. Other accounts: Home, Insights. "
        "Work account: profit and its goals. Coin accounts: value at today's price, gain against what was "
        "put in, a chart (all time or custom dates) and every purchase. Every account also has Notes. "
        "You don't see what the user does or looks at in the app; ask them, and before talking about numbers "
        "read them with get_context, find_transactions, account_balance or accounts_overview. What they save "
        "there goes through the same checks (preview, then their own Save tap) and is in the database at once."))


@apps.tool(resource_uri=APP_URI, visibility=["app"],
           annotations=ToolAnnotations(title="App screen data", read_only_hint=True))
@logged_tool
def app_dashboard(date_from: str | None = None, date_to: str | None = None,
                  account: str | None = None, limit: int = dashboard_service.DEFAULT_LIMIT,
                  text: str | None = None, category: str | None = None) -> DashboardOut:
    """Data for the app screen (called by the app page, not by Claude): balance, safe to spend, totals with
    last month's for comparison, chart series, category groups, list rows, quick-add categories, accounts
    and categories for one period and optional account. text / category narrow only the list (search)."""
    _empty_old_trash()
    _record_due_plans()
    with db.tx() as conn:
        return dashboard_service.dashboard(conn, settings().timezone, _now(), date_from, date_to, account, limit,
                                           text, category)


@apps.tool(resource_uri=APP_URI, visibility=["app"],
           annotations=ToolAnnotations(title="App record detail", read_only_hint=True))
@logged_tool
def app_transaction(transaction_id: int) -> TransactionOut:
    """One record with its receipt items, for the app's detail sheet (called by the app page only)."""
    with db.tx() as conn:
        found = tx_service.load_transactions(conn, [transaction_id])
    if not found:
        raise UserError("not_found", f"There is no transaction #{transaction_id}.")
    return found[0]


@apps.tool(resource_uri=APP_URI, visibility=["app"],
           annotations=ToolAnnotations(title="App delete", destructive_hint=True))
@logged_tool
def app_delete(transaction_id: int, confirm_opening: bool = False) -> VoidOut:
    """The app's own Delete button (called by the app page only): the record stops counting and goes to Recently
    deleted, where the user can restore it for 7 days (void_transaction with undo=true); then it is erased."""
    with db.tx() as conn:
        return tx_service.void_transaction(conn, transaction_id, "deleted in the app",
                                           confirm_opening=confirm_opening, trash=True)


@apps.tool(resource_uri=APP_URI, visibility=["app"],
           annotations=ToolAnnotations(title="App recently deleted", read_only_hint=True))
@logged_tool
def app_trash() -> TrashOut:
    """Records the user deleted in the app and can still restore, with the days left (called by the app page only)."""
    with db.tx() as conn:
        return trash_service.list_trash(conn)


@apps.tool(resource_uri=APP_URI, visibility=["app"],
           annotations=ToolAnnotations(title="App work numbers", read_only_hint=True))
@logged_tool
def app_work(account: str, date_from: str | None = None, date_to: str | None = None) -> WorkOut:
    """The work account's numbers for the app: profit in the period, good and bad days, last 12 months."""
    today = _now().date()
    start, end = dashboard_service.period(date_from, date_to, today)
    with db.tx() as conn:
        return goals_service.work(conn, settings().timezone, _now(), account, start, end)


@apps.tool(resource_uri=APP_URI, visibility=["app"],
           annotations=ToolAnnotations(title="App investment", read_only_hint=True))
@logged_tool
def app_investment(account: str, range: Literal["1m", "3m", "1y", "all", "custom"] = "all",
                   date_from: str | None = None, date_to: str | None = None) -> InvestmentOut:
    """A coin account for the app: coins, live price, value, gain, every purchase and sale, value over time and
    its notes. range: 1m / 3m / 1y back from today, all = from the first purchase, custom = date_from–date_to."""
    with db.tx() as conn:
        return coins_service.investment(conn, settings().timezone, _now(), account, range, date_from, date_to)


@apps.tool(resource_uri=APP_URI, visibility=["app"],
           annotations=ToolAnnotations(title="App savings", read_only_hint=True))
@logged_tool
def app_savings(account: str) -> SavingsOut:
    """A savings account for the app: its balance over time with the records behind each change,
    what came in and went out this month, and every record."""
    with db.tx() as conn:
        return savings_service.savings(conn, settings().timezone, _now(), account)


@apps.tool(resource_uri=APP_URI, visibility=["app"],
           annotations=ToolAnnotations(title="App search", read_only_hint=True))
@logged_tool
def app_search(text: str | None = None, account: str | None = None, date_from: str | None = None,
               date_to: str | None = None, category: str | None = None,
               type: Literal["expense", "income", "transfer", "refund"] | None = None, limit: int = 60) -> SearchOut:
    """The app's search: all records (newest first) narrowed by text or amount, account, period, category or type, with
    suggestions of existing products, places and categories while the user types."""
    with db.tx() as conn:
        return search_service.search(conn, settings().timezone, _now(), text, account, date_from, date_to, category,
                                     type, limit)


mcp = MCPServer(name="finance-agent", instructions=SERVER_INSTRUCTIONS, extensions=[apps])
month_map.register(mcp, logged_tool, settings, _now, before=_record_due_plans)


@mcp.tool(annotations=ToolAnnotations(title="Get context", read_only_hint=True))
@logged_tool
def get_context() -> ChatContext:
    """Call this first in every chat about money. Returns how_to_work (this server's rules: follow them), today's date
    in the user's time zone, the accounts (what each is for, balance, defaults) and the categories (what belongs
    where)."""
    _empty_old_trash()
    _record_due_plans()
    with db.tx() as conn:
        return context_service.get_context(conn, settings().timezone)


@mcp.tool(annotations=ToolAnnotations(title="Handbook", read_only_hint=True))
@logged_tool
def app_guide(topic: Literal["recording", "transfers_and_loans", "dollars_and_coins", "work_and_value", "what_counts", "fixing",
                             "analysis", "money_left", "plans_goals_notes", "database", "about"]) -> GuideOut:
    """The handbook of this money tracker, with worked examples. Read a topic BEFORE you record or explain something
    you are not sure about: recording (purchases, products, receipts, refunds), transfers_and_loans (own accounts, lending,
    borrowing, shared bills), dollars_and_coins, work_and_value (profit, loss, "my account is worth X"), what_counts (what is in spent,
    received, borrowed and on the month map, why two numbers differ), fixing (corrections,
    products, bank mismatch, categories, rules), analysis (questions, history, reviews), money_left (can I afford it),
    plans_goals_notes, database (views and traps for run_query), about (how the app is built, what is possible, what needs
    a yes, what is impossible)."""
    return GuideOut(topic=topic, text=guide_text.guide(topic), other_topics=[t for t in guide_text.TOPICS if t != topic])


@mcp.tool(annotations=ToolAnnotations(title="Add account"))
@logged_tool
def add_account(
    name: str,
    description: str | None = None,
    unit: str = "EUR",
    opening_amount_eur: Decimal | None = None,
    opening_units: Decimal | None = None,
    opening_date: str | None = None,
    opening_time: str | None = None,
    default_for: Literal["expense", "income", "both"] | None = None,
    price_ref: str | None = None,
    kind: Literal["spending", "savings", "work", "investment", "other"] | None = None,
    currency: Literal["EUR", "USD"] | None = None,
) -> AddAccountOut:
    """Create an account (day-one setup or later). description = one line on what it's for (Claude reads it
    every chat). unit = EUR, or a coin code like BTC for a coin account. The opening balance is recorded at
    this moment unless opening_date/opening_time are given; for a coin account give opening_units (coins)
    and opening_amount_eur (what was paid, may be 0). default_for marks the default account for daily
    expenses, income or both. kind = spending (everyday card), savings, work (where income comes from),
    investment (coins) or other; it picks the app screens (default: investment for coins, spending for the
    daily-expense account, else other). currency = EUR or USD (a dollar account: unit=USD or currency=USD; a coin
    account is valued in USD by default); opening_amount_eur is then IN THAT CURRENCY. Confirm the details
    with the user before calling."""
    with db.tx() as conn:
        return accounts_service.add_account(
            conn, name=name, description=description, unit=unit, opening_amount_eur=opening_amount_eur,
            opening_units=opening_units, opening_date=opening_date, opening_time=opening_time,
            default_for=default_for, price_ref=price_ref, tz=settings().timezone, now=_now(), kind=kind,
            currency=currency)


@mcp.tool(annotations=ToolAnnotations(title="Preview transactions"))
@logged_tool
def preview_transactions(transactions: list[TransactionIn], replaces_draft_id: str | None = None) -> PreviewOut:
    """Check one or more money events and prepare them for saving. Saves NOTHING except a draft.
    Returns status needs_info with exact questions (ask them, then preview again), or status ready with a
    draft_id, one summary line per transaction and warnings: show all of them to the user and ask for a
    clear yes. Products go in items (one per product; price only if known, never guessed), the user's
    extra context about the purchase in context (their words, only if they gave some). Types: expense, income, refund,
    transfer (account → to_account), opening, revaluation
    (give new_value_eur). Dates as YYYY-MM-DD (+ optional HH:MM) in the user's time zone; omit for now.
    If the user corrects something, preview again with replaces_draft_id."""
    _record_due_plans()
    with db.tx() as conn:
        return tx_service.preview_transactions(conn, transactions, settings().timezone, _now(), replaces_draft_id)


@mcp.tool(annotations=ToolAnnotations(title="Save draft", idempotent_hint=True))
@logged_tool
def save_draft(draft_id: str) -> SaveOut:
    """Save a previewed draft — only after the user clearly said yes to its summary. Safe to repeat:
    a second call returns status already_saved with the same transaction ids (nothing is saved twice).
    Drafts expire after 30 minutes."""
    with db.tx() as conn:
        return tx_service.save_draft(conn, draft_id)


@mcp.tool(annotations=ToolAnnotations(title="Find transactions", read_only_hint=True))
@logged_tool
def find_transactions(
    text: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    account: str | None = None,
    category: str | None = None,
    type: TxType | None = None,
    include_void: bool = False,
    limit: int = 20,
) -> FindOut:
    """Look up recorded transactions (newest first) to answer "what did I buy yesterday?" or to find the id
    of one to fix or void. text searches merchant, context, original note and products. A parent category also finds its
    children. Dates as YYYY-MM-DD. Names must match exactly or by alias."""
    with db.tx() as conn:
        return tx_service.find_transactions(conn, text=text, date_from=date_from, date_to=date_to,
                                            account=account, category=category, type=type,
                                            include_void=include_void, limit=limit)


@mcp.tool(annotations=ToolAnnotations(title="Void or restore a transaction", destructive_hint=True))
@logged_tool
def void_transaction(transaction_id: int, reason: str = "", undo: bool = False,
                     confirm_opening: bool = False) -> VoidOut:
    """Cancel a transaction (it is kept, marked void, and no longer counts), or restore it with undo=true.
    This never erases anything; every void and undo is recorded in the history. Confirm with the user first
    (use find_transactions to show which one). Voiding an opening balance needs confirm_opening=true."""
    with db.tx() as conn:
        return tx_service.void_transaction(conn, transaction_id, reason, undo, confirm_opening)


@mcp.tool(annotations=ToolAnnotations(title="Fix a transaction", destructive_hint=True))
@logged_tool
def update_transaction(
    transaction_id: int,
    amount_eur: Decimal | None = None,
    category: str | None = None,
    account: str | None = None,
    to_account: str | None = None,
    date: str | None = None,
    time: str | None = None,
    merchant: str | None = None,
    context: str | None = None,
    tags: list[str] | None = None,
    units: Decimal | None = None,
) -> UpdateOut:
    """Fix fields of a recorded transaction ("it was 2.80, not 2.40", wrong category/account/date, add the
    context). amount_eur = the new amount IN THE ACCOUNT'S OWN CURRENCY (dollars on a dollar account). Products can't be
    changed here (app_guide "fixing"). context = extra context the user gave about THIS purchase. Give only the fields that change; an empty
    string clears merchant or context, and the category of a transfer; tags replaces the list. The original_note of older records can't change.
    Names must match exactly or by alias. Old and new values are kept in the history. To change the type,
    void and record again. Show the user what will change and get a yes before calling."""
    with db.tx() as conn:
        return tx_service.update_transaction(
            conn, transaction_id, settings().timezone, _now(), amount_eur=amount_eur, category=category,
            account=account, to_account=to_account, date=date, time=time, merchant=merchant, context=context,
            tags=tags, units=units)


@mcp.tool(annotations=ToolAnnotations(title="Add category"))
@logged_tool
def add_category(name: str, kind: Literal["regular", "structural", "excluded"] | None = None,
                 parent: str | None = None, description: str | None = None,
                 aliases: list[str] | None = None, icon: str | None = None,
                 side: Literal["expense", "income", "both"] | None = None) -> CategoryChangeOut:
    """Create a category. side: expense (default), income or both. kind (default: the parent's, else regular): regular =
    everyday spending (in the forecast); structural = counts as
    spending but not as one day's (only rent and other fixed costs); excluded = neither spending nor income (loans).
    parent = an existing top-level category (two levels at most). description = one line on what belongs
    here (helps choose categories later). aliases = other words for it (e.g. 'AH'). icon = one emoji (or
    'logo:ah' / 'logo:jumbo') shown in the app; leave it out to let the app pick one. Confirm with the user first."""
    with db.tx() as conn:
        return categories_service.add_category(conn, name, kind, parent, description, aliases, icon, side)


@mcp.tool(annotations=ToolAnnotations(title="Change category"))
@logged_tool
def update_category(
    name: str,
    new_name: str | None = None,
    kind: Literal["regular", "structural", "excluded"] | None = None,
    parent: str | None = None,
    remove_parent: bool = False,
    description: str | None = None,
    add_aliases: list[str] | None = None,
    remove_aliases: list[str] | None = None,
    archived: bool | None = None,
    icon: str | None = None,
    side: Literal["expense", "income", "both"] | None = None,
) -> CategoryChangeOut:
    """Rename, move under a parent (or remove_parent), change kind or description, add/remove aliases,
    change the icon (one emoji, 'logo:ah', or "" to let the app pick), archive (archived=true; it disappears
    from lists, past records keep it) or restore (archived=false) a category. All history follows a rename
    automatically. Names must match exactly or by alias. Explain the change and get a yes first."""
    with db.tx() as conn:
        return categories_service.update_category(
            conn, name, new_name=new_name, kind=kind, parent=parent, remove_parent=remove_parent,
            description=description, add_aliases=add_aliases, remove_aliases=remove_aliases, archived=archived,
            icon=icon, side=side)


@mcp.tool(annotations=ToolAnnotations(title="Merge categories", destructive_hint=True))
@logged_tool
def merge_categories(source: str, target: str) -> MergeOut:
    """Move every transaction of source into target, archive source and keep its name as an alias of target
    (old words still work). Logged with the moved ids. Use when two categories mean the same thing; explain
    and get a clear yes first."""
    with db.tx() as conn:
        return categories_service.merge_categories(conn, source, target)


@mcp.tool(annotations=ToolAnnotations(title="Change account"))
@logged_tool
def update_account(
    name: str,
    new_name: str | None = None,
    description: str | None = None,
    default_for: Literal["expense", "income", "both", "none"] | None = None,
    archived: bool | None = None,
    price_ref: str | None = None,
    group: str | None = None,
    sort_order: int | None = None,
    daily_plan_eur: Decimal | None = None,
    kind: Literal["spending", "savings", "work", "investment", "other"] | None = None,
    notes: str | None = None,
    currency: Literal["EUR", "USD"] | None = None,
) -> AccountChangeOut:
    """Rename an account, change its description, make it the default for daily expenses/income (or none),
    put it in a group like a folder (group="Investments"; "" takes it out), set its place in the list
    (sort_order), set the user's own "safe to spend per day" plan for the daily-spending account
    (daily_plan_eur; 0 removes it and the app calculates again; Home shows it only when there is no month map), archive it (only when its balance is 0) or
    restore it, change its kind (spending, savings, work, investment, other: picks its app screens), or
    replace its "About" text (the pinned "About" note; light markdown; "" removes it), or change its currency (EUR/USD; only
    while it has nothing but its opening balance).
    The unit can't change. Get a yes first."""
    with db.tx() as conn:
        return accounts_service.update_account(conn, name, new_name=new_name, description=description,
                                               default_for=default_for, archived=archived, price_ref=price_ref,
                                               group=group, sort_order=sort_order, daily_plan_eur=daily_plan_eur,
                                               kind=kind, notes=notes, currency=currency)


@mcp.tool(
    annotations=ToolAnnotations(title="Ask the database (read-only SQL)", read_only_hint=True),
    description="Answer a question about the user's money with ONE read-only PostgreSQL SELECT over the views "
                "below, e.g. totals per category or month, comparisons, receipt item prices, notes and tags. "
                "The database itself blocks any change. Prefer accounts_overview for 'where did my money go' "
                "and find_transactions for listing records.\n\n" + query_service.SCHEMA_CARD,
)
@logged_tool
def run_query(sql: str) -> QueryOut:
    with db.connect("reader") as conn:
        return query_service.run_query(conn, sql)


@mcp.tool(annotations=ToolAnnotations(title="Money roadmap per account", read_only_hint=True))
@logged_tool
def accounts_overview(date_from: str | None = None, date_to: str | None = None,
                      account: str | None = None) -> OverviewOut:
    """'Where did my money go?' For a period (default: this month so far; dates YYYY-MM-DD) and every account
    (or one): start balance, money in by source (income categories, transfers from, refunds, gains), money out
    by destination (categories, transfers to, losses), end balance; real income and spending totals (loans
    excluded); and `flows` ready for a money-flow chart. Tell it as a story following the transfers (e.g. hub →
    spending card → categories). Records dated before an account's opening balance are in its `history` block:
    real spending and income to use like any other, but no balance existed yet (start_eur / end_eur are empty:
    say "not tracked yet", never 0). The numbers are self-checked; if `warnings` mention a failed check, say so
    and don't present the numbers as correct."""
    with db.tx() as conn:
        return overview_service.accounts_overview(conn, settings().timezone, _now(), date_from, date_to, account)


@mcp.tool(annotations=ToolAnnotations(title="Analyse a period", read_only_hint=True))
@logged_tool
def analysis_context(date_from: str | None = None, date_to: str | None = None,
                     account: str | None = None) -> AnalysisOut:
    """Start here for "analyse my spending", patterns, reviews and advice. One answer for a period (default: this
    month so far; YYYY-MM-DD; at most 400 days) and all accounts (or one):
    - facts: totals and spending per category, calculated by code;
    - transactions: EVERY purchase, refund and income, each with its own products, purchase_context (the user's
      extra context about THAT purchase only) and original_note (older free text);
    - account_notes: the user's notes about an ACCOUNT, separate from purchases; scope says what each is about
      (account_about, account_general, account_day, account_period) and overlap whether it covers the whole
      period or only part of it;
    - coverage: how many purchases have extra context. Most have none (normal): analyse all of them; context
      only adds detail to some. Never call a purchase without context unplanned or 'without a reason'.
    Never apply one purchase's context to other purchases or the day; use a dated note only for purchases inside
    its dates on its account. Name the source of any context you use."""
    with db.tx() as conn:
        return analysis_service.analysis_context(conn, settings().timezone, _now(), date_from, date_to, account)


@mcp.tool(annotations=ToolAnnotations(title="Forecast baseline", read_only_hint=True))
@logged_tool
def forecast_month(account: str | None = None, balance_eur: Decimal | None = None) -> ForecastOut:
    """Baseline facts for "will my money last until the end of the month?" for the spending account (default
    expense account unless named): balance (or the one the user gives), spent this month, average REGULAR
    spending per day overall and per category (last 60 days, imported history included), days left
    after today, projected rest-of-month spending and expected end balance, and how many days of data it's
    based on. Planned payments are NOT subtracted: check list_planned_payments. This is only the baseline: adjust it with the user's context, explain, and label your estimates."""
    with db.tx() as conn:
        return forecast_service.forecast_month(conn, settings().timezone, _now(), account, balance_eur)


@mcp.tool(annotations=ToolAnnotations(title="Balance on a date", read_only_hint=True))
@logged_tool
def account_balance(account: str | None = None, date: str | None = None) -> list[BalanceOut]:
    """Balance of one account (exact name) or of all active accounts at the end of a day (YYYY-MM-DD;
    default: now), in its own currency and in euros (balance_eur). Coin accounts: coins held, value_eur = today's value,
    net_invested_eur = money put in, in the account's `currency`."""
    with db.tx() as conn:
        return accounts_service.balances_on(conn, settings().timezone, _now(), account, date)


@mcp.tool(annotations=ToolAnnotations(title="Planned payments", read_only_hint=True))
@logged_tool
def list_planned_payments(account: str | None = None) -> PlansOut:
    """The planned payments still to pay (subscriptions, instalments, planned purchases), soonest first, with
    days left (negative = overdue) and what is still due this month and next month."""
    _record_due_plans()
    with db.tx() as conn:
        return plans_service.list_plans(conn, _now().date(), account)


@mcp.tool(annotations=ToolAnnotations(title="Plan a payment"))
@logged_tool
def save_planned_payment(title: str | None = None, amount_eur: Decimal | None = None, due_date: str | None = None,
                         repeat: Literal["once", "monthly", "yearly"] | None = None, account: str | None = None,
                         category: str | None = None, note: str | None = None, plan_id: int | None = None,
                         remove: bool = False) -> PlanChangeOut:
    """Add a planned payment (title, amount_eur, due_date YYYY-MM-DD; repeat once/monthly/yearly; account
    defaults to the daily-expense account; category = an expense category, required), or change one (plan_id + the
    fields to change), or take it off the list (plan_id + remove=true). On its day it is recorded as an expense by
    itself, so the user doesn't add it again. Show the plan and get a clear yes first."""
    with db.tx() as conn:
        return plans_service.save_plan(conn, _now().date(), plan_id=plan_id, title=title, amount_eur=amount_eur,
                                       due_date=due_date, repeat=repeat, account=account, category=category,
                                       note=note, remove=remove)


@mcp.tool(annotations=ToolAnnotations(title="Planned payment paid"))
@logged_tool
def mark_planned_payment_paid(plan_id: int, transaction_id: int | None = None) -> PlanChangeOut:
    """Only when the user paid BEFORE the planned day (on the day the plan records itself) or for an old overdue plan:
    after recording the payment (preview_transactions → save_draft), link it here, so it isn't recorded again.
    A one-off plan is done, a monthly or yearly one moves to its next date."""
    with db.tx() as conn:
        return plans_service.mark_paid(conn, _now().date(), plan_id, transaction_id)


@mcp.tool(annotations=ToolAnnotations(title="Goals", read_only_hint=True))
@logged_tool
def list_goals(account: str, month: str | None = None) -> GoalsOut:
    """The goals of one account for a month (YYYY-MM, default this month) with their progress, and earlier
    months as an archive. Talk about them positively: count the good days, never judge the others."""
    with db.tx() as conn:
        return goals_service.list_goals(conn, settings().timezone, _now(), account, month)


@mcp.tool(annotations=ToolAnnotations(title="Set a goal"))
@logged_tool
def save_goal(account: str | None = None, type: Literal["avoid", "limit", "no_spend", "profit"] | None = None,
              title: str | None = None, emoji: str | None = None, category: str | None = None,
              target_eur: Decimal | None = None, target_pct: Decimal | None = None, target_days: int | None = None,
              month: str | None = None, goal_id: int | None = None, remove: bool = False) -> GoalChangeOut:
    """Add a goal for a month (default this month) or change / remove one (goal_id). Types: avoid = days
    without something (title like "No chips"; optional target_days aim); limit = spend at most target_eur
    (optional category); no_spend = target_days days without spending; profit = work account, target_eur
    or target_pct of the start-of-month balance. Show the goal and get a clear yes first."""
    with db.tx() as conn:
        return goals_service.save_goal(conn, settings().timezone, _now(), goal_id=goal_id, account=account,
                                       month=month, type=type, title=title, emoji=emoji, category=category,
                                       target_eur=target_eur, target_pct=target_pct, target_days=target_days,
                                       remove=remove)


@mcp.tool(annotations=ToolAnnotations(title="Tick a goal day"))
@logged_tool
def mark_goal_day(goal_id: int, day: str | None = None, done: bool = True) -> GoalChangeOut:
    """Tick (done=true) or untick a day (YYYY-MM-DD, default today) of a "days without…" goal."""
    with db.tx() as conn:
        return goals_service.mark_day(conn, settings().timezone, _now(), goal_id, day, done)


@mcp.tool(annotations=ToolAnnotations(title="Repeat last month's goals"))
@logged_tool
def repeat_goals(account: str) -> GoalsOut:
    """Start this month with the same goals as the last month that had any (ticks start empty)."""
    with db.tx() as conn:
        return goals_service.copy_goals(conn, settings().timezone, _now(), account)


@mcp.tool(annotations=ToolAnnotations(title="Account notes", read_only_hint=True))
@logged_tool
def list_notes(account: str | None = None, date_from: str | None = None, date_to: str | None = None,
               text: str | None = None) -> NotesOut:
    """The user's own notes about an account (a diary next to the numbers): why a week cost more, a trip,
    plans. With a period (YYYY-MM-DD), returns the notes that overlap it, plus notes without dates; at most 100.
    analysis_context already contains them: call this only for the notes themselves."""
    with db.tx() as conn:
        return notes_service.list_notes(conn, account, date_from, date_to, text)


@mcp.tool(annotations=ToolAnnotations(title="Save a note"))
@logged_tool
def save_note(account: str | None = None, title: str | None = None, date_from: str | None = None,
              date_to: str | None = None, body: str | None = None, pinned: bool | None = None,
              note_id: int | None = None, remove: bool = False) -> NoteChangeOut:
    """Add a note to an account (account + title; optional period date_from–date_to, one date = one day;
    body = markdown), change one (note_id + fields) or remove it (note_id + remove=true). Like a record:
    first show the user the title, period and text you will save, and save only after a clear yes."""
    with db.tx() as conn:
        return notes_service.save_note(conn, note_id=note_id, account=account, title=title, date_from=date_from,
                                       date_to=date_to, body=body, pinned=pinned, remove=remove)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> JSONResponse:
    """For the hosting service: 'the server is alive'. No auth, no database, no data."""
    return JSONResponse({"status": "ok"})


def create_app(config: Settings | None = None) -> ASGIApp:
    """Builds the web app: MCP at /mcp, /health, and the token check in front of everything."""
    global _settings
    config = config or settings()
    _settings = config
    security = None  # local default: only 127.0.0.1 / localhost host names are accepted
    if config.allowed_hosts:
        # Only requests addressed to our own public name are accepted (protects against "DNS rebinding").
        security = TransportSecuritySettings(
            allowed_hosts=[*config.allowed_hosts, *(f"{h}:*" for h in config.allowed_hosts)],
            allowed_origins=["https://claude.ai", "https://claude.com"],
        )
    app = mcp.streamable_http_app(stateless_http=True, json_response=True, transport_security=security)
    return BearerAuthMiddleware(app, config.tokens)


if __name__ == "__main__":
    import os

    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    # On Render, PORT is set and the server must listen on all interfaces; locally: 127.0.0.1:8000 only.
    port = os.environ.get("PORT")
    uvicorn.run(create_app(), host="0.0.0.0" if port else "127.0.0.1", port=int(port or 8000),
                access_log=False, proxy_headers=True, forwarded_allow_ips="*")
