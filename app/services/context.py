"""get_context: what Claude needs to know at the start of every chat."""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import psycopg

from app.instructions import SERVER_INSTRUCTIONS
from app.models import AccountOut, CategoryOut, ChatAccount, ChatCategory, ChatContext, ContextOut
from app.services.accounts import list_accounts
from app.services.fx import CURRENCIES


def fetch_categories(conn: psycopg.Connection) -> list[tuple]:
    """Active categories as (id, name, kind, parent name, description, aliases), sorted by name."""
    return conn.execute(
        "SELECT c.id, c.name, c.kind, p.name, c.description, c.aliases, c.icon, c.side "
        "FROM categories c LEFT JOIN categories p ON p.id = c.parent_id "
        "WHERE c.is_active ORDER BY lower(c.name)"
    ).fetchall()


def build_context(category_rows: list[tuple], timezone: ZoneInfo, now: datetime | None = None,
                  accounts: list[AccountOut] | None = None) -> ContextOut:
    """Pure function: rows + accounts + time zone (+ a fixed 'now' in tests) → ContextOut. No database."""
    now = (now or datetime.now(timezone)).astimezone(timezone)
    accounts = accounts or []
    notes = []
    if not accounts:
        notes.append("No accounts are set up yet: offer the day-one setup before recording anything.")
    else:
        if not any(a.is_default_expense for a in accounts):
            notes.append("No default account for daily expenses: ask the user which account to use.")
        if not any(a.is_default_income for a in accounts):
            notes.append("No default account for income: ask the user which account to use.")
    categories = [
        CategoryOut(id=r[0], name=r[1], kind=r[2],
                    parent=r[3] if len(r) > 3 else None,
                    description=r[4] if len(r) > 4 else None,
                    aliases=list(r[5] or []) if len(r) > 5 else [],
                    icon=r[6] if len(r) > 6 else None,
                    side=r[7] if len(r) > 7 else "expense")
        for r in category_rows
    ]
    return ContextOut(today=now.date(), weekday=now.strftime("%A"), timezone=timezone.key,
                      accounts=accounts, categories=categories, server_warnings=notes)


def opening_days(conn: psycopg.Connection) -> dict[int, date]:
    """Account id → the day of its opening balance (balances exist from that day on)."""
    return dict(conn.execute("SELECT account_id, occurred_at::date FROM transactions "
                             "WHERE type = 'opening' AND status = 'active'").fetchall())


def get_context(conn: psycopg.Connection, timezone: ZoneInfo) -> ChatContext:
    """What Claude gets at the start of a chat: only what it needs (no ids, icons or screen settings) plus the rules."""
    full = build_context(fetch_categories(conn), timezone, accounts=list_accounts(conn))
    opened = opening_days(conn)
    accounts = []
    for a in full.accounts:
        coin = a.unit not in CURRENCIES
        default = [word for word, on in (("expense", a.is_default_expense), ("income", a.is_default_income)) if on]
        accounts.append(ChatAccount(
            name=a.name, description=a.description, kind=a.kind, currency=a.currency,
            balance=None if coin else a.balance, coin=a.unit if coin else None,
            coins=a.balance_units if coin else None, put_in=a.balance if coin else None,
            default_for=default, balance_since=opened.get(a.id)))
    categories = [ChatCategory(name=c.name, kind=c.kind, side="both" if c.kind == "excluded" else c.side, parent=c.parent,
                               description=c.description, aliases=c.aliases) for c in full.categories]
    return ChatContext(how_to_work=SERVER_INSTRUCTIONS, today=full.today, weekday=full.weekday, timezone=full.timezone,
                       accounts=accounts, categories=categories, server_warnings=full.server_warnings)
