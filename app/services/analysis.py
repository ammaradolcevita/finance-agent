"""analysis_context: everything Claude needs to analyse a period, in ONE answer, with every piece of text
labelled by what it belongs to.

- facts: calculated here by code (totals, per category), never by the model;
- transactions: each purchase/income with ITS OWN products and extra context (purchase_context) or older text;
- account_notes: the user's notes about an account, in their own list, each with its scope and how far it
  overlaps the period;
- coverage: how many purchases have extra context, so a pattern is never built from one or two of them.
"""

from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import (AnalysisCategory, AnalysisCoverage, AnalysisFacts, AnalysisItem, AnalysisNote, AnalysisOut,
                        AnalysisTx)
from app.services import notes as notes_service

MAX_TRANSACTIONS = 300
MAX_DAYS = 400


def _day(text: str | None, default: date, label: str) -> date:
    if not text:
        return default
    try:
        return date.fromisoformat(text)
    except ValueError as e:
        raise UserError("invalid_date", f"{label} must be YYYY-MM-DD.") from e


def _account_id(conn: psycopg.Connection, name: str) -> tuple[int, str]:
    row = conn.execute("SELECT id, name FROM accounts WHERE lower(name) = lower(%s)", (name.strip(),)).fetchone()
    if not row:
        raise UserError("unknown_account", f'No account called "{name}". Use the exact name.')
    return row[0], row[1]


def overlap(note_from: date | None, note_to: date | None, start: date, end: date) -> str:
    if note_from is None:
        return "no_dates"
    return "full" if start <= note_from and note_to <= end else "partial"


def analysis_context(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, date_from: str | None = None,
                     date_to: str | None = None, account: str | None = None) -> AnalysisOut:
    today = now.astimezone(tz).date()
    start = _day(date_from, today.replace(day=1), "date_from")
    end = _day(date_to, today, "date_to")
    if end < start:
        raise UserError("invalid_period", "The period ends before it starts.")
    if (end - start).days > MAX_DAYS:
        raise UserError("period_too_long", f"Ask for at most {MAX_DAYS} days at once (e.g. one month or a quarter).")
    acc_id, acc_name = _account_id(conn, account) if account else (None, None)
    p = {"start": start, "end": end, "acc": acc_id}
    acc_filter = "(%(acc)s::int IS NULL OR account_id = %(acc)s)"

    # facts, by code (the same views run_query reads)
    spent = conn.execute(f"SELECT COALESCE(sum(amount_eur), 0) FROM v_spending WHERE day BETWEEN %(start)s AND "
                         f"%(end)s AND {acc_filter}", p).fetchone()[0]
    income = conn.execute(f"SELECT COALESCE(sum(amount_eur), 0) FROM v_income WHERE day BETWEEN %(start)s AND "
                          f"%(end)s AND {acc_filter}", p).fetchone()[0]
    saved = conn.execute(f"SELECT COALESCE(sum(discount_eur), 0) FROM v_items WHERE day BETWEEN %(start)s AND "
                         f"%(end)s AND {acc_filter}", p).fetchone()[0]
    by_cat = [AnalysisCategory(category=r[0], amount_eur=r[1], count=r[2]) for r in conn.execute(
        f"SELECT top_category, sum(amount_eur), count(*) FROM v_spending WHERE day BETWEEN %(start)s AND %(end)s "
        f"AND {acc_filter} GROUP BY top_category ORDER BY sum(amount_eur) DESC, top_category", p)]

    # every purchase, refund and income, each with only its own text
    rows = conn.execute(
        "SELECT t.id, t.occurred_at::date, t.type, a.name, c.name, COALESCE(pc.name, c.name), t.merchant, "
        "       t.amount_eur, t.context, t.note "
        "FROM transactions t JOIN accounts a ON a.id = t.account_id "
        "LEFT JOIN categories c ON c.id = t.category_id LEFT JOIN categories pc ON pc.id = c.parent_id "
        "WHERE t.status = 'active' AND t.type IN ('expense', 'refund', 'income') "
        "AND COALESCE(c.kind, 'regular') <> 'excluded' AND t.occurred_at::date BETWEEN %(start)s AND %(end)s "
        "AND (%(acc)s::int IS NULL OR t.account_id = %(acc)s) "
        "ORDER BY t.occurred_at DESC, t.id DESC LIMIT %(limit)s", dict(p, limit=MAX_TRANSACTIONS + 1)).fetchall()
    truncated = len(rows) > MAX_TRANSACTIONS
    rows = rows[:MAX_TRANSACTIONS]
    items: dict[int, list[AnalysisItem]] = {}
    for tid, name, qty, unit, price, discount in conn.execute(
            "SELECT transaction_id, COALESCE(name_clean, name_raw), quantity, quantity_unit, price_eur, discount_eur "
            "FROM items WHERE transaction_id = ANY(%s) ORDER BY id", ([r[0] for r in rows],)):
        items.setdefault(tid, []).append(AnalysisItem(name=name, quantity=qty, quantity_unit=unit, price=price,
                                                      discount=discount or None))
    txs = [AnalysisTx(id=r[0], day=r[1], type=r[2], account=r[3], category=r[4], top_category=r[5],
                      merchant=r[6], amount_eur=r[7], items=items.get(r[0], []), purchase_context=r[8],
                      original_note=r[9]) for r in rows]

    # the user's notes about accounts, in their own list
    found = notes_service.list_notes(conn, acc_name, start.isoformat(), end.isoformat(), limit=100).notes
    account_notes = [AnalysisNote(id=n.id, scope=n.scope, account=n.account, title=n.title, date_from=n.date_from,
                                  date_to=n.date_to, overlap=overlap(n.date_from, n.date_to, start, end),
                                  text=n.body) for n in found]

    coverage = AnalysisCoverage(transactions_total=len(txs),
                                with_purchase_context=sum(1 for t in txs if t.purchase_context),
                                with_original_note=sum(1 for t in txs if t.original_note),
                                with_items=sum(1 for t in txs if t.items))
    warnings = []
    if truncated:
        warnings.append(f"Only the newest {MAX_TRANSACTIONS} transactions are listed; the facts still cover the whole "
                        "period. Ask for a shorter period to see every one.")
    return AnalysisOut(period_from=start, period_to=end, account=acc_name,
                       facts=AnalysisFacts(spent_eur=Decimal(spent), income_eur=Decimal(income),
                                          saved_on_discounts_eur=Decimal(saved), by_category=by_cat),
                       transactions=txs, truncated=truncated, account_notes=account_notes, coverage=coverage,
                       server_warnings=warnings)
