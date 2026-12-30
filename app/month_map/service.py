"""Reads one month of the everyday account and draws up its map. Reads only; the rules are in rules.py."""

import calendar
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.month_map.models import MapDay, MapFill, MapIn, MapPlan, MonthMapOut
from app.month_map.rules import ZERO, DayInput, build
from app.services.accounts import OWN_MONEY_TAG, opening_moment, transfer_meaning
from app.services.plans import due_between


def _cents(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), ROUND_HALF_UP)


def _source(type_: str, loan: bool, category: str | None, person: str | None, other: str | None, other_kind: str | None,
            own: bool) -> str:
    """Where money that came in to the everyday account is from, in a few words."""
    if type_ != "transfer":
        return f"from {person}" if loan and person else category or type_
    meaning = transfer_meaning(other_kind, "spending", loan, own)
    return {"loan": "loan from ", "own": "own money from ", "profit": "profit from "}.get(meaning, "from ") + str(other)


def load(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, month: str | None = None) -> MonthMapOut:
    """month = YYYY-MM (default: this month)."""
    today = now.astimezone(tz).date()
    try:
        first = date.fromisoformat(f"{month}-01") if month else today.replace(day=1)
    except ValueError as e:
        raise UserError("invalid_date", "month must be YYYY-MM.") from e
    last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
    account = conn.execute("SELECT id, name FROM accounts WHERE is_default_expense AND is_active AND unit = 'EUR'").fetchone()
    opened = opening_moment(conn, account[0]) if account else None
    if opened is None or first > today or opened.astimezone(tz).date() > last:
        return MonthMapOut(available=False)
    account_id, name = account
    start = max(first, opened.astimezone(tz).date())
    finished = last < today
    end = last if finished else today

    money, harvested = ZERO, ZERO
    days: dict[int, DayInput] = {}
    came_in: dict[int, list[MapIn]] = {}
    refunds: dict[int, Decimal] = {}
    for day, type_, amount, kind, category, person, other, other_kind, own in conn.execute(
            "SELECT m.day, m.type, m.amount, c.kind, c.name, t.merchant, o.name, o.kind, %s = ANY(t.tags) FROM v_movements m "
            "JOIN transactions t ON t.id = m.transaction_id "
            "LEFT JOIN categories c ON c.id = m.category_id LEFT JOIN accounts o ON o.id = m.other_account_id "
            "WHERE m.account_id = %s AND m.occurred_at >= %s AND m.day <= %s ORDER BY m.occurred_at, m.transaction_id", (OWN_MONEY_TAG, account_id, opened, end)):
        if day < start or type_ == "opening":
            money += amount
        elif type_ in ("expense", "refund") and kind == "regular":     # all everyday categories count the same
            days.setdefault(day.day, DayInput()).spent -= amount
            if type_ == "refund":
                refunds[day.day] = refunds.get(day.day, ZERO) + amount
        elif day == last and type_ == "transfer" and amount < 0 and other_kind == "savings":
            harvested -= amount                                        # the harvest: the coins stay on the picture
        else:                                                          # income, transfers, loans, rent
            days.setdefault(day.day, DayInput()).other += amount
            if amount > 0:
                came_in.setdefault(day.day, []).append(MapIn(title=_source(type_, kind == "excluded", category, person, other, other_kind, own), amount=_cents(amount)))

    balance, held = {}, money                                          # the account at the start of each day
    for d in range(start.day, end.day + 1):
        x = days.get(d, DayInput())
        balance[d] = _cents(held)
        held += x.other - x.spent

    m = build(money, start.day, end.day, last.day, days, over=finished)
    return MonthMapOut(
        available=True, account=name, month=first, first_day=start.day, today=end.day, last_day=last.day, finished=finished,
        started_with=_cents(money), per_day=_cents(m.per_day), today_left=_cents(m.today_left), buffer=_cents(m.buffer),
        hole=_cents(sum(m.holes.values(), ZERO)), left=_cents(m.balance), harvested=_cents(harvested),
        days=[MapDay(day=d, plan=_cents(m.plan[d]), spent=_cents(days.get(d, DayInput()).spent), left=_cents(m.kept.get(d, ZERO)),
                     hole=_cents(m.holes.get(d, ZERO)), other=_cents(days.get(d, DayInput()).other), balance=balance.get(d),
                     came_in=came_in.get(d, []), refunds=_cents(refunds.get(d, ZERO)))
              for d in range(start.day, last.day + 1)],
        fills=[MapFill(from_day=f.from_day, to_day=f.to_day, amount=_cents(f.amount)) for f in m.fills if _cents(f.amount) > 0],
        planned=[] if finished else [MapPlan(day=on.day, title=title, amount=amount)
                                     for _, on, title, amount in due_between(conn, account_id, today, last)])
