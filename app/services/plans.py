"""Planned payments: subscriptions, instalments and things I plan to buy.

- A plan has a next due date and repeats once, monthly or yearly. "The 31st" stays the 31st (anchor_day):
  in a shorter month it falls on the last day.
- A plan is an ordinary expense whose day is known in advance. On its day it records itself (autoplan.py), or the
  user pays it earlier by hand; both go through the usual preview + save. Then the plan moves on:
  a one-off becomes done, a monthly one moves a month, a yearly one a year.
- Nothing is deleted: removing a plan sets its status to 'removed'.
"""

import calendar
from datetime import date
from decimal import Decimal

import psycopg

from app.errors import UserError
from app.models import PlanChangeOut, PlanOut, PlansOut
from app.services.audit import log_change

REPEATS = ("once", "monthly", "yearly")
ZERO = Decimal("0")
AUTO_SINCE = date(2027, 1, 1)     # plans due from this day on record themselves; older ones wait for the user


def add_months(d: date, months: int, anchor: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    y, m = d.year + y, m + 1
    return date(y, m, min(anchor, calendar.monthrange(y, m)[1]))


def _month_end(d: date) -> date:
    return date(d.year, d.month, calendar.monthrange(d.year, d.month)[1])


def _occurrences(due: date, repeat: str, anchor: int, until: date) -> list[date]:
    out, d = [], due
    while d <= until:
        out.append(d)
        if repeat == "once":
            break
        d = add_months(d, 1 if repeat == "monthly" else 12, anchor)
    return out


SELECT = ("SELECT pp.id, pp.title, pp.amount_eur, a.name, c.name, pp.due_date, pp.repeat, pp.note, pp.last_paid_on, "
          "pp.anchor_day FROM planned_payments pp JOIN accounts a ON a.id = pp.account_id "
          "LEFT JOIN categories c ON c.id = pp.category_id ")


def _plan(r: tuple, today: date) -> PlanOut:
    return PlanOut(id=r[0], title=r[1], amount_eur=r[2], account=r[3], category=r[4], due_date=r[5], repeat=r[6],
                   note=r[7], last_paid_on=r[8], days_left=(r[5] - today).days)


def list_plans(conn: psycopg.Connection, today: date, account: str | None = None) -> PlansOut:
    rows = conn.execute(SELECT + "WHERE pp.status = 'active' AND (%(acc)s::text IS NULL OR lower(a.name) = lower(%(acc)s)) "
                        "ORDER BY pp.due_date, lower(pp.title)", {"acc": account}).fetchall()
    month_end = _month_end(today)
    next_start = add_months(today.replace(day=1), 1, 1)
    next_end = _month_end(next_start)
    this_left = next_total = ZERO
    for r in rows:
        for d in _occurrences(r[5], r[6], r[9], next_end):
            if d <= month_end:
                this_left += r[2]                 # overdue ones still have to be paid this month
            elif d >= next_start:
                next_total += r[2]
    return PlansOut(today=today, plans=[_plan(r, today) for r in rows], this_month_left_eur=this_left,
                    next_month_eur=next_total)


def planned_left(conn: psycopg.Connection, account_id: int, today: date) -> Decimal:
    """Still due on this account until the end of this month (overdue included)."""
    total = ZERO
    for amount, due, repeat, anchor in conn.execute(
            "SELECT amount_eur, due_date, repeat, anchor_day FROM planned_payments "
            "WHERE status = 'active' AND account_id = %s AND due_date <= %s", (account_id, _month_end(today))):
        total += amount * len(_occurrences(due, repeat, anchor, _month_end(today)))
    return total


def due_between(conn: psycopg.Connection, account_id: int, start: date, end: date) -> list[tuple[int, date, str, Decimal]]:
    """(plan id, day, title, amount) of every planned payment due in the period, earliest first."""
    out = []
    for pid, title, amount, due, repeat, anchor in conn.execute(
            "SELECT id, title, amount_eur, due_date, repeat, anchor_day FROM planned_payments "
            "WHERE status = 'active' AND account_id = %s AND due_date <= %s", (account_id, end)):
        out += [(pid, d, title, amount) for d in _occurrences(due, repeat, anchor, end) if d >= start]
    return sorted(out, key=lambda x: (x[1], x[0]))


def _id_of(conn: psycopg.Connection, table: str, name: str, extra: str = "") -> int:
    row = conn.execute(f"SELECT id FROM {table} WHERE lower(name) = lower(%s) AND is_active {extra}",  # fixed names
                       (name.strip(),)).fetchone()
    if not row:
        what = "account" if table == "accounts" else "category"
        raise UserError(f"unknown_{what}", f'No active {what} called "{name}". Use the exact name.')
    return row[0]


PLAN_FIELDS = ("title", "amount_eur", "account_id", "category_id", "due_date", "repeat", "note")


def save_plan(conn: psycopg.Connection, today: date, *, plan_id: int | None = None, title: str | None = None,
              amount_eur: Decimal | None = None, due_date: str | None = None, repeat: str | None = None,
              account: str | None = None, category: str | None = None, note: str | None = None,
              remove: bool = False) -> PlanChangeOut:
    """Add a plan (title, amount, category and due date needed) or change / remove an existing one (plan_id)."""
    old = None
    if plan_id is not None:
        old = conn.execute("SELECT title, amount_eur, account_id, category_id, due_date, repeat, note, anchor_day, "
                           "status FROM planned_payments WHERE id = %s", (plan_id,)).fetchone()
        if not old or old[8] == "removed":
            raise UserError("not_found", f"There is no planned payment #{plan_id}.")
        if remove:
            conn.execute("UPDATE planned_payments SET status = 'removed' WHERE id = %s", (plan_id,))
            log_change(conn, "plan", plan_id, "remove", {"title": old[0]})
            return PlanChangeOut(message=f'Removed "{old[0]}" from the plans.')
    elif remove:
        raise UserError("not_found", "Give plan_id to remove a plan.")

    title = " ".join(title.split()) if title is not None else (old[0] if old else "")
    if not title or len(title) > 80:
        raise UserError("invalid_title", "Give the plan a short name (up to 80 characters), e.g. 'Coffee machine'.")
    amount = amount_eur if amount_eur is not None else (old[1] if old else None)
    if amount is None or amount <= 0 or amount.as_tuple().exponent < -2:
        raise UserError("invalid_amount", "The amount is a positive number of euros with at most 2 decimals.")
    if due_date is not None:
        try:
            due = date.fromisoformat(due_date)
        except ValueError as e:
            raise UserError("invalid_date", "The due date must be YYYY-MM-DD.") from e
        anchor = due.day
    elif old:
        due, anchor = old[4], old[7]
    else:
        raise UserError("invalid_date", "When is it due? Give due_date as YYYY-MM-DD.")
    repeat = (repeat or (old[5] if old else "once")).lower()
    if repeat not in REPEATS:
        raise UserError("invalid_repeat", "repeat must be once, monthly or yearly.")
    if account:
        account_id = _id_of(conn, "accounts", account)
    elif old:
        account_id = old[2]
    else:
        row = conn.execute("SELECT id FROM accounts WHERE is_default_expense AND is_active").fetchone()
        if not row:
            raise UserError("unknown_account", "Which account will it be paid from?")
        account_id = row[0]
    if category is not None:
        category_id = _id_of(conn, "categories", category, "AND (side IN ('expense', 'both') OR kind = 'excluded')") if category.strip() else None
    else:
        category_id = old[3] if old else None
    if category_id is None:                       # on its day the plan records itself: nobody is there to ask
        raise UserError("missing_category", "Which category? A plan needs one, like any expense.")
    note = (note.strip() or None) if note is not None else (old[6] if old else None)

    if old:
        conn.execute("UPDATE planned_payments SET title = %s, amount_eur = %s, account_id = %s, category_id = %s, "
                     "due_date = %s, repeat = %s, anchor_day = %s, note = %s, status = 'active' WHERE id = %s",
                     (title, amount, account_id, category_id, due, repeat, anchor, note, plan_id))
        before = dict(zip(PLAN_FIELDS, old[:7]))
        after = dict(zip(PLAN_FIELDS, (title, amount, account_id, category_id, due, repeat, note)))
        log_change(conn, "plan", plan_id, "update", {k: v for k, v in before.items() if after[k] != v},
                   {k: v for k, v in after.items() if before[k] != v})
        pid, msg = plan_id, f'Changed "{title}".'
    else:
        pid = conn.execute("INSERT INTO planned_payments (title, amount_eur, account_id, category_id, due_date, repeat, "
                           "anchor_day, note) VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                           (title, amount, account_id, category_id, due, repeat, anchor, note)).fetchone()[0]
        log_change(conn, "plan", pid, "create", {}, {"title": title, "amount_eur": amount, "due_date": due, "repeat": repeat})
        msg = f'Planned "{title}".'
    if due < today:
        msg += " That day has passed" + (": it will be recorded as an expense with that date." if due >= AUTO_SINCE
                                          else ": record it as paid, or change the date.")
    return PlanChangeOut(plan=_plan(conn.execute(SELECT + "WHERE pp.id = %s", (pid,)).fetchone(), today), message=msg)


def mark_paid(conn: psycopg.Connection, today: date, plan_id: int, transaction_id: int | None = None) -> PlanChangeOut:
    """Call after the payment was recorded (save_draft): links the record and moves the plan to its next date."""
    row = conn.execute("SELECT title, due_date, repeat, anchor_day, status FROM planned_payments WHERE id = %s",
                       (plan_id,)).fetchone()
    if not row or row[4] != "active":
        raise UserError("not_found", f"There is no active planned payment #{plan_id}.")
    title, due, repeat, anchor, _ = row
    if transaction_id is not None and not conn.execute(
            "SELECT 1 FROM transactions WHERE id = %s AND status = 'active'", (transaction_id,)).fetchone():
        raise UserError("not_found", f"There is no transaction #{transaction_id}.")
    if repeat == "once":
        conn.execute("UPDATE planned_payments SET status = 'done', last_paid_on = %s, last_transaction_id = %s "
                     "WHERE id = %s", (today, transaction_id, plan_id))
        log_change(conn, "plan", plan_id, "paid", {"status": "active"}, {"status": "done", "transaction_id": transaction_id})
        return PlanChangeOut(message=f'"{title}" is paid and off the list.')
    nxt = add_months(due, 1 if repeat == "monthly" else 12, anchor)
    conn.execute("UPDATE planned_payments SET due_date = %s, last_paid_on = %s, last_transaction_id = %s "
                 "WHERE id = %s", (nxt, today, transaction_id, plan_id))
    log_change(conn, "plan", plan_id, "paid", {"due_date": due}, {"due_date": nxt, "transaction_id": transaction_id})
    plan = _plan(conn.execute(SELECT + "WHERE pp.id = %s", (plan_id,)).fetchone(), today)
    return PlanChangeOut(plan=plan, message=f'"{title}" is paid; next time: {nxt:%d %b %Y}.')
