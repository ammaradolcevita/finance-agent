"""A savings account for the app: how its balance changed over time, and which records changed it.

Everything is calculated from the ledger, from the opening balance on (older records are already inside the
opening balance, so the line starts there). The page only draws.
"""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import BalanceMove, BalancePoint, SavingsOut

ZERO = Decimal("0")
MAX_RECORDS = 500


def balance_history(moves: list[tuple], today: date) -> list[BalancePoint]:
    """One point per day that changed the balance (balance = at the end of that day), plus today.
    moves: (transaction_id, day, type, amount with its sign, label), oldest first."""
    points: list[BalancePoint] = []
    running = ZERO
    for tid, day, type_, amount, label in moves:
        amount = Decimal(amount)
        running += amount
        if not points or points[-1].day != day:
            points.append(BalancePoint(day=day, balance=running))
        points[-1].balance = running
        if type_ != "opening":
            points[-1].moves.append(BalanceMove(transaction_id=tid, label=label, amount=abs(amount),
                                                direction="in" if amount > 0 else "out"))
    if points and points[-1].day < today:
        points.append(BalancePoint(day=today, balance=running))
    return points


def savings(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, account: str) -> SavingsOut:
    row = conn.execute(
        "SELECT a.id, a.name, a.currency, a.unit, b.ledger_start FROM accounts a "
        "JOIN v_account_balances b ON b.account_id = a.id WHERE lower(a.name) = lower(%s)", (account.strip(),)).fetchone()
    if not row:
        raise UserError("unknown_account", f'No account called "{account}".')
    aid, name, currency, unit, start = row
    if unit not in ("EUR", "USD"):
        raise UserError("invalid_account", f"{name} holds coins; its chart is on the coin screen.")
    today = now.astimezone(tz).date()
    moves = conn.execute(
        "SELECT m.transaction_id, m.day, m.type, m.amount, "
        "       COALESCE(o.name, c.name, t.merchant, CASE m.type WHEN 'revaluation' THEN 'Value update' ELSE 'Other' END) "
        "FROM v_movements m JOIN transactions t ON t.id = m.transaction_id "
        "LEFT JOIN accounts o ON o.id = m.other_account_id LEFT JOIN categories c ON c.id = m.category_id "
        "WHERE m.account_id = %s AND (%s::timestamptz IS NULL OR m.occurred_at >= %s) "
        "ORDER BY m.day, (m.type <> 'opening'), m.occurred_at, m.transaction_id", (aid, start, start)).fetchall()
    points = balance_history(moves, today)
    this_month = [m for p in points if p.day >= today.replace(day=1) for m in p.moves]
    from app.services.dashboard import _rows                     # here, not at the top: like coins.investment
    records, _ = _rows(conn, date(2000, 1, 1), today, aid, MAX_RECORDS)
    return SavingsOut(account=name, currency=currency, balance=points[-1].balance if points else ZERO, today=today,
                      month_in=sum((m.amount for m in this_month if m.direction == "in"), ZERO),
                      month_out=sum((m.amount for m in this_month if m.direction == "out"), ZERO),
                      points=points, records=records)
