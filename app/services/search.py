"""Search for the app: every record, narrowed by text or amount, account, period, and category or type, plus
suggestions while typing.

Suggestions are names that really exist in the user's records (products, places, categories), so an empty
list means "there is no such thing here". "ё" and "е" count as the same letter, capitals don't matter.
"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

import psycopg

from app.errors import UserError
from app.models import SearchOut, SearchSuggestion
from app.services.dashboard import ACC, _account, _col, _rows, like_pattern, plain, row_filter

MAX_SUGGESTIONS = 6
FROM = ("FROM transactions t LEFT JOIN categories c ON c.id = t.category_id "
        "LEFT JOIN categories p ON p.id = c.parent_id WHERE ")


def _day(value: str | None, default: date) -> date:
    try:
        return date.fromisoformat(value) if value else default
    except ValueError as e:
        raise UserError("invalid_date", "Dates must be YYYY-MM-DD.") from e


def _suggest(conn: psycopg.Connection, text: str, where: str, params: dict) -> list[SearchSuggestion]:
    """Names that contain the typed text, inside the chosen filters; those that start with it come first."""
    name = plain("x.name")                                             # fixed SQL around a fixed column
    rows = conn.execute(
        f"WITH f AS (SELECT t.id, t.merchant, c.name AS category {FROM}{where}) "
        f"SELECT x.kind, mode() WITHIN GROUP (ORDER BY x.name), count(DISTINCT x.id) FROM ("
        "  SELECT 'product' AS kind, COALESCE(i.name_clean, i.name_raw) AS name, f.id FROM f JOIN items i ON i.transaction_id = f.id"
        "  UNION ALL SELECT 'place', f.merchant, f.id FROM f WHERE f.merchant IS NOT NULL"
        "  UNION ALL SELECT 'category', f.category, f.id FROM f WHERE f.category IS NOT NULL) x "
        f"WHERE {name} LIKE %(find)s GROUP BY x.kind, {name} "
        f"ORDER BY ({name} LIKE %(begin)s) DESC, count(DISTINCT x.id) DESC, 2 LIMIT %(max)s",
        {**params, "find": like_pattern(text), "begin": like_pattern(text)[1:], "max": MAX_SUGGESTIONS}).fetchall()
    return [SearchSuggestion(kind=k, name=n, count=c) for k, n, c in rows]


def search(conn: psycopg.Connection, tz: ZoneInfo, now: datetime, text: str | None = None, account: str | None = None,
           date_from: str | None = None, date_to: str | None = None, category: str | None = None,
           type_: str | None = None, limit: int = 60) -> SearchOut:
    today = now.astimezone(tz).date()
    start, end = _day(date_from, date(2000, 1, 1)), min(_day(date_to, today), today)
    acc, _ = _account(conn, account)
    category_id = None
    if category:
        row = conn.execute("SELECT id FROM categories WHERE lower(name) = lower(%s)", (category.strip(),)).fetchone()
        if not row:
            raise UserError("unknown_category", f'No category called "{category}".')
        category_id = row[0]
    text = (text or "").strip()
    limit = max(1, min(limit, 1000))

    rows, has_more = _rows(conn, start, end, acc, limit, text, category_id, everything=True, type_=type_)
    where, params = row_filter(start, end, acc, text, category_id, everything=True, type_=type_)
    count = conn.execute(f"SELECT count(*) {FROM}{where}", params).fetchone()[0]
    # Spending as everywhere in the app: refunds subtract, loans and transfers never count, and over all
    # accounts the work account's costs are left out.
    spent = conn.execute(f"SELECT COALESCE(sum({_col(acc)}), 0) FROM v_spending "
                         f"WHERE id IN (SELECT t.id {FROM}{where}) {ACC}", params).fetchone()[0]
    suggestions, elsewhere = [], 0
    if text:
        suggestions = _suggest(conn, text, *row_filter(start, end, acc, "", category_id, everything=True,
                                                      type_=type_))
        if not count and (acc or category_id or type_ or date_from or date_to):
            any_where, any_params = row_filter(date(2000, 1, 1), today, None, text, None, everything=True)
            elsewhere = conn.execute(f"SELECT count(*) {FROM}{any_where}", any_params).fetchone()[0]
    currency = conn.execute("SELECT currency FROM accounts WHERE id = %s", (acc,)).fetchone()[0] if acc else "EUR"
    return SearchOut(transactions=rows, count=count, spent=spent, currency=currency, has_more=has_more,
                     suggestions=suggestions, elsewhere=elsewhere)
