"""The data behind the in-chat app screens: one period (+ optional account) → everything the screen shows.

All totals are calculated here (SQL + Python), never in the browser: the page only draws what it gets.
- Spending comes from v_spending (refunds subtract, loans never count), income from v_income.
- Short periods are grouped by day, long ones (over 62 days) by month, so a chart never gets thousands of bars.
- "All time" starts at the first recorded day, so the chart doesn't begin in the year 2000.
"""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import CategoryTotal, DashboardOut, DayTotal
from app.services.accounts import list_accounts
from app.services.context import build_context, fetch_categories
from app.services.transactions import load_transactions

ZERO = Decimal("0")
MAX_TRANSACTIONS = 300
MONTH_BUCKET_AFTER_DAYS = 62


def period(date_from: str | None, date_to: str | None, today: date) -> tuple[date, date]:
    """Default: this month up to today. The end never goes past today."""
    try:
        start = date.fromisoformat(date_from) if date_from else today.replace(day=1)
        end = date.fromisoformat(date_to) if date_to else today
    except ValueError as e:
        raise UserError("invalid_date", "Dates must be YYYY-MM-DD.") from e
    end = min(end, today)
    if start > end:
        raise UserError("invalid_period", "date_from is after date_to.")
    return start, end


def _account_id(conn: psycopg.Connection, name: str | None) -> tuple[int | None, str | None]:
    if not name:
        return None, None
    row = conn.execute("SELECT id, name FROM accounts WHERE lower(name) = lower(%s)", (name.strip(),)).fetchone()
    if not row:
        raise UserError("unknown_account", f'No account called "{name}". Use the exact name.')
    return row[0], row[1]


def dashboard(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, date_from: str | None = None,
              date_to: str | None = None, account: str | None = None) -> DashboardOut:
    today = now.astimezone(tz).date()
    start, end = period(date_from, date_to, today)
    first = conn.execute("SELECT min(occurred_at)::date FROM transactions WHERE status = 'active'").fetchone()[0]
    if first and start < first <= end:
        start = first                      # "all time" begins at the first record
    account_id, account_name = _account_id(conn, account)

    # Fixed SQL text only; the account filter is a parameter (NULL = all accounts).
    acc_filter = "AND (%(acc)s::int IS NULL OR account_id = %(acc)s)"
    params = {"start": start, "end": end, "acc": account_id}

    month_bucket = (end - start).days > MONTH_BUCKET_AFTER_DAYS
    bucket = "date_trunc('month', day)::date" if month_bucket else "day"
    series: dict[date, list[Decimal]] = {}
    for view, slot in (("v_spending", 0), ("v_income", 1)):
        for d, total in conn.execute(
                f"SELECT {bucket} AS b, sum(amount_eur) FROM {view} "     # view/bucket: our own constants
                f"WHERE day BETWEEN %(start)s AND %(end)s {acc_filter} GROUP BY b ORDER BY b", params):
            series.setdefault(d, [ZERO, ZERO])[slot] = Decimal(total)
    by_period = [DayTotal(day=d, spent_eur=v[0], income_eur=v[1]) for d, v in sorted(series.items())]

    spending = [CategoryTotal(category=r[0], parent=r[1], amount_eur=r[2], count=r[3]) for r in conn.execute(
        "SELECT category, parent_category, sum(amount_eur), count(*) FROM v_spending "
        f"WHERE day BETWEEN %(start)s AND %(end)s {acc_filter} "
        "GROUP BY category, parent_category ORDER BY sum(amount_eur) DESC", params)]
    income = [CategoryTotal(category=r[0] or "No category", amount_eur=r[1], count=r[2]) for r in conn.execute(
        "SELECT category, sum(amount_eur), count(*) FROM v_income "
        f"WHERE day BETWEEN %(start)s AND %(end)s {acc_filter} "
        "GROUP BY category ORDER BY sum(amount_eur) DESC", params)]
    spending_total = sum((c.amount_eur for c in spending), ZERO)
    income_total = sum((c.amount_eur for c in income), ZERO)

    ids = [r[0] for r in conn.execute(
        "SELECT id FROM transactions WHERE status = 'active' AND occurred_at::date BETWEEN %(start)s AND %(end)s "
        "AND (%(acc)s::int IS NULL OR account_id = %(acc)s OR to_account_id = %(acc)s) "
        "ORDER BY occurred_at DESC, id DESC LIMIT %(limit)s", {**params, "limit": MAX_TRANSACTIONS + 1})]

    accounts = list_accounts(conn)
    if account_id is not None:
        balance = next((a.balance_eur for a in list_accounts(conn, include_archived=True) if a.id == account_id), None)
    else:
        balance = sum((a.balance_eur for a in accounts if a.balance_eur is not None), ZERO)

    return DashboardOut(
        today=today, date_from=start, date_to=end, account=account_name,
        income_eur=income_total, spending_eur=spending_total, net_eur=income_total - spending_total,
        balance_eur=balance, bucket="month" if month_bucket else "day", by_period=by_period,
        spending_by_category=spending, income_by_category=income,
        transactions=load_transactions(conn, ids[:MAX_TRANSACTIONS]), truncated=len(ids) > MAX_TRANSACTIONS,
        accounts=accounts, categories=build_context(fetch_categories(conn), tz, now).categories,
    )
