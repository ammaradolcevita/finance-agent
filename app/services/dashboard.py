"""The data behind the in-chat app screens: one period (+ optional account) → everything the screen shows.

All numbers, signs and groupings are decided here (SQL + Python), never in the browser: the page only draws.
- Hero = money you have now: the chosen account, or all active euro accounts together; coins listed apart.
- Spending comes from v_spending (refunds subtract, loans never count), income from v_income plus what the
  work account paid out to any other own account (see INCOME).
- Received (the card, the list headers, the calendar) = income + lent money that came back. Borrowed is shown apart (see _loans).
- Comparison = the same stretch of the previous month (1–19 Dec vs 1–19 Nov), so it's fair mid-month.
- Safe to spend = the daily-spending account's balance ÷ days left in the month (today included).
- Long periods (over 62 days) are grouped by month for the chart; the list headers are always per day.
"""

import calendar
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import (AccountGroup, CategoryGroup, CategoryTotal, CoinHolding, DashboardOut, DayTotal, Hero,
                        SafeToSpend, TxRow)
from app.services import coins as coins_service
from app.services import fx
from app.services import notes as notes_service
from app.services.fx import CURRENCIES
from app.services import forecast as forecast_service
from app.services import plans as plans_service
from app.services.accounts import OWN_MONEY_TAG, list_accounts
from app.services.context import build_context, fetch_categories

ZERO = Decimal("0")
CENT = Decimal("0.01")
DEFAULT_LIMIT = 150
MAX_LIMIT = 1000
MONTH_BUCKET_AFTER_DAYS = 62
QUICK_COUNT = 8
QUICK_WINDOW_DAYS = 60
# Deleted in the app and not erased yet (records t). The same 7 days as purge_trash() in migration 009.
IN_TRASH = "t.status = 'void' AND t.trashed_at > now() - interval '7 days' "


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


def previous_period(start: date, end: date) -> tuple[date, date] | None:
    """The stretch to compare with: the same days of the previous month when the period starts on the 1st
    (a whole month → the whole previous month), otherwise the same number of days just before. None for
    periods longer than a year (nothing sensible to compare)."""
    if (end - start).days > 366:
        return None
    if start.day == 1 and end.year == start.year and end.month == start.month:
        y, m = (start.year - 1, 12) if start.month == 1 else (start.year, start.month - 1)
        last = calendar.monthrange(y, m)[1]
        whole_month = end.day == calendar.monthrange(end.year, end.month)[1]
        return date(y, m, 1), date(y, m, last if whole_month else min(end.day, last))
    length = (end - start).days
    prev_end = start - timedelta(days=1)
    return prev_end - timedelta(days=length), prev_end


def _account(conn: psycopg.Connection, name: str | None) -> tuple[int | None, str | None]:
    if not name:
        return None, None
    row = conn.execute("SELECT id, name FROM accounts WHERE lower(name) = lower(%s)", (name.strip(),)).fetchone()
    if not row:
        raise UserError("unknown_account", f'No account called "{name}". Use the exact name.')
    return row[0], row[1]


# Fixed SQL; the account id is a parameter. "All accounts" = everyday life: the work account's results
# (profits and losses) are its own story and don't count as spending or income there.
ACC = ("AND (CASE WHEN %(acc)s::int IS NULL THEN account_id NOT IN (SELECT id FROM accounts WHERE kind = 'work') "
       "ELSE account_id = %(acc)s END)")


# Income on the app's screens = income records + transfers from the work account to any other own account (everyday, savings,
# coins): outside work that money is earned. Not when it is a loan or the user's own money coming back (OWN_MONEY_TAG). Nothing counts twice: the profit itself stays on the work account, which is left out of "All accounts" (see ACC).
INCOME = f"""(SELECT day, account_id, category, amount_eur, amount FROM v_income UNION ALL
  SELECT t.occurred_at::date, t.to_account_id, 'Profit from ' || w.name,
    CASE WHEN e.currency = 'EUR' THEN t.to_amount ELSE t.amount_eur END, t.to_amount
  FROM transactions t JOIN accounts w ON w.id = t.account_id AND w.kind = 'work'
  JOIN accounts e ON e.id = t.to_account_id AND e.kind <> 'work' LEFT JOIN categories c ON c.id = t.category_id
  WHERE t.status = 'active' AND t.type = 'transfer' AND COALESCE(c.kind, 'regular') <> 'excluded'
    AND NOT '{OWN_MONEY_TAG}' = ANY(t.tags)) AS income"""


def _col(acc: int | None) -> str:
    """One account: its own currency (`amount`). All accounts: euros (`amount_eur`). Fixed names only."""
    return "amount" if acc is not None else "amount_eur"


def _totals(conn: psycopg.Connection, start: date, end: date, acc: int | None) -> tuple[Decimal, Decimal]:
    p = {"start": start, "end": end, "acc": acc}
    spent = conn.execute(f"SELECT COALESCE(sum({_col(acc)}), 0) FROM v_spending "
                         f"WHERE day BETWEEN %(start)s AND %(end)s {ACC}", p).fetchone()[0]
    income = conn.execute(f"SELECT COALESCE(sum({_col(acc)}), 0) FROM {INCOME} "
                          f"WHERE day BETWEEN %(start)s AND %(end)s {ACC}", p).fetchone()[0]
    return Decimal(spent), Decimal(income)


def _loans(conn: psycopg.Connection, start: date, end: date, acc: int | None) -> tuple[dict[date, Decimal], Decimal]:
    """(lent money that came back, per day; borrowed in the period). A loan from an own account is borrowed. With people the
    name on the record decides: money from somebody who owes the user is their own money back, the rest is borrowed."""
    returned: dict[date, Decimal] = {}
    borrowed = Decimal(conn.execute(
        "SELECT COALESCE(sum(t.to_amount), 0) FROM transactions t JOIN categories c ON c.id = t.category_id AND c.kind = 'excluded' "
        "WHERE t.status = 'active' AND t.type = 'transfer' AND t.to_account_id = %s AND t.occurred_at::date BETWEEN %s AND %s",
        (acc, start, end)).fetchone()[0])
    owed: dict[str, Decimal] = {}                # person -> how much they owe the user, in euros (below 0: the user owes them)
    for day, came_in, euros, amount, person, here in conn.execute(
            f"SELECT t.occurred_at::date, t.type <> 'expense', t.amount_eur, t.{_col(acc)}, lower(btrim(COALESCE(t.merchant, ''))), "
            "       CASE WHEN %(acc)s::int IS NULL THEN a.kind <> 'work' ELSE a.id = %(acc)s END "
            "FROM transactions t JOIN categories c ON c.id = t.category_id AND c.kind = 'excluded' JOIN accounts a ON a.id = t.account_id "
            "WHERE t.status = 'active' AND t.type IN ('expense', 'income', 'refund') AND t.occurred_at::date <= %(end)s "
            "ORDER BY t.occurred_at, t.id", {"end": end, "acc": acc}):
        before = owed.get(person, ZERO)
        owed[person] = before - euros if came_in else before + euros
        if came_in and here and day >= start:
            back = (amount * min(euros, max(before, ZERO)) / euros).quantize(Decimal("0.01"), ROUND_HALF_UP)
            borrowed += amount - back
            if back:
                returned[day] = returned.get(day, ZERO) + back
    return returned, borrowed


def _per_day(conn: psycopg.Connection, start: date, end: date, acc: int | None, month: bool) -> list[DayTotal]:
    bucket = "date_trunc('month', day)::date" if month else "day"     # one of two fixed expressions
    p = {"start": start, "end": end, "acc": acc}
    series: dict[date, list[Decimal]] = {}
    for view, slot in (("v_spending", 0), (INCOME, 1)):          # our own view names
        for d, total in conn.execute(f"SELECT {bucket} AS b, sum({_col(acc)}) FROM {view} "
                                     f"WHERE day BETWEEN %(start)s AND %(end)s {ACC} GROUP BY b", p):
            series.setdefault(d, [ZERO, ZERO])[slot] = Decimal(total)
    return [DayTotal(day=d, spent_eur=v[0], income_eur=v[1]) for d, v in sorted(series.items())]


def _groups(conn: psycopg.Connection, view: str, start: date, end: date, prev: tuple[date, date] | None,
            acc: int | None) -> list[CategoryGroup]:
    """Top categories (a parent with its children, or a category on its own), biggest first."""
    parent_col = "parent_category" if view == "v_spending" else "NULL::text"
    rows = conn.execute(
        f"SELECT COALESCE(category, 'No category'), {parent_col}, sum({_col(acc)}), count(*) FROM {view} "
        f"WHERE day BETWEEN %(start)s AND %(end)s {ACC} GROUP BY 1, 2", {"start": start, "end": end, "acc": acc})
    groups: dict[str, CategoryGroup] = {}
    for name, parent, amount, count in rows:
        top = parent or name
        g = groups.setdefault(top, CategoryGroup(name=top, amount_eur=ZERO, pct=0, count=0))
        g.amount_eur += Decimal(amount)
        g.count += count
        if parent:
            g.kids.append(CategoryTotal(category=name, parent=parent, amount_eur=amount, count=count))
    if prev:
        top_expr = "COALESCE(parent_category, category)" if view == "v_spending" else "COALESCE(category, 'No category')"
        for top, amount in conn.execute(
                f"SELECT {top_expr}, sum({_col(acc)}) FROM {view} WHERE day BETWEEN %(start)s AND %(end)s {ACC} "
                "GROUP BY 1", {"start": prev[0], "end": prev[1], "acc": acc}):
            if top in groups:
                groups[top].prev_amount_eur = Decimal(amount)
    total = sum((g.amount_eur for g in groups.values()), ZERO)
    for g in groups.values():
        g.kids.sort(key=lambda k: k.amount_eur, reverse=True)
        g.pct = int((g.amount_eur / total * 100).quantize(Decimal("1"), ROUND_HALF_UP)) if total > 0 else 0
        g.pct = max(0, min(100, g.pct))
        if prev and g.prev_amount_eur is None:
            g.prev_amount_eur = ZERO
    return sorted(groups.values(), key=lambda g: g.amount_eur, reverse=True)


def _look(type_: str, amount: Decimal, kind: str | None, from_acc: int, to_acc: int | None,
          filter_acc: int | None) -> tuple[str, str, bool]:
    """(sign, tone, counts) of one row. Amounts are stored positive except openings and revaluations."""
    excluded = kind == "excluded"
    if type_ == "expense":
        return "−", "neutral" if excluded else "expense", not excluded
    if type_ == "income":
        return "+", "neutral" if excluded else "income", not excluded
    if type_ == "refund":
        return "+", "neutral" if excluded else "refund", not excluded
    if type_ == "transfer":
        if filter_acc is None:
            return "", "transfer", False
        return ("−" if from_acc == filter_acc else "+"), "transfer", False
    return ("−" if amount < 0 else "+"), "neutral", False          # opening, revaluation


def plain(column: str) -> str:
    """Fixed SQL that makes text easy to compare: small letters, and "ё" is the same letter as "е"."""
    return f"translate(lower({column}), 'ё', 'е')"


def like_pattern(text: str) -> str:
    """What the user typed, as a "contains" pattern: %, _ and \\ are ordinary characters here."""
    typed = text.strip().lower().replace("ё", "е").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{typed}%"


def amount_typed(text: str) -> tuple[Decimal, Decimal] | None:
    """An amount typed into the search: "12,50" or "€ 12.5" means exactly that, "12" means 12.00 to 12.99."""
    m = re.fullmatch(r"[€$]?\s*(\d{1,9})(?:[.,](\d{1,2}))?\s*[€$]?", text.strip())
    if not m:
        return None
    if m[2] is None:
        return Decimal(m[1]), Decimal(m[1]) + Decimal("0.99")
    exact = Decimal(f"{m[1]}.{m[2]}")
    return exact, exact


def row_filter(start: date, end: date, acc: int | None, text: str | None = None, category_id: int | None = None,
               everything: bool = False, type_: str | None = None) -> tuple[str, dict]:
    """(WHERE conditions, their values) for records t with category c and its parent p. Over all accounts the work
    account's own records are left out, unless `everything` (search looks everywhere)."""
    where = ("t.status = 'active' AND t.occurred_at::date BETWEEN %(start)s AND %(end)s "
             "AND (%(acc)s::int IS NULL OR t.account_id = %(acc)s OR t.to_account_id = %(acc)s) "
             "AND (%(acc)s::int IS NOT NULL OR %(everything)s OR t.type = 'transfer' "
             "     OR t.account_id NOT IN (SELECT id FROM accounts WHERE kind = 'work')) "
             "AND (%(cat)s::int IS NULL OR c.id = %(cat)s OR c.parent_id = %(cat)s) "
             "AND (%(type)s::text IS NULL OR t.type = %(type)s) ")
    params = {"start": start, "end": end, "acc": acc, "cat": category_id, "everything": everything, "type": type_}
    if text and text.strip():
        fields = " OR ".join(f"{plain(f)} LIKE %(like)s" for f in ("t.merchant", "t.context", "t.note", "c.name", "p.name"))
        price = amount_typed(text) if everything else None
        if price:                                  # "12,50" also finds that amount, on the record or on a product
            fields += (" OR t.amount BETWEEN %(low)s AND %(high)s OR t.amount_eur BETWEEN %(low)s AND %(high)s OR EXISTS "
                       "(SELECT 1 FROM items i WHERE i.transaction_id = t.id AND i.price_eur BETWEEN %(low)s AND %(high)s)")
            params["low"], params["high"] = price
        where += (f"AND ({fields} OR EXISTS (SELECT 1 FROM items i WHERE i.transaction_id = t.id "
                  f"AND ({plain('i.name_raw')} LIKE %(like)s OR {plain('i.name_clean')} LIKE %(like)s))) ")
        params["like"] = like_pattern(text)
    return where, params


def _rows(conn: psycopg.Connection, start: date, end: date, acc: int | None, limit: int,
          text: str | None = None, category_id: int | None = None, everything: bool = False,
          type_: str | None = None) -> tuple[list[TxRow], bool]:
    where, params = row_filter(start, end, acc, text, category_id, everything, type_)
    return select_rows(conn, where, params, acc, limit)


def select_rows(conn: psycopg.Connection, where: str, params: dict, acc: int | None, limit: int,
                order: str = "t.occurred_at DESC, t.id DESC") -> tuple[list[TxRow], bool]:
    """The list rows for a condition. `where` and `order` are fixed pieces of SQL from our code; data goes in params."""
    rows = conn.execute(
        "SELECT t.id, t.occurred_at, t.occurred_at::date, t.type, "
        "       CASE WHEN %(acc)s::int IS NULL THEN t.amount_eur WHEN t.to_account_id = %(acc)s THEN t.to_amount "
        "            ELSE t.amount END, t.account_id, t.to_account_id,"
        "       a.name, ta.name, c.name, p.name, c.kind, t.merchant, t.context, t.note, t.tags, t.units, t.unit,"
        "       (SELECT count(*) FROM items i WHERE i.transaction_id = t.id), "
        "       (SELECT string_agg(COALESCE(i.name_clean, i.name_raw), ', ' ORDER BY i.id) FROM items i "
        "        WHERE i.transaction_id = t.id), t.amount, a.currency "
        "FROM transactions t JOIN accounts a ON a.id = t.account_id "
        "LEFT JOIN accounts ta ON ta.id = t.to_account_id LEFT JOIN categories c ON c.id = t.category_id "
        "LEFT JOIN categories p ON p.id = c.parent_id "
        f"WHERE {where}"
        f"ORDER BY {order} LIMIT %(limit)s", {**params, "acc": acc, "limit": limit + 1}).fetchall()
    out = []
    for r in rows[:limit]:
        (tid, when, day, type_, amount, from_acc, to_acc, account, to_account, category, parent, kind,
         merchant, context, note, tags, units, unit, items_count, items_text, own, own_currency) = r
        sign, tone, counts = _look(type_, amount, kind, from_acc, to_acc, acc)
        out.append(TxRow(id=tid, occurred_at=when, day=day, type=type_, amount_eur=abs(amount), sign=sign,
                         tone=tone, counts=counts, account=account, to_account=to_account, category=category,
                         parent=parent, merchant=merchant, context=context, original_note=note,
                         tags=list(tags or []), units=units, unit=unit, items_count=items_count,
                         items_text=items_text, own_amount=abs(own), own_currency=own_currency))
    return out, len(rows) > limit


def _hero(conn: psycopg.Connection, accounts: list, acc: int | None, acc_name: str | None,
          total: Decimal) -> Hero:
    """Money you have now. One account: in its own currency (coins: their value). All: euros, coins included."""
    if acc is not None:
        a = next((x for x in accounts if x.id == acc), None) or \
            next((x for x in list_accounts(conn, include_archived=True) if x.id == acc), None)
        if a is None:
            return Hero(label=acc_name, balance_eur=None, accounts_count=1)
        if a.unit not in CURRENCIES:
            return Hero(label=acc_name, balance_eur=a.value, accounts_count=1, coins_value_eur=a.value_eur,
                        currency=a.currency, coins=[CoinHolding(account=a.name, units=a.balance_units, unit=a.unit)])
        return Hero(label=acc_name, balance_eur=a.balance, accounts_count=1, currency=a.currency)
    coins = [a for a in accounts if a.unit not in CURRENCIES]
    coins_value = sum((a.value_eur or ZERO for a in coins), ZERO) if coins else None
    return Hero(label="All accounts", balance_eur=total, accounts_count=len(accounts) - len(coins),
                coins_value_eur=coins_value,
                coins=[CoinHolding(account=a.name, units=a.balance_units or ZERO, unit=a.unit)
                       for a in coins if a.value_eur is None])


def _safe_to_spend(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, accounts: list,
                   acc: int | None) -> SafeToSpend | None:
    """Only for the overview or the daily-spending account itself. The user's own daily plan wins; without one,
    the plan is the balance spread over the days left (today included), so the month ends at 0."""
    default = next((a for a in accounts if a.is_default_expense and a.unit == "EUR"), None)   # euro accounts only
    if default is None or (acc is not None and acc != default.id):
        return None
    try:
        f = forecast_service.forecast_month(conn, tz, now, default.name)
    except UserError:
        return None
    days = f.days_left + 1                       # today included
    today = now.astimezone(tz).date()
    spent_today = Decimal(conn.execute(
        "SELECT COALESCE(sum(amount_eur), 0) FROM v_spending WHERE account_id = %s AND category_kind = 'regular' "
        "AND day = %s", (default.id, today)).fetchone()[0])
    # Today's plan: the balance as it was before today's everyday spending (so that spending isn't counted
    # twice), minus planned payments still due this month (that money is already promised), ÷ days left.
    planned = plans_service.planned_left(conn, default.id, today)
    calculated = max(ZERO, ((f.balance_eur + spent_today - planned) / days).quantize(CENT, ROUND_HALF_UP))
    plan = default.daily_plan_eur or calculated
    return SafeToSpend(account=f.account, balance_eur=f.balance_eur, days_left=days, per_day_eur=plan,
                       is_custom=default.daily_plan_eur is not None, calculated_per_day_eur=calculated,
                       avg_per_day_eur=f.avg_per_day_eur, spent_today_eur=spent_today,
                       left_today_eur=max(ZERO, plan - spent_today), on_track=f.avg_per_day_eur <= plan,
                       days_of_data=f.days_of_data, planned_left_eur=planned)


def _mark_days(conn: psycopg.Connection, days: list[DayTotal], safe: SafeToSpend | None, accounts: list,
               start: date, end: date) -> None:
    """Adds everyday spending on the daily-spending account to each day, and how far it went above the plan.
    Only regular spending counts: rent or a big one-off isn't "a day above plan"."""
    if safe is None:
        return
    default = next(a for a in accounts if a.name == safe.account)
    daily = dict(conn.execute(
        "SELECT day, sum(amount_eur) FROM v_spending WHERE account_id = %s AND category_kind = 'regular' "
        "AND day BETWEEN %s AND %s GROUP BY day", (default.id, start, end)).fetchall())
    for d in days:
        amount = Decimal(daily.get(d.day, ZERO))
        d.daily_eur = amount
        if amount > safe.per_day_eur:
            d.above_plan_by_eur = amount - safe.per_day_eur


def _quick(conn: psycopg.Connection, today: date) -> list[str]:
    """The spending categories used most in the last 60 days, topped up with others A–Z."""
    used = [r[0] for r in conn.execute(
        "SELECT c.name FROM transactions t JOIN categories c ON c.id = t.category_id "
        "WHERE t.status = 'active' AND t.type = 'expense' AND c.is_active AND c.kind <> 'excluded' "
        "AND c.side <> 'income' "
        "AND t.occurred_at::date > %s GROUP BY c.name ORDER BY count(*) DESC, c.name LIMIT %s",
        (today - timedelta(days=QUICK_WINDOW_DAYS), QUICK_COUNT))]
    if len(used) < QUICK_COUNT:
        for (name,) in conn.execute(
                "SELECT name FROM categories c WHERE is_active AND kind <> 'excluded' AND side <> 'income' "
                "AND NOT EXISTS (SELECT 1 FROM categories k WHERE k.parent_id = c.id AND k.is_active) "
                "ORDER BY lower(name)"):
            if name not in used:
                used.append(name)
            if len(used) == QUICK_COUNT:
                break
    return used


KIND_ORDER = {"work": 0, "spending": 1, "savings": 2, "other": 3, "investment": 4}


def folder_of(a) -> str | None:
    """Investment accounts sit in an "Investments" folder unless the user put them in another one."""
    return a.group_name or ("Investments" if a.kind == "investment" else None)


def _value_accounts(conn: psycopg.Connection, accounts: list, today: date) -> bool:
    """Fills each account's euro value for totals (dollars × today's rate, coins × live price) and the coins'
    value in their own currency. Returns False when something couldn't be valued (the total is then "≈")."""
    complete = True
    in_eur = coins_service.coin_values(accounts, "EUR")
    in_usd = coins_service.coin_values(accounts, "USD") if any(a.currency == "USD" for a in accounts) else {}
    rate = None
    if any(a.unit == "USD" for a in accounts):
        rate, exact = fx.rate_now(conn, today, "USD", "EUR")
        complete = complete and exact
    for a in accounts:
        if a.unit == "USD":
            a.balance_eur = (a.balance * rate).quantize(CENT, ROUND_HALF_UP) if rate is not None else None
            complete = complete and rate is not None
        elif a.unit not in CURRENCIES:
            a.value_eur = in_eur.get(a.name)
            a.value = (in_usd if a.currency == "USD" else in_eur).get(a.name)
            if a.balance_units and a.value_eur is None:
                complete = False
    return complete


def _account_groups(accounts: list) -> list[AccountGroup]:
    """Folders with their totals (coins at live price). Folders come after the single accounts in the app."""
    groups: dict[str, AccountGroup] = {}
    for a in accounts:
        name = folder_of(a)
        if name:
            g = groups.setdefault(name, AccountGroup(name=name, total_eur=ZERO, accounts=[]))
            g.accounts.append(a.name)
            g.total_eur += (a.balance_eur if a.unit in CURRENCIES else a.value_eur) or ZERO
    return sorted(groups.values(), key=lambda g: (g.name != "Investments", g.name.lower()))


def dashboard(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, date_from: str | None = None,
              date_to: str | None = None, account: str | None = None, limit: int = DEFAULT_LIMIT,
              text: str | None = None, category: str | None = None) -> DashboardOut:
    """text / category narrow only the list (search, "show records" of a category); totals stay for the period."""
    today = now.astimezone(tz).date()
    start, end = period(date_from, date_to, today)
    asked_start = start                    # notes follow the period asked for, even before the first record
    acc, acc_name = _account(conn, account)
    first = conn.execute(
        "SELECT min(occurred_at)::date FROM transactions WHERE status = 'active' "
        "AND (%(acc)s::int IS NULL OR account_id = %(acc)s OR to_account_id = %(acc)s)", {"acc": acc}).fetchone()[0]
    from_the_beginning = first is not None and start <= first
    if first and start < first <= end:
        start = first                      # "all time" begins at the first record (of this account)
    prev = None if from_the_beginning else previous_period(start, end)   # nothing recorded before to compare
    if prev and first and prev[0] < first:
        prev = None                        # tracking started inside that stretch: a comparison would mislead
    limit = max(1, min(limit, MAX_LIMIT))

    spending, income = _totals(conn, start, end, acc)
    returned, borrowed = _loans(conn, start, end, acc)
    prev_spending, prev_income = _totals(conn, prev[0], prev[1], acc) if prev else (None, None)
    month_bucket = (end - start).days > MONTH_BUCKET_AFTER_DAYS
    category_id = None
    if category:
        row = conn.execute("SELECT id FROM categories WHERE lower(name) = lower(%s)", (category.strip(),)).fetchone()
        if not row:
            raise UserError("unknown_category", f'No category called "{category}".')
        category_id = row[0]
    transactions, has_more = _rows(conn, start, end, acc, limit, text, category_id)
    notes = (notes_service.list_notes(conn, acc_name, asked_start.isoformat(), end.isoformat(), text).notes
             if acc is not None or (text and text.strip()) else [])
    accounts = list_accounts(conn)
    complete = _value_accounts(conn, accounts, today)
    accounts.sort(key=lambda a: (KIND_ORDER.get(a.kind, 3), a.sort_order, a.name.lower()))   # work, main, savings…
    total = sum(((a.balance_eur if a.unit in CURRENCIES else a.value_eur) or ZERO for a in accounts), ZERO)
    for a in accounts:                       # where the money is, in % of all of it
        here = (a.balance_eur if a.unit in CURRENCIES else a.value_eur) or ZERO
        a.share_pct = int((here / total * 100).quantize(Decimal("1"), ROUND_HALF_UP)) if total > 0 else 0
    folders = _account_groups(accounts)
    for g in folders:
        g.share_pct = int((g.total_eur / total * 100).quantize(Decimal("1"), ROUND_HALF_UP)) if total > 0 else 0
    safe = _safe_to_spend(conn, tz, now, accounts, acc)
    days = _per_day(conn, start, end, acc, month=False)
    for day, back in returned.items():                     # the list headers and the calendar say "received", like the card
        shown = next((x for x in days if x.day == day), None)
        if shown is None:
            shown = DayTotal(day=day, spent_eur=ZERO, income_eur=ZERO)
            days.append(shown)
        shown.income_eur += back
    days.sort(key=lambda x: x.day)
    _mark_days(conn, days, safe, accounts, start, end)

    return DashboardOut(
        today=today, date_from=start, date_to=end, account=acc_name,
        hero=_hero(conn, accounts, acc, acc_name, total), safe_to_spend=safe,
        spending_eur=spending, income_eur=income, received_eur=income + sum(returned.values(), ZERO), borrowed_eur=borrowed,
        prev_from=prev[0] if prev else None, prev_to=prev[1] if prev else None,
        prev_spending_eur=prev_spending, prev_income_eur=prev_income,
        days=days,
        bucket="month" if month_bucket else "day", series=_per_day(conn, start, end, acc, month=month_bucket),
        spending_groups=_groups(conn, "v_spending", start, end, prev, acc),
        income_groups=_groups(conn, INCOME, start, end, prev, acc),
        transactions=transactions, has_more=has_more, quick_categories=_quick(conn, today),
        accounts=accounts, account_groups=folders, total_eur=total, total_complete=complete, notes=notes,
        trash_count=conn.execute(f"SELECT count(*) FROM transactions t WHERE {IN_TRASH}").fetchone()[0],
        notes_count=notes_service.count_notes(conn, acc) if acc is not None else 0,
        currency=next((a.currency for a in accounts if a.id == acc), "EUR") if acc is not None else "EUR",
        categories=build_context(fetch_categories(conn), tz, now).categories,
    )
