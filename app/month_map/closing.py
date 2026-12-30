"""Closing a month: when it is over, the app asks once how much of what is left goes to savings. The only part of the
module that saves something, and only when the user answers:
- an amount: an ordinary transfer, dated the month's last day, through the usual preview + save;
- always (0 too): a line in the change log, "this month is closed", so the question doesn't come back.
Only the month before this one is asked about, and only savings accounts that existed then are offered (a transfer dated before
an account's opening balance would change nothing there). If the transfer is deleted, the question comes back. No own table."""

from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import TransactionIn
from app.month_map import service
from app.month_map.models import Closing, MonthClosedOut
from app.services.accounts import balance_at
from app.services.audit import log_change
from app.services.transactions import preview_transactions, save_draft

CLOSED = "month_closed"


def waiting(conn: psycopg.Connection, tz: ZoneInfo, now: datetime) -> Closing | None:
    """The month that waits for the user's answer, or None (answered, nothing left, or no savings account)."""
    month = (now.astimezone(tz).date().replace(day=1) - timedelta(days=1)).replace(day=1)
    if conn.execute("SELECT 1 FROM change_log l JOIN accounts a ON a.id = l.entity_id WHERE l.entity = 'account' AND a.is_default_expense "
                    "AND l.action = %s AND l.new_values->>'month' = %s AND (l.new_values->>'transaction_id' IS NULL OR EXISTS "
                    "(SELECT 1 FROM transactions t WHERE t.id = (l.new_values->>'transaction_id')::bigint AND t.status = 'active'))", (CLOSED, f"{month:%Y-%m}")).fetchone():
        return None
    savings = [r[0] for r in conn.execute("SELECT name FROM accounts WHERE kind = 'savings' AND is_active AND unit = 'EUR' "
                                          "AND NOT is_default_expense AND NOT EXISTS (SELECT 1 FROM transactions o WHERE o.account_id = accounts.id "
                                          "AND o.type = 'opening' AND o.status = 'active' AND o.occurred_at::date > %s) ORDER BY id",
                                          (_last_day(month),))]
    if not savings:
        return None
    m = service.load(conn, tz, now, f"{month:%Y-%m}")
    left = m.left - m.harvested
    return Closing(month=month, left=left, savings=savings) if m.available and left > 0 else None


def close(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, month: str, to_savings: Decimal,
          account: str | None = None) -> MonthClosedOut:
    # The lock: two answers at the same moment wait for each other, so only one is saved.
    row = conn.execute("SELECT id, name FROM accounts WHERE is_default_expense AND is_active AND unit = 'EUR' FOR UPDATE").fetchone()
    ask = waiting(conn, tz, now) if row else None
    if ask is None or f"{ask.month:%Y-%m}" != month:
        raise UserError("nothing_to_close", "This month isn't waiting to be closed: it was closed already, or it isn't last month.")
    if not to_savings.is_finite() or to_savings < 0:
        raise UserError("invalid_amount", "Enter an amount, or 0.")
    if to_savings > ask.left:
        raise UserError("too_much", f"Only {ask.left:.2f} was left at the end of the month.")
    now_there = max(balance_at(conn, row[0], now)[0], Decimal("0"))          # the answer may come weeks later
    if to_savings > now_there:
        raise UserError("too_much", f"Only {now_there:.2f} is on the account now.")
    if to_savings != round(to_savings, 2):
        raise UserError("invalid_amount", "Enter an amount with at most 2 decimals, or 0.")
    transaction_id = None
    if to_savings:
        if account is None and len(ask.savings) > 1:
            raise UserError("which_savings", f"Which savings account: {', '.join(ask.savings)}?")
        target = account or ask.savings[0]
        if target not in ask.savings:
            raise UserError("unknown_savings", f"Choose one of: {', '.join(ask.savings)}.")
        preview = preview_transactions(conn, [TransactionIn(type="transfer", amount_eur=to_savings, account=row[1], to_account=target,
                                                            date=_last_day(ask.month).isoformat(), time="23:59")], tz, now)
        if preview.status != "ready":
            raise UserError("not_ready", " ".join(preview.questions) or "This transfer can't be saved.")
        transaction_id = save_draft(conn, preview.draft_id).transaction_ids[0]
    log_change(conn, "account", row[0], CLOSED, {}, {"month": month, "to_savings": to_savings, "transaction_id": transaction_id})
    return MonthClosedOut(month=ask.month, to_savings=to_savings, transaction_id=transaction_id)


def _last_day(first: date) -> date:
    return (first + timedelta(days=31)).replace(day=1) - timedelta(days=1)
