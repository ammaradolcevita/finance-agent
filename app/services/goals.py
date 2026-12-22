"""Monthly goals per account, and the work account's numbers.

Goal types (one month each, so earlier months stay as an archive):
- avoid:    "days without X". I tick the days I went without it; any other day is just a normal day (no marks,
            no judging words, on purpose). Streak = ticked days in a row up to today (today may still be open).
- limit:    spend at most target_eur this month, in one category (with its subcategories) or all everyday spending.
- no_spend: at least target_days days without any spending (days that are over: up to yesterday).
- profit:   work account: result = income − losses + value updates this month, against target_eur or
            target_pct of the balance at the start of the month.
All numbers are calculated here; the page only draws them.
"""

import calendar
from datetime import date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import DayTotal, GoalChangeOut, GoalMonth, GoalOut, GoalsOut, WorkMonth, WorkOut
from app.services.accounts import balance_at
from app.services.audit import log_change

TYPES = ("avoid", "limit", "no_spend", "profit")
ZERO = Decimal("0")
CENT = Decimal("0.01")


def _month(text: str | None, today: date) -> date:
    if not text:
        return today.replace(day=1)
    try:
        return date.fromisoformat(text[:7] + "-01")
    except ValueError as e:
        raise UserError("invalid_month", "The month must be YYYY-MM.") from e


def _month_end(m: date) -> date:
    return date(m.year, m.month, calendar.monthrange(m.year, m.month)[1])


def _account(conn: psycopg.Connection, name: str) -> tuple[int, str, str]:
    row = conn.execute("SELECT id, name, kind FROM accounts WHERE lower(name) = lower(%s)", (name.strip(),)).fetchone()
    if not row:
        raise UserError("unknown_account", f'No account called "{name}". Use the exact name.')
    return row


def result_eur(conn: psycopg.Connection, account_id: int, start: date, end: date) -> Decimal:
    """Work result, in the account's own currency: income − spending (loans excluded) + value updates."""
    p = {"a": account_id, "s": start, "e": end}
    inc = conn.execute("SELECT COALESCE(sum(amount), 0) FROM v_income WHERE account_id = %(a)s "
                       "AND day BETWEEN %(s)s AND %(e)s", p).fetchone()[0]
    out = conn.execute("SELECT COALESCE(sum(amount), 0) FROM v_spending WHERE account_id = %(a)s "
                       "AND day BETWEEN %(s)s AND %(e)s", p).fetchone()[0]
    rev = conn.execute("SELECT COALESCE(sum(amount), 0) FROM transactions WHERE account_id = %(a)s "
                       "AND type = 'revaluation' AND status = 'active' AND occurred_at::date BETWEEN %(s)s AND %(e)s",
                       p).fetchone()[0]
    return Decimal(inc) - Decimal(out) + Decimal(rev)


def _streaks(held: set[date], month: date, today: date) -> tuple[int, int]:
    best = run = 0
    d = month
    while d <= min(today, _month_end(month)):
        run = run + 1 if d in held else 0
        best = max(best, run)
        d += timedelta(days=1)
    cur, d = 0, min(today, _month_end(month))
    if d == today and d not in held:
        d -= timedelta(days=1)                   # today isn't over: the streak still counts up to yesterday
    while d >= month and d in held:
        cur += 1
        d -= timedelta(days=1)
    return cur, best


def _goal(conn: psycopg.Connection, r: tuple, tz: ZoneInfo, today: date) -> GoalOut:
    (gid, aid, account, month, type_, title, emoji, cat_id, category, t_eur, t_pct, t_days) = r
    end = _month_end(month)
    last = min(end, today)
    g = GoalOut(id=gid, account=account, month=month, type=type_, title=title, emoji=emoji, category=category,
                target_eur=t_eur, target_pct=t_pct, target_days=t_days, pct=0, done=False)
    if type_ == "avoid":
        g.held_days = [d for (d,) in conn.execute(
            "SELECT day FROM goal_days WHERE goal_id = %s AND held ORDER BY day", (gid,))]
        g.streak, g.best_streak = _streaks(set(g.held_days), month, today)
        g.pct = int(len(g.held_days) * 100 / ((end - month).days + 1))
        g.done = bool(t_days) and len(g.held_days) >= t_days
    elif type_ == "limit":
        if cat_id:
            spent = conn.execute(
                "SELECT COALESCE(sum(amount), 0) FROM v_spending WHERE account_id = %s AND day BETWEEN %s AND %s "
                "AND (category_id = %s OR category_id IN (SELECT id FROM categories WHERE parent_id = %s))",
                (aid, month, end, cat_id, cat_id)).fetchone()[0]
        else:
            spent = conn.execute(
                "SELECT COALESCE(sum(amount), 0) FROM v_spending WHERE account_id = %s AND day BETWEEN %s AND %s "
                "AND category_kind = 'regular'", (aid, month, end)).fetchone()[0]
        g.progress_eur = Decimal(spent)
        g.pct = int((g.progress_eur / t_eur * 100).quantize(Decimal("1"), ROUND_HALF_UP))
        g.done = g.progress_eur <= t_eur
        days_left = (end - today).days + 1 if month <= today <= end else 0
        if days_left:
            g.per_day_left_eur = max(ZERO, ((t_eur - g.progress_eur) / days_left).quantize(CENT, ROUND_HALF_UP))
    elif type_ == "no_spend":
        spent_days = {d for (d,) in conn.execute(
            "SELECT day FROM v_spending WHERE account_id = %s AND day BETWEEN %s AND %s GROUP BY day "
            "HAVING sum(amount) > 0", (aid, month, end))}
        over = min(end, today - timedelta(days=1))
        g.days_counted = sum(1 for i in range((over - month).days + 1)
                             if month + timedelta(days=i) not in spent_days) if over >= month else 0
        g.pct = int(g.days_counted * 100 / t_days)
        g.done = g.days_counted >= t_days
    else:  # profit
        g.progress_eur = result_eur(conn, aid, month, end)
        target = t_eur
        if t_pct is not None:
            start_balance, _ = balance_at(conn, aid, datetime.combine(month, time.min, tzinfo=tz))
            target = (start_balance * t_pct / 100).quantize(CENT, ROUND_HALF_UP)
            g.target_amount_eur = target
        g.pct = int((g.progress_eur / target * 100).quantize(Decimal("1"), ROUND_HALF_UP)) if target and target > 0 else 0
        g.done = target is not None and g.progress_eur >= target
    return g


GOAL_SELECT = ("SELECT g.id, g.account_id, a.name, g.month, g.type, g.title, g.emoji, g.category_id, c.name, "
               "g.target_eur, g.target_pct, g.target_days FROM goals g JOIN accounts a ON a.id = g.account_id "
               "LEFT JOIN categories c ON c.id = g.category_id ")


def list_goals(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, account: str, month: str | None = None) -> GoalsOut:
    today = now.astimezone(tz).date()
    aid, name, _ = _account(conn, account)
    m = _month(month, today)
    rows = conn.execute(GOAL_SELECT + "WHERE g.account_id = %s AND g.month = %s AND g.status = 'active' ORDER BY g.id",
                        (aid, m)).fetchall()
    history = []
    for (hm,) in conn.execute("SELECT DISTINCT month FROM goals WHERE account_id = %s AND status = 'active' "
                              "AND month <> %s ORDER BY month DESC LIMIT 24", (aid, m)):
        gs = [_goal(conn, r, tz, today) for r in conn.execute(
            GOAL_SELECT + "WHERE g.account_id = %s AND g.month = %s AND g.status = 'active'", (aid, hm))]
        history.append(GoalMonth(month=hm, total=len(gs), done=sum(g.done for g in gs)))
    cur = conn.execute("SELECT currency FROM accounts WHERE id = %s", (aid,)).fetchone()[0]
    return GoalsOut(account=name, month=m, today=today, currency=cur, goals=[_goal(conn, r, tz, today) for r in rows], history=history)


GOAL_FIELDS = ("title", "emoji", "category_id", "target_eur", "target_pct", "target_days")


def save_goal(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, *, goal_id: int | None = None,
              account: str | None = None, month: str | None = None, type: str | None = None,
              title: str | None = None, emoji: str | None = None, category: str | None = None,
              target_eur: Decimal | None = None, target_pct: Decimal | None = None,
              target_days: int | None = None, remove: bool = False) -> GoalChangeOut:
    today = now.astimezone(tz).date()
    if goal_id is not None:
        old = conn.execute("SELECT account_id, month, type, title, emoji, category_id, target_eur, target_pct, "
                           "target_days, status FROM goals WHERE id = %s", (goal_id,)).fetchone()
        if not old or old[9] == "removed":
            raise UserError("not_found", f"There is no goal #{goal_id}.")
        if remove:
            conn.execute("UPDATE goals SET status = 'removed' WHERE id = %s", (goal_id,))
            log_change(conn, "goal", goal_id, "remove", {"title": old[3]})
            return GoalChangeOut(message=f'Removed the goal "{old[3]}".')
        aid, m, type_ = old[0], old[1], old[2]
        title = " ".join(title.split()) if title is not None else old[3]
        emoji = (emoji.strip() or None) if emoji is not None else old[4]
        cat_id = old[5]
        t_eur = target_eur if target_eur is not None else old[6]
        t_pct = target_pct if target_pct is not None else old[7]
        if target_eur is not None:
            t_pct = None
        if target_pct is not None:
            t_eur = None
        t_days = target_days if target_days is not None else old[8]
    else:
        if remove:
            raise UserError("not_found", "Give goal_id to remove a goal.")
        if not account:
            raise UserError("unknown_account", "Which account is the goal for?")
        aid, _, kind = _account(conn, account)
        m = _month(month, today)
        type_ = (type or ("profit" if kind == "work" else "avoid")).lower()
        if type_ not in TYPES:
            raise UserError("invalid_type", "type must be avoid, limit, no_spend or profit.")
        title = " ".join((title or "").split())
        emoji = (emoji or "").strip() or None
        cat_id = None
        t_eur, t_pct, t_days = target_eur, target_pct, target_days
        if not title:
            title = {"profit": "Monthly profit", "limit": "Spending limit", "no_spend": "No-spend days"}.get(type_, "")
    if category is not None:
        cat_id = None
        if category.strip():
            row = conn.execute("SELECT id FROM categories WHERE lower(name) = lower(%s)", (category.strip(),)).fetchone()
            if not row:
                raise UserError("unknown_category", f'No category called "{category}".')
            cat_id = row[0]
    if not title or len(title) > 60:
        raise UserError("invalid_title", "Give the goal a short name (up to 60 characters), e.g. 'No chips'.")
    if type_ == "limit" and (t_eur is None or t_eur <= 0):
        raise UserError("invalid_target", "A spending limit needs target_eur, e.g. 150.")
    if type_ == "no_spend" and not (t_days and 1 <= t_days <= 31):
        raise UserError("invalid_target", "How many days without spending? Give target_days (1–31).")
    if type_ == "profit" and (t_eur is None) == (t_pct is None):
        raise UserError("invalid_target", "A profit goal needs either target_eur (e.g. 500) or target_pct (e.g. 6).")
    for v in (t_eur, t_pct):
        if v is not None and (v <= 0 or v.as_tuple().exponent < -2):
            raise UserError("invalid_target", "Targets are positive numbers with at most 2 decimals.")
    if type_ != "limit" and type_ != "profit":
        t_eur = None
    if type_ != "profit":
        t_pct = None
    if type_ not in ("no_spend", "avoid"):
        t_days = None                        # avoid: an optional aim, e.g. 20 days in the month

    if goal_id is not None:
        conn.execute("UPDATE goals SET title = %s, emoji = %s, category_id = %s, target_eur = %s, target_pct = %s, "
                     "target_days = %s WHERE id = %s", (title, emoji, cat_id, t_eur, t_pct, t_days, goal_id))
        before = dict(zip(GOAL_FIELDS, (old[3], old[4], old[5], old[6], old[7], old[8])))
        after = dict(zip(GOAL_FIELDS, (title, emoji, cat_id, t_eur, t_pct, t_days)))
        log_change(conn, "goal", goal_id, "update", {k: v for k, v in before.items() if after[k] != v},
                   {k: v for k, v in after.items() if before[k] != v})
        msg = f'Changed the goal "{title}".'
    else:
        goal_id = conn.execute(
            "INSERT INTO goals (account_id, month, type, title, emoji, category_id, target_eur, target_pct, target_days) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (aid, m, type_, title, emoji, cat_id, t_eur, t_pct, t_days)).fetchone()[0]
        log_change(conn, "goal", goal_id, "create", {}, {"title": title, "month": m, "type": type_})
        msg = f'New goal for {m:%B}: "{title}".'
    row = conn.execute(GOAL_SELECT + "WHERE g.id = %s", (goal_id,)).fetchone()
    return GoalChangeOut(goal=_goal(conn, row, tz, today), message=msg)


def mark_day(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, goal_id: int, day: str | None,
             done: bool) -> GoalChangeOut:
    """done: true = a day without it (ticked), false = untick. Only days of the goal's month, up to today."""
    held = True if done else None
    today = now.astimezone(tz).date()
    try:
        d = date.fromisoformat(day) if day else today
    except ValueError as e:
        raise UserError("invalid_date", "The day must be YYYY-MM-DD.") from e
    row = conn.execute("SELECT type, month, status, title FROM goals WHERE id = %s", (goal_id,)).fetchone()
    if not row or row[2] != "active":
        raise UserError("not_found", f"There is no goal #{goal_id}.")
    if row[0] != "avoid":
        raise UserError("invalid_type", "Only 'days without…' goals are ticked by hand; the others count themselves.")
    if not (row[1] <= d <= _month_end(row[1])) or d > today:
        raise UserError("invalid_date", "Pick a day of the goal's month, up to today.")
    conn.execute("INSERT INTO goal_days (goal_id, day, held) VALUES (%s, %s, %s) "
                 "ON CONFLICT (goal_id, day) DO UPDATE SET held = EXCLUDED.held", (goal_id, d, held))
    log_change(conn, "goal", goal_id, "tick" if done else "untick", {}, {"day": d})
    g = _goal(conn, conn.execute(GOAL_SELECT + "WHERE g.id = %s", (goal_id,)).fetchone(), tz, today)
    return GoalChangeOut(goal=g, message="Ticked." if done else "Unticked.")


def copy_goals(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, account: str) -> GoalsOut:
    """Starts this month with last month's goals (same names and targets; ticks start empty)."""
    today = now.astimezone(tz).date()
    aid, name, _ = _account(conn, account)
    m = today.replace(day=1)
    if conn.execute("SELECT 1 FROM goals WHERE account_id = %s AND month = %s AND status = 'active'", (aid, m)).fetchone():
        raise UserError("exists", "This month already has goals.")
    prev = conn.execute("SELECT max(month) FROM goals WHERE account_id = %s AND month < %s AND status = 'active'",
                        (aid, m)).fetchone()[0]
    if not prev:
        raise UserError("not_found", "There are no earlier goals to repeat.")
    copied = conn.execute("INSERT INTO goals (account_id, month, type, title, emoji, category_id, target_eur, target_pct, "
                 "target_days) SELECT account_id, %s, type, title, emoji, category_id, target_eur, target_pct, "
                 "target_days FROM goals WHERE account_id = %s AND month = %s AND status = 'active' ORDER BY id "
                 "RETURNING id, title", (m, aid, prev)).fetchall()
    for new_id, title in copied:
        log_change(conn, "goal", new_id, "create", {}, {"title": title, "month": m, "copied_from": prev})
    return list_goals(conn, tz, now, name)


def work(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, account: str, start: date, end: date) -> WorkOut:
    """The work account's numbers for a period: result, good and bad days, and the last 12 months."""
    today = now.astimezone(tz).date()
    aid, name, _ = _account(conn, account)
    daily: dict[date, Decimal] = {}
    for view, sign in (("v_income", 1), ("v_spending", -1)):          # our own view names
        for d, amount in conn.execute(f"SELECT day, sum(amount) FROM {view} WHERE account_id = %s "
                                      f"AND day BETWEEN %s AND %s GROUP BY day", (aid, start, end)):
            daily[d] = daily.get(d, ZERO) + sign * Decimal(amount)
    days = [DayTotal(day=d, spent_eur=-v if v < 0 else ZERO, income_eur=v if v > 0 else ZERO)
            for d, v in sorted(daily.items()) if v != 0]
    best = max(days, key=lambda x: x.income_eur - x.spent_eur, default=None)
    worst = min(days, key=lambda x: x.income_eur - x.spent_eur, default=None)
    active = [v for v in daily.values() if v != 0]
    months = []
    m = today.replace(day=1)
    for i in range(11, -1, -1):
        y, mo = divmod(m.month - 1 - i, 12)
        ms = date(m.year + y, mo + 1, 1)
        target = conn.execute("SELECT target_eur, target_pct FROM goals WHERE account_id = %s AND month = %s "
                              "AND type = 'profit' AND status = 'active' ORDER BY id LIMIT 1", (aid, ms)).fetchone()
        t = None
        if target:
            if target[0] is not None:
                t = target[0]
            else:
                bal, _ = balance_at(conn, aid, datetime.combine(ms, time.min, tzinfo=tz))
                t = (bal * target[1] / 100).quantize(CENT, ROUND_HALF_UP)
        months.append(WorkMonth(month=ms, result_eur=result_eur(conn, aid, ms, _month_end(ms)), target_eur=t))
    goal_row = conn.execute(GOAL_SELECT + "WHERE g.account_id = %s AND g.month = %s AND g.type = 'profit' "
                            "AND g.status = 'active' ORDER BY g.id LIMIT 1", (aid, m)).fetchone()
    cur = conn.execute("SELECT currency FROM accounts WHERE id = %s", (aid,)).fetchone()[0]
    return WorkOut(account=name, currency=cur, date_from=start, date_to=end, result_eur=result_eur(conn, aid, start, end),
                   profit_days=sum(1 for v in active if v > 0), loss_days=sum(1 for v in active if v < 0),
                   best_day=best if best and best.income_eur > 0 else None,
                   worst_day=worst if worst and worst.spent_eur > 0 else None,
                   avg_per_active_day_eur=(sum(active, ZERO) / len(active)).quantize(CENT, ROUND_HALF_UP) if active else None,
                   months=months, goal=_goal(conn, goal_row, tz, today) if goal_row else None)
