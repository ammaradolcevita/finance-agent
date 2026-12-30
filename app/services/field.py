"""The coin field of this month for the everyday account: reads the records, the rules are in field_rules.py."""

import calendar
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.models import FieldDay, FieldFill, FieldFlag, FieldOut
from app.services import plans as plans_service
from app.services.accounts import opening_moment
from app.services.field_rules import AUTO, ZERO, DayInput, build


def _cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def _own_plans(conn: psycopg.Connection, account_id: int, start: date) -> tuple[Decimal | None, dict[date, Decimal | None]]:
    """(the user's own daily plan at the start, its later changes by day). None = the calculated plan.
    Every change is in the change log, so past days keep the plan they really had."""
    current = conn.execute("SELECT daily_plan_eur FROM accounts WHERE id = %s", (account_id,)).fetchone()[0]
    changes = conn.execute(
        "SELECT changed_at::date, old_values->>'daily_plan_eur', new_values->>'daily_plan_eur' FROM change_log "
        "WHERE entity = 'account' AND entity_id = %s AND jsonb_exists(new_values, 'daily_plan_eur') ORDER BY id",
        (account_id,)).fetchall()
    number = lambda v: Decimal(v) if v is not None else None  # noqa: E731
    before = [c for c in changes if c[0] < start]
    later = [c for c in changes if c[0] >= start]
    at_start = number(before[-1][2]) if before else number(later[0][1]) if later else current
    return at_start, {c[0]: number(c[2]) for c in later}            # several on one day: the last one counts


def load(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, account_id: int) -> FieldOut:
    today = now.astimezone(tz).date()
    last = calendar.monthrange(today.year, today.month)[1]
    start = today.replace(day=1)
    opened = opening_moment(conn, account_id)
    if opened is not None:
        start = min(today, max(start, opened.astimezone(tz).date()))     # nothing is known before the opening

    money = ZERO
    days: dict[int, DayInput] = {}
    for day, type_, amount, kind in conn.execute(
            "SELECT m.day, m.type, m.amount, c.kind FROM v_movements m LEFT JOIN categories c ON c.id = m.category_id "
            "WHERE m.account_id = %s AND m.day <= %s AND m.occurred_at >= COALESCE(%s::timestamptz, '-infinity')",
            (account_id, today, opened)):
        if day < start or type_ == "opening":
            money += amount
            continue
        d = days.setdefault(day.day, DayInput())
        if type_ in ("expense", "refund") and kind != "excluded":        # every category counts the same, except loans
            d.spent -= amount
        elif amount >= 0:
            d.money_in += amount
        else:
            d.money_out -= amount
    own, changes = _own_plans(conn, account_id, start)
    for day, value in changes.items():
        if day <= today:
            days.setdefault(day.day, DayInput()).plan = AUTO if value is None else value

    f = build(money, start.day, today.day, last, days, own)
    return FieldOut(
        month=today.replace(day=1), first_day=start.day, today=today.day, last_day=last,
        per_day=_cents(f.per_day), today_left=_cents(f.today_left), buffer=_cents(f.buffer), hole=_cents(f.hole),
        outside_plan=_cents(f.outside), runs_out_on=f.runs_out_on,
        days=[FieldDay(day=d, plan=_cents(f.plan[d]), spent=_cents(f.spent[d]), left=_cents(f.left[d]),
                       hole=_cents(f.holes.get(d, ZERO))) for d in range(start.day, last + 1)],
        fills=[FieldFill(from_day=x.from_day, to_day=x.to_day, amount=_cents(x.amount)) for x in f.fills
               if _cents(x.amount) > 0],
        flags=[FieldFlag(plan_id=i, day=d.day, title=title, amount=amount)
               for i, d, title, amount in plans_service.due_between(conn, account_id, today, today.replace(day=last))])
